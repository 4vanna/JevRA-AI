"""통과 테스트: 가상 프로필 전체를 파이프라인(src/pipeline.py)으로 끝까지 돌려 정답지와 대조
개발용으로 고치고, 시험용(--profiles 'data/test/profiles/*.md' --gold data/test/gold_test.jsonl)은 마지막에 1회만.

사용법 (저장소 루트에서):
    python eval/pipeline.py                 # 개발용 전체 (Jev 응답은 캐시 사용)
    python eval/pipeline.py --limit 5       # 앞 5건만 (빠른 확인)
    python eval/pipeline.py --retry         # 재질의 켜고 비교 (기본은 끔: 중간 구간은 바로 HR)
    python eval/pipeline.py --no-reuse      # 같은 표기 답 재사용 끄고 비교
    python eval/pipeline.py --no-rules      # 단계 빼보기: 호출 전 규칙 끄기 (모든 표기를 후보와 함께 Jev로)
    python eval/pipeline.py --top-n 250     # 단계 빼보기: 큰 목록(프로젝트·기술·팀) 후보 수 (기본 10, 보기 상한 255라 250이 최대)
    python eval/pipeline.py --name base     # 핵심 숫자를 out/eval/pipeline_base.json으로 (단계 빼보기 표용)
    python eval/pipeline.py --serial        # 순서 고정: 재사용은 기준값 이상인 첫 답을 나눠 쓰므로 병렬이면 몇 건 달라질 수 있음 (완전히 같은 결과가 필요할 때)

별칭(alias)은 끈다: 이전 실행에서 저장한 답을 다시 읽으면 점수가 부풀려진다.
출력: 흐름 오류(예외·호출 실패) 수, 상태별 건수·정밀도, 위험 오류, 재질의 효과, HR 사유별 건수와 제안 정답률,
      유형별 정밀도·재현율·HR 비율, 틀린 사례 종류 (Jev에 보낸 보기에 정답이 있었는지로 나눔)
옵션은 src 코드를 바꾸지 않고 이 스크립트 안에서만 함수를 바꿔 끼운다 (옵션 없이 돌리면 결과가 기존과 같음)
"""
import argparse
import collections
import concurrent.futures
import glob
import json
import os
import sys
import time
import traceback

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))
import pipeline  # noqa: E402
import decide  # noqa: E402  (pipeline이 경로를 넣은 뒤)
import candidates  # noqa: E402
import judge  # noqa: E402

LABELS = ("EXCLUDED", "HR_REVIEW:UNDECIDABLE", "HR_REVIEW:NEW")
SHOWN: dict[str, list[str]] = {}          # mention_id → Jev에 보기로 보낸 표준 ID (마지막 질문 기준: 기술은 2차)
SENT = {"chars": 0}                       # Jev 요청 크기 (캐시 포함, 비용 어림용)


def patch(no_rules: bool, top_n: int | None):
    """단계 빼보기·오류 분류용으로 judge 함수를 감싼다."""
    item_question = judge.item_question
    def record(m, ids):
        SHOWN[m["mention_id"]] = list(ids)
        return item_question(m, ids)
    judge.item_question = record

    call = judge.call
    def sized(state, questions, *a, **k):
        SENT["chars"] += len(state) + len(json.dumps(questions, ensure_ascii=False))
        return call(state, questions, *a, **k)
    judge.call = sized

    if top_n:
        search = candidates.Index.search
        candidates.Index.search = lambda self, key, allowed=None, n=None: search(self, key, allowed, top_n)
    if no_rules:
        resolve = judge.resolve
        def no_rule(m):
            r = resolve(m)
            if r["decision"] is None:
                return r
            return {"decision": None, "rule": None, "candidates": candidates.index(m["type"]).search(m["key"])}
        judge.resolve = no_rule


def error_kind(o: dict, g: str) -> str:
    """틀린 사례 종류. o = 파이프라인 결과, g = 정답"""
    if o["by"] == "rule":
        return "규칙 오답"
    if g in ("HR_REVIEW:NEW", "HR_REVIEW:UNDECIDABLE"):
        return "새 항목·판단 불가를 ID로 확정"
    if g == "EXCLUDED" or o.get("standard_id") is None and o["status"] == "EXCLUDED":
        return "제외(EXCLUDED) 혼동"
    shown = SHOWN.get(o["mention_id"])
    if shown is None:
        return "기타 (재사용·별칭)"
    if g not in shown:
        return "후보에 정답 없음"
    return "비슷한 이름 혼동 (정답이 후보에 있음)"


