"""실험: LLM 없이 질의 조건 뽑기 — 질문 조각을 선택지로 Jev가 고르고, 연결 Jev로 표준 ID
docs/chatbot_query.md "방식 비교"의 ③. 새 이슈(LLM 없는 질의 해석)의 시작점.

    1. 질문을 1~4단어 조각으로 자른다 (조사를 뗀 형태도 같이, 쉼표는 이름 안에도 있어 자르지 않음)
    2. Jev 1회: 종류(기술·고객사·도메인·직무·스킬셋·역할·사람 이름)마다 "이 질문에서 ○○에 해당하는 조각은?" (선택지 = 조각 + 없음)
       고른 게 있으면 그 조각(과 겹치는 조각)을 빼고 한 번 더 물어 두 번째도 찾는다
    3. 같은 조각을 여러 종류가 고르면 확신 높은 쪽, 조각 바로 뒤가 "스킬셋"·"직무"면 그 종류로
    4. 연결 Jev (src/chatbot/query._judge). 실패·대상 아님이면 헷갈리기 쉬운 종류로 다시 연결 (확신 0.9 이상만)

비교 대상은 지금 방식(LLM → 연결 Jev)의 채점 결과라 eval/questions.py를 먼저 돌려 둔다.
    python eval/questions.py && python eval/jev_only.py
개발용, 정답이 query인 질문, 칸 6개(기술·고객사·도메인·직무·스킬셋·역할)만. 프로젝트·intent·기간은 아직 없음.
2026-11-25 결과: 여섯 칸 모두 맞음 89/126 (지금 방식 112/126)
"""
import collections
import concurrent.futures
import json
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "chatbot"))
import query as Q  # noqa: E402
from judge import call  # noqa: E402

FIELDS = ["skillIds", "clientIds", "domainIds", "jobIds", "skillsetIds", "roleIds"]
GUIDE = {"skillIds": "기술·언어·프레임워크·도구·제품 이름",
         "clientIds": "고객사·회사·기관 이름 (프로젝트 이름 안에 들어 있는 회사 이름은 제외)",
         "domainIds": "산업·도메인 이름 (통신, 금융, 제조, 공공, 미디어 …)",
         "jobIds": "직무 이름 ('○○ 직무'의 ○○), 또는 꾸밈말 없이 '개발자', '아키텍트'처럼 직군만 쓴 말",
         "skillsetIds": "스킬셋 이름 ('○○ 스킬셋'의 ○○, 또는 스킬셋 이름 그대로)",
         "roleIds": "프로젝트에서 맡는 역할 (PM, PL, DBA, 백엔드 개발자, ○○ 담당, ○○ 엔지니어). '○○ 직무'는 역할이 아니다",
         "employeeName": "특정 사람(구성원)의 이름"}
# 연결 실패·대상 아님일 때 다시 시도할 종류 (헷갈리기 쉬운 순서, 최대 2개)
RETRY = {"jobIds": ["roleIds", "skillsetIds"], "roleIds": ["jobIds", "skillsetIds"], "skillsetIds": ["roleIds", "jobIds"],
         "skillIds": ["clientIds", "skillsetIds"], "clientIds": ["skillIds", "domainIds"], "domainIds": ["clientIds", "skillsetIds"]}
JOSA = ("으로는", "에서는", "에서", "으로", "이랑", "까지", "부터", "에게", "중에",
        "로", "을", "를", "은", "는", "이", "가", "의", "에", "와", "과", "랑", "도", "만", "쪽", "중")
PICK_MIN = 0.5          # 조각 선택 확신 기준


def strip_josa(s: str) -> str:
    for _ in range(2):
        for j in JOSA:
            if s.endswith(j) and len(s) > len(j) + 1:
                s = s[: -len(j)].rstrip()
                break
    return s


def spans(q: str) -> list[str]:
    toks = [t.strip(",.") for t in re.split(r"[\s?!]+", q) if t.strip(",.")]
    out = []
    for n in (1, 2, 3, 4):
        for i in range(len(toks) - n + 1):
            s = " ".join(toks[i:i + n])
            out += [s, strip_josa(s)]
    return list(dict.fromkeys(x for x in out if x))


def ask(state: str, sp: list[str], exclude: dict) -> dict:
    qs = {}
    for f, guide in GUIDE.items():
        opts = {f"c{i}": s for i, s in enumerate(sp) if not any(s in e or e in s for e in exclude.get(f, []))}
        opts["NONE"] = "해당하는 조각이 없다"
        qs[f] = {"type": "choice", "criteria": opts, "instructions":
                 f"이번 질문에서 {guide}에 해당하는 조각을 고른다. 이름 전체가 들어 있으면서 조사·동사·다른 단어가 가장 적게 붙은 조각을 고른다. "
                 "줄임말·한글 표기·영문 표기·오타도 이름으로 본다. 없으면 NONE. 이전 대화에서 이미 말한 조건은 빼고 이번 질문에 새로 나온 것만."}
    return call(state, qs, kind="조각선택")["answers"]


