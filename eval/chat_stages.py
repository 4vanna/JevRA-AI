"""대화형 탐색(챗봇) 실험 (#187): 단계별 정확도·되묻기·비용·시간·재현성

    python -m eval.chat_stages                                # dev·dev2·val, 캐시 사용 (정확도만 의미 있음)
    python -m eval.chat_stages --no-cache --tag run1          # 캐시 끔: 비용·시간도 의미 있음
    python -m eval.chat_stages --no-cache --tools --tag run1  # 도구 실행 단계까지 (가짜 데이터 모드, BE 통신 시간 제외)
    python -m eval.chat_stages --repro run1 run2              # 저장한 두 실행의 일치율 (LLM 다시 안 부름)

단계 (실제 처리 순서)
    질문 해석  query.parse      LLM① (PARSE_MODEL): 응답 type·목적·조건 표기
    ID 연결   query.link_conditions  규칙 → Jev 뜻 후보 → LLM② (PICK_MODEL): 조건 표기 → 표준 ID
    되묻기 문장 query.clarify_question  CHATBOT_LLM_MODEL
    분기      agent.route  코드 규칙: 목적 → 도구 순서 (정답 gold.tools)
    도구 실행  agent.run_tool  LLM·Jev 없음 (룰베이스). --tools 일 때만

채점 (정답 type query 인 질문)
    응답 유형  type 일치
    조건 해석  목적 + 조건 칸 구성(어떤 칸에 값이 있나) + ID 아닌 칸 값(경력·기간·투입 등) + limit
    ID 연결   ID 칸 값(…Ids, similarToProjectId) 일치. 조건 해석이 맞은 질문 중 비율도 따로 (앞 단계 오류와 분리)
    분기      예측 도구 순서 = gold.tools (모든 질문. 되묻기·안내는 도구 없음)
    처음 틀린 단계 = 응답 유형 → 조건 해석 → ID 연결 순서로 처음 틀린 곳
되묻기  precision = 되물은 것 중 되물어야 했던 것, recall = 되물어야 했던 것 중 되물은 것 (eval/questions.py 와 같은 식)
비용    LLM 토큰 × 아래 단가 + Jev 토큰 × config/models.yml 단가. 캐시에서 온 호출은 0 (그래서 --no-cache 로 잰다)
재현성  같은 세트를 --no-cache 로 두 번 → 응답(type·목적·조건·되묻기·안내 사유)과 도구 순서가 같은 질문 비율

기본 실행 결과는 바꾸지 않는다: llm.USE_CACHE·judge.USE_CACHE 는 --no-cache 일 때만 끄고, 기록(TRACE)은 이 스크립트만 켠다.
결과: out/eval/chat_stages_<set>_<tag>.jsonl (질문마다), 요약은 화면
"""
import argparse
import collections
import contextvars
import copy
import json
import os
import statistics
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from eval.questions import clarify_pr, pct, score
from src.chatbot import agent, llm, query
from src.normalize import judge

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
OUT = os.path.join(ROOT, "out", "eval")
# 달러 / 100만 토큰 (입력, 출력). OpenAI 공시 단가 — 바뀌면 여기만 고친다
PRICE = {"gpt-4.1": (2.00, 8.00), "gpt-4o": (2.50, 10.00), "gpt-4o-mini": (0.15, 0.60)}
STAGES = ("질문 해석", "ID 연결", "되묻기 문장", "도구 실행")
REC: contextvars.ContextVar[dict | None] = contextvars.ContextVar("chat_stage_rec", default=None)   # 질문 하나의 기록
PRED: contextvars.ContextVar[dict | None] = contextvars.ContextVar("chat_stage_pred", default=None)  # --tools: 해석 결과 재사용


def _timed(fn, stage: str):
    """fn 실행 시간·그동안의 LLM 호출을 stage 로 기록 (안쪽 단계가 먼저 붙인 이름은 그대로)"""
    def wrap(*a, **k):
        rec = REC.get()
        if rec is None:
            return fn(*a, **k)
        n, t = len(rec["llm"]), time.perf_counter()
        try:
            return fn(*a, **k)
        finally:
            rec["sec"][stage] += time.perf_counter() - t
            for c in rec["llm"][n:]:
                c.setdefault("stage", stage)
    return wrap


def _jev(fn):
    """Jev 호출 수·토큰·모델 (ID 연결의 뜻 후보). 캐시면 usage 가 비어 0"""
    def wrap(*a, **k):
        out = fn(*a, **k)
        if (rec := REC.get()) is not None:
            u = out.get("usage") or {}
            rec["jev"].append({"model": out.get("model"), "in": u.get("input_tokens", 0), "out": u.get("output_tokens", 0)})
        return out
    return wrap


