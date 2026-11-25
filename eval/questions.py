"""챗봇 질문 해석 채점: 질문 평가셋(data/questions)의 gold.query와 src/chatbot/query.py 결과 비교
개발용으로 고치고, 시험용(--set test)은 마지막에 1회만.

사용법 (저장소 루트에서):
    python eval/questions.py              # 개발용 중 정답 type이 query인 질문 전부
    python eval/questions.py --limit 10   # 앞 10개만

LLM·Jev 답은 캐시를 쓴다 (out/cache/chatbot, out/cache/judge). 별칭은 끈다.
출력: intent 정답률, 완전 일치, 칸별 일치·ID 정밀도·재현율, 시나리오·묶음별 완전 일치, 틀린 ID로 확정한 연결, 틀린 예시
결과 한 줄씩: out/eval/questions_<set>.jsonl
"""
import argparse
import collections
import concurrent.futures
import json
import os
import sys
import traceback

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "chatbot"))
import query  # noqa: E402


def pct(a, b):
    return f"{a / b:.1%}" if b else "-"


def same(a, b):
    """칸 값 비교: 목록은 순서 무시."""
    if isinstance(a, list) and isinstance(b, list):
        return sorted(a) == sorted(b)
    return a == b


def score(gold: dict, pred: dict) -> dict:
    fields = {}
    for part in ("filters", "target"):
        g, p = gold.get(part) or {}, pred.get(part) or {}
        for k in set(g) | set(p):
            fields[k] = same(g.get(k), p.get(k))
    exact = gold["intent"] == pred["intent"] and all(fields.values()) and gold.get("limit", 20) == pred["limit"]
    return {"intent": gold["intent"] == pred["intent"], "fields": fields, "exact": exact}


def run(row: dict) -> dict:
    req = {"question": row["question"], "askedAt": row["asked_at"], "history": row.get("history") or [],
           "pending": row.get("pending")}
    try:
        pred = query.build_query(req)
    except Exception as e:  # noqa: BLE001 — 채점은 끝까지
        return {"id": row["id"], "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()}
    return {"id": row["id"], "pred": pred, **score(row["gold"]["query"], pred)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="dev", choices=("dev", "test"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--examples", type=int, default=15, help="틀린 예시 개수")
    args = ap.parse_args()

    rows = [json.loads(line) for line in open(os.path.join(ROOT, "data", "questions", f"{args.set}.jsonl"), encoding="utf-8")]
    rows = [r for r in rows if r["gold"]["type"] == "query"][: args.limit]
    with concurrent.futures.ThreadPoolExecutor(args.workers) as ex:
        res = list(ex.map(run, rows))
    by_id = {r["id"]: r for r in rows}

    os.makedirs(os.path.join(ROOT, "out", "eval"), exist_ok=True)
    with open(os.path.join(ROOT, "out", "eval", f"questions_{args.set}.jsonl"), "w", encoding="utf-8") as f:
        for r in res:
            f.write(json.dumps({**r, "gold": by_id[r["id"]]["gold"]["query"]}, ensure_ascii=False) + "\n")

    errors = [r for r in res if "error" in r]
    ok = [r for r in res if "error" not in r]
    n = len(res)
    print(f"질문 {n}개 ({args.set}, 정답 type=query) · 흐름 오류 {len(errors)}")
    for r in errors[:5]:
        print(f"  {r['id']}: {r['error']}")
    print(f"intent 정답 {pct(sum(r['intent'] for r in ok), n)} · 완전 일치 {pct(sum(r['exact'] for r in ok), n)}")

    # 칸별: 일치(정답이나 예측 어느 한쪽에 있는 질문 중), ID 칸은 정밀도·재현율
    print("\n칸                  질문  일치     ID 정밀도  ID 재현율")
    stat = collections.defaultdict(lambda: [0, 0, 0, 0, 0])   # 질문, 일치, 맞힌 ID, 예측 ID, 정답 ID
    for r in ok:
        g = {**by_id[r["id"]]["gold"]["query"]["filters"], **by_id[r["id"]]["gold"]["query"]["target"]}
        p = {**r["pred"]["filters"], **r["pred"]["target"]}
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

    # 틀린 ID로 확정한 연결 (linked인데 정답 칸에 없는 ID) / 확정 못 한 연결
    wrong, unresolved = [], collections.Counter()
    for r in ok:
        gold = by_id[r["id"]]["gold"]["query"]
        g = {**gold["filters"], **gold["target"]}
        for x in r["pred"]["resolved"]:
            if x["status"] == "linked":
                gids = set(g.get(x["field"]) or []) | ({g["similarToProjectId"]} if g.get("similarToProjectId") else set())
                bad = [i for i in x["standardIds"] if i not in gids]
                if bad:
                    wrong.append((r["id"], x["text"], x["field"], bad, sorted(gids), x["confidence"]))
            elif x["status"] == "unresolved":
                unresolved[x["field"]] += 1
    linked = sum(x["status"] == "linked" for r in ok for x in r["pred"]["resolved"])
    print(f"\n확정한 연결 {linked}건 중 틀린 ID {len(wrong)}건 · 확정 못 함(unresolved) {sum(unresolved.values())}건 {dict(unresolved)}")
    for w in wrong:
        print(f"  {w[0]} '{w[1]}' {w[2]} → {w[3]} (정답 {w[4]}, 확신 {w[5]})")

    print(f"\n틀린 예시 (최대 {args.examples}개)")
    for r in [r for r in ok if not r["exact"]][: args.examples]:
        row, gold = by_id[r["id"]], by_id[r["id"]]["gold"]["query"]
        bad = [k for k, v in r["fields"].items() if not v]
        print(f"- {r['id']} {row['scenario']} {row.get('tags') or ''}: {row['question']}")
        if not r["intent"]:
            print(f"    intent 정답 {gold['intent']} / 예측 {r['pred']['intent']}")
        for k in bad:
            g = gold["filters"].get(k, gold["target"].get(k))
            p = r["pred"]["filters"].get(k, r["pred"]["target"].get(k))
            print(f"    {k}: 정답 {g} / 예측 {p}")
        if gold.get("limit", 20) != r["pred"]["limit"]:
            print(f"    limit: 정답 {gold.get('limit')} / 예측 {r['pred']['limit']}")


if __name__ == "__main__":
    main()