def link(question: str, items: list[tuple[str, str]]) -> list[dict]:
    out = Q._judge(question, items)
    for alt in range(2):
        todo = [(i, RETRY[x["field"]][alt]) for i, x in enumerate(out) if x["status"] in ("unresolved", "excluded")]
        if not todo:
            break
        for (i, _), x in zip(todo, Q._judge(question, [(f, out[i]["text"]) for i, f in todo])):
            if x["status"] == "linked" and x["confidence"] >= Q.FALLBACK_MIN:
                out[i] = {**x, "text": out[i]["text"]}
    return out


def extract(req: dict) -> tuple[dict, dict]:
    """요청 → (칸 → 표준 ID 집합, 고른 조각 {조각: (종류, 확신)})"""
    base = Q._base(req)
    state, sp = Q._user_message(req, base), spans(req["question"])
    picked = collections.defaultdict(list)
    for f, v in ask(state, sp, {}).items():
        if v["choice"] != "NONE" and v["confidence"] >= PICK_MIN:
            picked[f].append((sp[int(v["choice"][1:])], v["confidence"]))
    if picked:
        again = ask(state, sp, {f: [s for s, _ in v] for f, v in picked.items()})
        for f in list(picked):
            v = again[f]
            if v["choice"] != "NONE" and v["confidence"] >= PICK_MIN:
                picked[f].append((sp[int(v["choice"][1:])], v["confidence"]))
    best = {}
    for f, v in picked.items():
        for s, c in v:
            if s not in best or best[s][1] < c:
                best[s] = (f, c)
    items = []
    for s, (f, _) in best.items():
        if f == "employeeName":
            continue
        for word, g in (("스킬셋", "skillsetIds"), ("직무", "jobIds")):
            if re.search(re.escape(s) + r"\s*" + word, req["question"]):
                f = g
        if (f, s) not in items:
            items.append((f, s))
    filt = collections.defaultdict(set)
    for t in link(req["question"], items) if items else []:
        if t["status"] == "linked":
            filt[t["field"]].update(t["standardIds"])
    for f, v in base["filters"].items():
        if f in FIELDS:
            filt[f].update(v)
    return filt, best


def main():
    rows = [json.loads(line) for line in open(os.path.join(ROOT, "data", "questions", "dev.jsonl"), encoding="utf-8")]
    rows = {r["id"]: r for r in rows if r["gold"]["type"] == "query"}
    now = {}
    for line in open(os.path.join(ROOT, "out", "eval", "questions_dev.jsonl"), encoding="utf-8"):
        r = json.loads(line)
        if r["id"] in rows and "pred" in r:
            now[r["id"]] = r["pred"].get("filters", {}) if r["pred"]["type"] == "query" else {}

    def run(r):
        req = {"question": r["question"], "askedAt": r["asked_at"], "history": r.get("history") or [], "pending": r.get("pending")}
        return (r["id"], *extract(req))

    with concurrent.futures.ThreadPoolExecutor(6) as ex:
        res = list(ex.map(run, rows.values()))
    st = collections.defaultdict(lambda: [0] * 7)      # 맞음(실험), 맞음(지금), tp, 예측, tp, 예측, 정답
    ok = [0, 0]
    for rid, filt, _ in res:
        g, p = rows[rid]["gold"]["query"]["filters"], now.get(rid, {})
        good = [True, True]
        for f in FIELDS:
            gs, js, ls = set(g.get(f) or []), filt.get(f, set()), set(p.get(f) or [])
            if not (gs or js or ls):
                continue
            s = st[f]
            s[0] += js == gs; s[1] += ls == gs; s[2] += len(js & gs); s[3] += len(js); s[4] += len(ls & gs); s[5] += len(ls); s[6] += len(gs)
            good[0] &= js == gs; good[1] &= ls == gs
        ok[0] += good[0]; ok[1] += good[1]
    pc = lambda a, b: f"{a / b:.0%}" if b else "-"
    print(f"질문 {len(res)}개 · 여섯 칸 모두 맞음: 실험 {ok[0]} / 지금 방식 {ok[1]}")
    print("칸           실험 일치 지금 일치 | 실험 정밀·재현 | 지금 정밀·재현")
    for f in FIELDS:
        s = st[f]
        print(f"{f:<12} {s[0]:>8} {s[1]:>9} | {pc(s[2], s[3]):>5} {pc(s[2], s[6]):>5} | {pc(s[4], s[5]):>5} {pc(s[4], s[6]):>5}")
    print("\n틀린 예")
    for rid, filt, best in res[:200]:
        g = rows[rid]["gold"]["query"]["filters"]
        bad = [(f, sorted(filt.get(f, [])), g.get(f)) for f in FIELDS if filt.get(f, set()) != set(g.get(f) or [])]
        if bad:
            print(f"- {rid} {rows[rid]['question'][:60]}\n    조각 {[(s, f, c) for s, (f, c) in best.items()]}\n    틀린 칸 {bad}")


if __name__ == "__main__":
    main()