def instrument() -> None:
    """단계 경계에 시간 기록을 끼운다 (이 스크립트 안에서만). 모듈 안에서 이름으로 부르므로 모듈 속성을 바꾸면 된다"""
    query.parse = _timed(query.parse, "질문 해석")
    query.link_conditions = _timed(query.link_conditions, "ID 연결")
    query.clarify_question = _timed(query.clarify_question, "되묻기 문장")
    judge.call = _jev(judge.call)
    agent.run_tool = _timed(agent.run_tool, "도구 실행")
    agent.respond = lambda req: copy.deepcopy(PRED.get())   # --tools: 이미 채점한 해석 결과로 그래프 실행 (LLM 두 번 안 부름)


def tools_of(pred: dict, question: str) -> list[str]:
    if pred.get("type") != "query":
        return []
    return agent.ORDER[agent.route(copy.deepcopy(pred), question)["branch"]]


def _unordered(v):
    """목록 순서는 결과에 영향 없음 (검색은 ID 집합으로 거름, eval/questions.same 과 같게)"""
    if isinstance(v, dict):
        return {k: _unordered(x) for k, x in v.items()}
    if isinstance(v, list):
        return sorted((_unordered(x) for x in v), key=lambda x: json.dumps(x, ensure_ascii=False, sort_keys=True))
    return v


def core(pred: dict) -> dict:
    """재현성 비교 대상: 사용자에게 보이는 결과를 정하는 칸만 (resolved 의 확신도·문장 표현은 뺌)"""
    keys = ("type", "intent", "filters", "target", "limit", "about", "reason", "pending")
    return {k: _unordered(pred.get(k)) for k in keys if k in pred}


ID_KEY = lambda k: k.endswith("Ids") or k == "similarToProjectId"


def stage_marks(gold: dict, pred: dict, s: dict) -> dict:
    """정답 query 질문: 응답 유형 / 조건 해석 / ID 연결 각각 맞았나"""
    if gold["type"] != "query":
        return {}
    if pred.get("type") != "query":
        return {"type": False, "parse": False, "link": False}
    g = {**gold["query"]["filters"], **gold["query"]["target"]}
    p = {**(pred.get("filters") or {}), **(pred.get("target") or {})}
    has = lambda d: {k for k, v in d.items() if v not in (None, [], {}, "")}
    plain = all(s["fields"].get(k, True) for k in has(g) | has(p) if not ID_KEY(k))
    parse_ok = s["intent"] and has(g) == has(p) and plain and gold["query"].get("limit", 20) == pred.get("limit")
    link_ok = all(s["fields"].get(k, True) for k in has(g) | has(p) if ID_KEY(k))
    return {"type": True, "parse": parse_ok, "link": link_ok}