def pct(a, b):
    return f"{a / b:.1%}" if b else "-"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profiles", default=os.path.join(ROOT, "data", "generated", "*.md"))
    ap.add_argument("--gold", default=os.path.join(ROOT, "data", "gold", "gold_normalize.jsonl"))
    ap.add_argument("--limit", type=int, help="앞 N개 프로필만")
    ap.add_argument("--workers", type=int, default=4, help="동시 프로필 수 (프로필 안에서 행은 pipeline.WORKERS)")
    ap.add_argument("--retry", action="store_true", help="재질의 켬 (decide.RETRY, 기본 끔)")
    ap.add_argument("--no-reuse", action="store_true", help="같은 표기 Jev 답 재사용 끔 (judge.REUSE, 기본 켬)")
    ap.add_argument("--no-rules", action="store_true", help="호출 전 규칙 끔 (단계 빼보기)")
    ap.add_argument("--top-n", type=int, help="큰 목록 후보 수 (기본 candidates.TOP_N=10, 최대 250)")
    ap.add_argument("--name", help="핵심 숫자를 out/eval/pipeline_<name>.json으로 저장")
    ap.add_argument("--serial", action="store_true",
                    help="프로필·행을 차례로 (재사용 답이 먼저 끝난 행에 따라 바뀌지 않게: 완전히 같은 결과가 필요할 때)")
    args = ap.parse_args()
    if args.serial:
        args.workers, pipeline.WORKERS = 1, 1
    patch(args.no_rules, args.top_n)
    decide.RETRY = args.retry
    judge.REUSE = not args.no_reuse

    with open(args.gold, encoding="utf-8") as f:
        records = [g for g in map(json.loads, f) if g["mention_id"]]
    gold = {g["mention_id"]: g["gold"] for g in records}
    unseen = {g["mention_id"] for g in records if g.get("unseen") is True}   # 시험용 정답지에만 있음 (eval/judge.py와 같은 기준)
    paths = sorted(glob.glob(args.profiles))[: args.limit]

    memo = {}                                               # 실행 전체가 같은 표기 답을 나눈다 (#70 재사용 기준)

    def one(path):
        try:
            return path, pipeline.run(path, use_alias=False, memo=memo)["output"], None
        except Exception:                                   # 흐름 오류: 어느 프로필 어느 단계인지 남긴다
            return path, None, traceback.format_exc(limit=3)

    out, failed = [], []
    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        for i, (path, o, err) in enumerate(pool.map(one, paths), 1):
            if err:
                failed.append((path, err))
            else:
                out += [m for m in o["mentions"] if m["mention_id"] in gold]
            if i % 20 == 0:
                print(f"{i}/{len(paths)}건", flush=True)
    wall = time.perf_counter() - t0

    print(f"\n프로필 {len(paths)}건: 성공 {len(paths) - len(failed)}, 흐름 오류 {len(failed)}, "
          f"호출 실패(HR ERROR) {sum(o['hr_reason'] == 'ERROR' for o in out)}건")
    for path, err in failed[:5]:
        print("  ", path, err)

    st = collections.Counter(o["status"] for o in out)
    ok = lambda o: (o["standard_id"] if o["status"] == "AUTO" else o["status"]) == gold[o["mention_id"]]
    auto = [o for o in out if o["status"] in ("AUTO", "EXCLUDED")]
    bad = [o for o in auto if not ok(o)]
    print(f"전체 {len(out)}건: " + ", ".join(f"{k} {v} ({pct(v, len(out))})" for k, v in st.most_common()))
    print(f"자동 처리(AUTO+EXCLUDED) {len(auto)}건 정밀도 {pct(len(auto) - len(bad), len(auto))}, 위험 오류 {len(bad)}건")

    rt = [o for o in out if o["by"].endswith("-retry")]
    print(f"재질의로 자동 반영 {len(rt)}건, 정답 {pct(sum(map(ok, rt)), len(rt))}")

    hr = [o for o in out if o["status"] == "HR"]
    print("HR 사유:", dict(collections.Counter(o["hr_reason"] for o in hr)))
    sug = [o for o in hr if o["suggestions"] and gold[o["mention_id"]] not in decide.HR_LABELS]
    print(f"HR 중 제안 있음 {sum(bool(o['suggestions']) for o in hr)}건, 1순위 제안 정답 {pct(sum(o['suggestions'][0]['standard_id'] == gold[o['mention_id']] for o in sug), len(sug))}")
    print("Jev 호출 수 (캐시 포함):", dict(judge.CALLS), "합계", sum(judge.CALLS.values()))
    if unseen:                                              # 처음 보는 표기 vs 본 적 있는 표기
        for name, part in (("처음 보는 표기", [o for o in out if o["mention_id"] in unseen]),
                           ("본 적 있는 표기", [o for o in out if o["mention_id"] not in unseen])):
            a = [o for o in part if o["status"] in ("AUTO", "EXCLUDED")]
            print(f"{name} {len(part)}건: 자동 {pct(len(a), len(part))}, 정밀도 {pct(sum(map(ok, a)), len(a))}, "
                  f"위험 오류 {sum(not ok(o) for o in a)}건, HR {pct(sum(o['status'] == 'HR' for o in part), len(part))}")
    by_type = collections.defaultdict(list)
    for o in out:
        by_type[o["type"]].append(o)
    print("유형별 HR:", ", ".join(f"{t} {pct(sum(o['status'] == 'HR' for o in v), len(v))}" for t, v in sorted(by_type.items())))
    for o in bad[:15]:
        print("   위험", (o["type"], o["raw"], o["status"], o["standard_id"], gold[o["mention_id"]], o["confidence"], o["by"]))

    # 유형별: 정밀도 = 자동 처리 중 정답, 재현율 = 정답이 표준 ID·EXCLUDED인 건 중 자동으로 맞힌 비율
    print(f"\n{'유형':<13}{'건수':>7}{'자동':>8}{'정밀도':>9}{'재현율':>8}{'HR':>8}{'위험':>6}")
    rows = {}
    for t, v in sorted(by_type.items(), key=lambda x: -len(x[1])):
        a = [o for o in v if o["status"] in ("AUTO", "EXCLUDED")]
        target = [o for o in v if gold[o["mention_id"]] not in decide.HR_LABELS]
        rows[t] = {"n": len(v), "auto": len(a), "precision": sum(map(ok, a)) / max(1, len(a)),
                   "recall": sum(ok(o) for o in target if o["status"] != "HR") / max(1, len(target)),
                   "hr": sum(o["status"] == "HR" for o in v) / len(v), "bad": sum(not ok(o) for o in a)}
        r = rows[t]
        print(f"{t:<13}{r['n']:>7}{pct(r['auto'], r['n']):>8}{r['precision']:>9.2%}{r['recall']:>8.1%}{r['hr']:>8.1%}{r['bad']:>6}")

    # 틀린 사례 종류: 위험 오류(자동 확정이 틀림)와 놓친 자동화(정답이 표준 ID인데 HR)
    missed = [o for o in hr if gold[o["mention_id"]] not in decide.HR_LABELS and gold[o["mention_id"]] != "EXCLUDED"]
    kinds_bad = collections.Counter(error_kind(o, gold[o["mention_id"]]) for o in bad)
    missed_kind = lambda o: ("기타 (재사용·별칭)" if o["mention_id"] not in SHOWN else
                             "후보에 정답 없음" if gold[o["mention_id"]] not in SHOWN[o["mention_id"]] else
                             f"정답이 후보에 있음 · {o['hr_reason']}")          # LOW_CONFIDENCE: 확신 낮음, NEW: 새 항목으로 봄
    kinds_missed = collections.Counter(map(missed_kind, missed))
    print(f"\n틀린 사례 종류 — 위험 오류 {len(bad)}건:", dict(kinds_bad.most_common()))
    print(f"틀린 사례 종류 — 놓친 자동화 (정답이 표준 ID인데 HR) {len(missed)}건:", dict(kinds_missed.most_common()))
    print(f"Jev 요청 크기 (캐시 포함): {SENT['chars'] / 1e6:.1f}백만 자 · 걸린 시간 {wall:.0f}초")

    if args.name:
        summary = {"name": args.name, "options": {k: v for k, v in vars(args).items() if k not in ("profiles", "gold", "name")},
                   "mentions": len(out), "status": dict(st), "auto_rate": len(auto) / len(out),
                   "precision": (len(auto) - len(bad)) / max(1, len(auto)), "bad": len(bad),
                   "hr_rate": st["HR"] / len(out), "hr_reason": dict(collections.Counter(o["hr_reason"] for o in hr)),
                   "jev_calls": sum(judge.CALLS.values()), "request_chars": SENT["chars"], "wall_s": round(wall, 1),
                   "by_type": rows, "errors_bad": dict(kinds_bad), "errors_missed": dict(kinds_missed)}
        path = os.path.join(ROOT, "out", "eval", f"pipeline_{args.name}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=1)
        print("저장:", path)


if __name__ == "__main__":
    main()
