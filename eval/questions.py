"""챗봇 질문 해석 채점: 질문 평가셋(data/questions)의 gold와 src/chatbot/query.py 응답 비교
개발용으로 고치고, 시험용(--set test)은 마지막에 1회만.

사용법 (저장소 루트에서):
    python eval/questions.py              # 개발용 전체 (query·clarify·notice)
    python eval/questions.py --limit 10   # 앞 10개만
    python eval/questions.py --method jev # LLM 없이 Jev와 규칙만 (eval/jev_only.respond, 실험)

LLM·Jev 답은 캐시를 쓴다 (out/cache/chatbot, out/cache/judge). 별칭은 끈다.
intent는 단기 지원(short_term_support)과 투입 가능(available_staff)을 같은 것으로 본다 (지금 흐름에서 같은 검색).
출력: 응답 type 정답률(정답 → 예측 표), clarify about·pending, notice reason,
      query intent·완전 일치·칸별 정밀도/재현율, 시나리오·묶음별 완전 일치, LLM 호출 비율, 틀린 ID로 확정한 연결, 틀린 예시
결과 한 줄씩: out/eval/questions_<set>.jsonl
"""
import argparse
import collections
import concurrent.futures
import json
import os
import sys
import threading
import traceback

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "chatbot"))
import query  # noqa: E402

LLM_USED, _lock = set(), threading.Lock()
_parse = query.parse


def counted_parse(req, base):
    with _lock:
        LLM_USED.add(req["question"])
    return _parse(req, base)


query.parse = counted_parse


def pct(a, b):
    return f"{a / b:.1%}" if b else "-"


def same(a, b):
    """칸 값 비교: 목록은 순서 무시."""
    if isinstance(a, list) and isinstance(b, list):
        return sorted(a) == sorted(b)
    return a == b


SAME_INTENT = {"short_term_support": "available_staff"}   # 지금 흐름은 단기 지원·투입 가능을 구분하지 않음 (같은 검색)


def same_intent(a, b) -> bool:
    return SAME_INTENT.get(a, a) == SAME_INTENT.get(b, b)


def fields_of(gold: dict, pred: dict) -> dict:
    out = {}
    for part in ("filters", "target"):
        g, p = gold.get(part) or {}, pred.get(part) or {}
        for k in set(g) | set(p):
            out[k] = same(g.get(k), p.get(k))
    return out


def score(gold: dict, pred: dict) -> dict:
    """gold: 평가셋 gold 전체, pred: respond() 응답"""
    s = {"type": gold["type"] == pred["type"]}
    if gold["type"] == "query":
        if pred["type"] != "query":
            return {**s, "intent": False, "exact": False, "fields": {}}
        g = gold["query"]
        f = fields_of(g, pred)
        s.update(intent=same_intent(g["intent"], pred["intent"]), fields=f,
                 exact=same_intent(g["intent"], pred["intent"]) and all(f.values()) and g.get("limit", 20) == pred["limit"])
    elif gold["type"] == "clarify":
        g = gold["clarify"]
        ok = pred["type"] == "clarify"
        s.update(about=ok and g["about"] == pred["about"],
                 pending=ok and all(fields_of(g["pending"], pred["pending"]).values()))
        s["exact"] = s["about"] and s["pending"]
    else:
        s["exact"] = pred["type"] == "notice" and pred["reason"] == gold["notice"]["reason"]
    return s


TEMPLATE = False   # --template: LLM 말투 변형 전 틀 문장으로 (같은 정답, 다른 문장 → 개발용 문장에 맞췄는지 확인)