def run_one(row: dict, with_tools: bool) -> dict:
    rec = {"sec": collections.defaultdict(float), "llm": [], "jev": []}
    REC.set(rec)
    llm.TRACE.set(rec["llm"])
    req = {"question": row["question"], "askedAt": row["asked_at"], "history": row.get("history") or [],
           "pending": row.get("pending"), "role": row.get("role")}
    t = time.perf_counter()
    try:
        pred = query.respond(req)
    except Exception as e:  # noqa: BLE001 — 채점은 끝까지
        return {"id": row["id"], "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()}
    total = time.perf_counter() - t
    s = score(row["gold"], pred)
    out = {"id": row["id"], "gold_type": row["gold"]["type"], "pred": core(pred), "exact": s["exact"],
           "tools_gold": row["gold"]["tools"], "tools_pred": tools_of(pred, row["question"]),
           "stages": stage_marks(row["gold"], pred, s)}
    if with_tools and pred.get("type") == "query":
        PRED.set(pred)
        t2 = time.perf_counter()
        try:
            state = agent.GRAPH.invoke({"req": req})
            out["tool_status"] = [(st["tool"], (r or {}).get("status")) for st, r in zip(state.get("steps") or [], state.get("results") or [])]
        except Exception as e:  # noqa: BLE001
            out["tool_error"] = f"{type(e).__name__}: {e}"
        total += time.perf_counter() - t2
    out.update(sec={k: round(v, 3) for k, v in rec["sec"].items()}, total_sec=round(total, 3), llm=rec["llm"], jev=rec["jev"])
    return out


def cost(r: dict) -> float:
    usd = sum(c["in"] * PRICE.get(c["model"], (0, 0))[0] + c["out"] * PRICE.get(c["model"], (0, 0))[1] for c in r["llm"])
    for c in r["jev"]:
        cfg = judge.model_config(c["model"]) if c.get("model") else {}
        usd += c["in"] * cfg.get("price_per_m_input", 0) + c["out"] * cfg.get("price_per_m_output", 0)
    return usd / 1e6


def q(xs: list, p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else 0.0


def summary(name: str, res: list[dict], cache_on: bool, with_tools: bool) -> None:
    ok = [r for r in res if "error" not in r]
    print(f"\n## {name}: 질문 {len(res)}개 · 흐름 오류 {len(res) - len(ok)}")
    for r in [r for r in res if "error" in r][:3]:
        print(f"  {r['id']}: {r['error']}")

    qs = [r for r in ok if r["gold_type"] == "query"]
    n = len(qs)
    m = lambda k: sum(r["stages"].get(k, False) for r in qs)
    parsed = [r for r in qs if r["stages"].get("parse")]
    print("\n단계별 정확도 (정답 query 질문)")
    print(f"  응답 유형 {pct(m('type'), n)} · 조건 해석 {pct(m('parse'), n)} · ID 연결 {pct(m('link'), n)}"
          f" (조건 해석이 맞은 {len(parsed)}개 중 {pct(sum(r['stages']['link'] for r in parsed), len(parsed))}) · 완전 일치 {pct(sum(r['exact'] for r in qs), n)}")
    first = collections.Counter(next((label for k, label in (("type", "응답 유형"), ("parse", "조건 해석"), ("link", "ID 연결"))
                                      if not r["stages"][k]), "다 맞음") for r in qs)
    print("  처음 틀린 단계: " + " · ".join(f"{k} {v}" for k, v in first.most_common()))
    br = sum(r["tools_pred"] == r["tools_gold"] for r in ok)
    print(f"  분기(도구 순서) 전체 {pct(br, len(res))} · 정답 query 중 {pct(sum(r['tools_pred'] == r['tools_gold'] for r in qs), n)}")
    wrong = collections.Counter((" > ".join(r["tools_gold"]) or "(없음)", " > ".join(r["tools_pred"]) or "(없음)")
                                for r in ok if r["tools_pred"] != r["tools_gold"])
    for (g, p), c in wrong.most_common(4):
        print(f"    정답 {g} → 예측 {p}: {c}")

    tp, asked, should = clarify_pr((r["gold_type"], r["pred"].get("type")) for r in ok)
    print(f"\n되묻기 precision {pct(tp, asked)} ({tp}/{asked}) · recall {pct(tp, should)} ({tp}/{should})")

    calls = [c for r in ok for c in r["llm"]]
    if cache_on:
        print(f"\n(캐시 사용: LLM 호출 {len(calls)}건 중 캐시 {sum(c['cached'] for c in calls)}건 — 비용·시간은 --no-cache 로 잰다)")
        return
    print(f"\n시간 (질문 하나, 초)          평균    p50    p95")
    rows = [("전체", [r["total_sec"] for r in ok])] + [(st, [r["sec"].get(st, 0.0) for r in ok]) for st in STAGES
                                                        if with_tools or st != "도구 실행"]
    for label, xs in rows:
        print(f"  {label:<10} {statistics.mean(xs):>13.2f} {q(xs, .5):>6.2f} {q(xs, .95):>6.2f}")
    by = collections.defaultdict(lambda: [0, 0, 0, 0.0])        # (단계, 모델) → 호출, 입력, 출력, 시간
    for c in calls:
        b = by[(c.get("stage", "?"), c["model"])]
        b[0] += 1
        b[1] += c["in"]
        b[2] += c["out"]
        b[3] += c["sec"]
    print("\nLLM 호출 (질문당 평균)           호출   입력 토큰  출력 토큰  호출당 초")
    for (st, model), (k, i, o, sec) in sorted(by.items()):
        print(f"  {st:<8} {model:<14} {k / len(ok):>6.2f} {i / len(ok):>10.0f} {o / len(ok):>10.0f} {sec / max(1, k):>10.2f}")
    jev = [c for r in ok for c in r["jev"]]
    print(f"  Jev 뜻 후보 호출 질문당 {len(jev) / len(ok):.2f}건")
    usd = [cost(r) for r in ok]
    print(f"\n비용 질문당 평균 ${statistics.mean(usd):.5f} (p95 ${q(usd, .95):.5f}) · 세트 합계 ${sum(usd):.4f} · 1천 질문당 ${statistics.mean(usd) * 1000:.2f}")
    if with_tools:
        st = collections.Counter(s or "실행 안 함" for r in ok for _, s in r.get("tool_status") or [])   # 앞 도구가 되물으면 뒤는 실행 안 함
        print(f"도구 결과 상태 {dict(st)} · 도구 실행 오류 {sum('tool_error' in r for r in ok)}")


def repro(a: str, b: str, sets: list[str]) -> None:
    print(f"재현성: {a} vs {b}")
    for s in sets:
        load = lambda t: {r["id"]: r for r in map(json.loads, open(os.path.join(OUT, f"chat_stages_{s}_{t}.jsonl"), encoding="utf-8"))}
        x, y = load(a), load(b)
        ids = [i for i in x if i in y and "error" not in x[i] and "error" not in y[i]]
        x = {i: {**r, "pred": _unordered(r.get("pred"))} for i, r in x.items()}     # 이전 저장본도 순서 무시로
        y = {i: {**r, "pred": _unordered(r.get("pred"))} for i, r in y.items()}
        same = sum(x[i]["pred"] == y[i]["pred"] for i in ids)
        tools = sum(x[i]["tools_pred"] == y[i]["tools_pred"] for i in ids)
        exact = sum(x[i]["exact"] == y[i]["exact"] for i in ids)
        print(f"  {s}: 질문 {len(ids)}개 · 응답 일치 {pct(same, len(ids))} · 도구 순서 일치 {pct(tools, len(ids))}"
              f" · 채점 결과(맞음/틀림) 일치 {pct(exact, len(ids))} · 완전 일치 {pct(sum(x[i]['exact'] for i in ids), len(ids))} → {pct(sum(y[i]['exact'] for i in ids), len(ids))}")
        for i in [i for i in ids if x[i]["pred"] != y[i]["pred"]][:5]:
            diff = {k: (x[i]["pred"].get(k), y[i]["pred"].get(k)) for k in set(x[i]["pred"]) | set(y[i]["pred"])
                    if x[i]["pred"].get(k) != y[i]["pred"].get(k)}
            print(f"    {i}: {diff}")


def fake_people() -> None:
    """--tools 가짜 데이터 모드: BE 적재 모양의 사람별 상세(eval/recommend.py 와 같은 data/template)를 파일로"""
    from eval import recommend
    path = os.path.join(OUT, "chat_stages_people.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"candidates": recommend.people()}, f, ensure_ascii=False)
    os.environ.setdefault("JEVRA_PEOPLE_PATH", path)
    os.environ.setdefault("JEVRA_PROFILES_PATH", os.path.join(ROOT, "data", "template", "profiles"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sets", nargs="+", default=["dev", "dev2", "val"], choices=("dev", "dev2", "dev3", "val", "test"))
    ap.add_argument("--no-cache", action="store_true", help="LLM·Jev 캐시를 읽지 않음 (비용·시간·재현성)")
    ap.add_argument("--tools", action="store_true", help="도구 실행 단계까지 (BE_BASE_URL 없으면 가짜 데이터 모드)")
    ap.add_argument("--tag", default="cache", help="결과 파일 이름 꼬리")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--repro", nargs=2, metavar=("TAG_A", "TAG_B"))
    args = ap.parse_args()
    if args.repro:
        return repro(*args.repro, args.sets)
    if args.no_cache:
        llm.USE_CACHE = judge.USE_CACHE = False
    if args.tools and not os.environ.get("BE_BASE_URL"):
        fake_people()
    print(f"캐시 {'끔' if args.no_cache else '사용'} · 도구 실행 {'포함 (' + ('BE' if os.environ.get('BE_BASE_URL') else '가짜 데이터') + ')' if args.tools else '안 함'}"
          f" · 모델 질문 해석 {query.PARSE_MODEL} · ID 고르기 {query.PICK_MODEL} · 되묻기 {llm.config()[1]}")
    instrument()
    os.makedirs(OUT, exist_ok=True)
    for s in args.sets:
        rows = [json.loads(line) for line in open(os.path.join(ROOT, "data", "questions", f"{s}.jsonl"), encoding="utf-8")][: args.limit]
        with ThreadPoolExecutor(args.workers) as ex:
            res = list(ex.map(lambda r: run_one(r, args.tools), rows))
        with open(os.path.join(OUT, f"chat_stages_{s}_{args.tag}.jsonl"), "w", encoding="utf-8") as f:
            for r in res:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        summary(s, res, not args.no_cache, args.tools)


if __name__ == "__main__":
    main()