def run(row: dict) -> dict:
    req = {"question": row["template"] if TEMPLATE and row.get("template") else row["question"], "askedAt": row["asked_at"], "history": row.get("history") or [],
           "pending": row.get("pending")}
    try:
        pred = query.respond(req)
    except Exception as e:  # noqa: BLE001 — 채점은 끝까지
        return {"id": row["id"], "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()}
    return {"id": row["id"], "pred": pred, **score(row["gold"], pred)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="dev", choices=("dev", "dev2", "val", "test"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--examples", type=int, default=15, help="틀린 예시 개수")
    ap.add_argument("--method", default="llm", choices=("llm", "jev"), help="조건 추출: LLM(기본) / LLM 없이 Jev (실험)")
    ap.add_argument("--template", action="store_true", help="LLM 말투 변형 전 틀 문장으로 채점")
    args = ap.parse_args()
    global TEMPLATE
    TEMPLATE = args.template
    if args.method == "jev":
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import jev_only
        query.respond = jev_only.respond

    rows = [json.loads(line) for line in open(os.path.join(ROOT, "data", "questions", f"{args.set}.jsonl"), encoding="utf-8")]
    rows = rows[: args.limit]
    with concurrent.futures.ThreadPoolExecutor(args.workers) as ex:
        res = list(ex.map(run, rows))
    by_id = {r["id"]: r for r in rows}

    os.makedirs(os.path.join(ROOT, "out", "eval"), exist_ok=True)
    suffix = ("" if args.method == "llm" else f"_{args.method}") + ("_template" if args.template else "")
    with open(os.path.join(ROOT, "out", "eval", f"questions_{args.set}{suffix}.jsonl"), "w", encoding="utf-8") as f:
        for r in res:
            f.write(json.dumps({**r, "gold": by_id[r["id"]]["gold"]}, ensure_ascii=False) + "\n")

    errors = [r for r in res if "error" in r]
    ok = [r for r in res if "error" not in r]
    gtype = lambda r: by_id[r["id"]]["gold"]["type"]
    print(f"질문 {len(res)}개 ({args.set}) · 흐름 오류 {len(errors)} · LLM 호출 {len(LLM_USED)}개 ({pct(len(LLM_USED), len(res))})")
    for r in errors[:5]:
        print(f"  {r['id']}: {r['error']}")

    print(f"\n응답 type 정답 {pct(sum(r['type'] for r in ok), len(res))} · 전체 완전 일치 {pct(sum(r['exact'] for r in ok), len(res))}")
    print("정답 → 예측      query  clarify  notice")
    for t in ("query", "clarify", "notice"):
        c = collections.Counter(r["pred"]["type"] for r in ok if gtype(r) == t)
        print(f"{t:<14} {c['query']:>6} {c['clarify']:>8} {c['notice']:>7}")
    cl = [r for r in ok if gtype(r) == "clarify"]
    no = [r for r in ok if gtype(r) == "notice"]
    print(f"clarify {len(cl)}개: about 정답 {pct(sum(r['about'] for r in cl), len(cl))}, pending 일치 {pct(sum(r['pending'] for r in cl), len(cl))}"
          f" · notice {len(no)}개: reason 정답 {pct(sum(r['exact'] for r in no), len(no))}")

    qs = [r for r in ok if gtype(r) == "query"]
    nq = sum(gtype(r) == "query" for r in res)
    print(f"\nquery {nq}개: intent 정답 {pct(sum(r['intent'] for r in qs), nq)} · 완전 일치 {pct(sum(r['exact'] for r in qs), nq)}")

    # 칸별: 정답이나 예측 어느 한쪽에 있는 질문 중 일치, ID 칸은 정밀도·재현율 (예측이 query인 질문만)
    print("\n칸                  질문  일치     ID 정밀도  ID 재현율")
    stat = collections.defaultdict(lambda: [0, 0, 0, 0, 0])   # 질문, 일치, 맞힌 ID, 예측 ID, 정답 ID
    for r in qs:
        if r["pred"]["type"] != "query":
            continue
        gq = by_id[r["id"]]["gold"]["query"]
        g, p = {**gq["filters"], **gq["target"]}, {**r["pred"]["filters"], **r["pred"]["target"]}
        for k, hit in r["fields"].items():
            s = stat[k]
            s[0] += 1
            s[1] += hit
            if k.endswith("Ids"):
                gs, ps = set(g.get(k) or []), set(p.get(k) or [])
                s[2] += len(gs & ps)
                s[3] += len(ps)
                s[4] += len(gs)
    for k, (q, hit, tp, np_, ng) in sorted(stat.items(), key=lambda x: -x[1][0]):
        ids = f"{pct(tp, np_):>9}  {pct(tp, ng):>9}" if k.endswith("Ids") else ""
        print(f"{k:<18} {q:>4}  {pct(hit, q):>6}  {ids}")

    # 시나리오·묶음별 완전 일치
    groups = collections.defaultdict(list)
    for r in res:
        row = by_id[r["id"]]
        groups[f"시나리오 {row['scenario']}"].append(r.get("exact", False))
        for t in row.get("tags") or ["(기본)"]:
            groups[f"묶음 {t}"].append(r.get("exact", False))
    print()
    for k, v in sorted(groups.items()):
        print(f"{k:<28} {len(v):>4}  완전 일치 {pct(sum(v), len(v))}")

    # 틀린 ID로 확정한 연결 (linked인데 정답 칸에 없는 ID) / 확정 못 한 연결 — 정답·예측 모두 query인 질문
    wrong, unresolved, linked = [], collections.Counter(), 0
    for r in qs:
        if r["pred"]["type"] != "query":
            continue
        gq = by_id[r["id"]]["gold"]["query"]
        g = {**gq["filters"], **gq["target"]}
        for x in r["pred"]["resolved"]:
            if x["status"] == "linked":
                linked += 1
                gids = set(g.get(x["field"]) or []) | ({g["similarToProjectId"]} if g.get("similarToProjectId") else set())
                bad = [i for i in x["standardIds"] if i not in gids]
                if bad:
                    wrong.append((r["id"], x["text"], x["field"], bad, sorted(gids), x["confidence"]))
            elif x["status"] == "unresolved":
                unresolved[x["field"]] += 1
    print(f"\n확정한 연결 {linked}건 중 틀린 ID {len(wrong)}건 · 확정 못 함(unresolved) {sum(unresolved.values())}건 {dict(unresolved)}")
    for w in wrong:
        print(f"  {w[0]} '{w[1]}' {w[2]} → {w[3]} (정답 {w[4]}, 확신 {w[5]})")

    print(f"\n틀린 예시 (최대 {args.examples}개)")
    for r in [r for r in ok if not r["exact"]][: args.examples]:
        row, gold, pred = by_id[r["id"]], by_id[r["id"]]["gold"], r["pred"]
        shown = row["template"] if TEMPLATE and row.get("template") else row["question"]
        print(f"- {r['id']} {row['scenario']} {row.get('tags') or ''}: {shown}")
        if gold["type"] != pred["type"]:
            print(f"    type: 정답 {gold['type']} / 예측 {pred['type']} {pred.get('reason') or pred.get('about') or ''}")
            continue
        if gold["type"] == "clarify":
            print(f"    clarify: 정답 {gold['clarify']} / 예측 about={pred['about']} pending={pred['pending']}")
            continue
        if gold["type"] == "notice":
            print(f"    notice: 정답 {gold['notice']} / 예측 {pred['reason']}")
            continue
        gq = gold["query"]
        if not r["intent"]:
            print(f"    intent 정답 {gq['intent']} / 예측 {pred['intent']}")
        for k in [k for k, v in r["fields"].items() if not v]:
            print(f"    {k}: 정답 {gq['filters'].get(k, gq['target'].get(k))} / 예측 {pred['filters'].get(k, pred['target'].get(k))}")
        if gq.get("limit", 20) != pred["limit"]:
            print(f"    limit: 정답 {gq.get('limit')} / 예측 {pred['limit']}")


if __name__ == "__main__":
    main()
