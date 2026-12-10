"""통과 테스트: 가상 프로필 전체를 파이프라인(src/pipeline.py)으로 끝까지 돌려 정답지와 대조
개발용으로 고치고, 시험용(--profiles 'data/test/profiles/*.md' --gold data/test/gold_test.jsonl)은 마지막에 1회만.

사용법 (저장소 루트에서):
    python eval/pipeline.py                 # 개발용 전체 (Jev 응답은 캐시 사용)
    python eval/pipeline.py --limit 5       # 앞 5건만 (빠른 확인)
    python eval/pipeline.py --retry         # 재질의 켜고 비교 (기본은 끔: 중간 구간은 바로 HR)
    python eval/pipeline.py --no-reuse      # 같은 표기 답 재사용 끄고 비교

별칭(alias)은 끈다: 이전 실행에서 저장한 답을 다시 읽으면 점수가 부풀려진다.
출력: 흐름 오류(예외·호출 실패) 수, 상태별 건수·정밀도, 위험 오류, 재질의 효과, HR 사유별 건수와 제안 정답률
"""
import argparse
import collections
import concurrent.futures
import glob
import json
import os
import sys
import traceback

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))
import pipeline  # noqa: E402
import decide  # noqa: E402  (pipeline이 경로를 넣은 뒤)
import judge  # noqa: E402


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
    args = ap.parse_args()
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
    with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        for i, (path, o, err) in enumerate(pool.map(one, paths), 1):
            if err:
                failed.append((path, err))
            else:
                out += [m for m in o["mentions"] if m["mention_id"] in gold]
            if i % 20 == 0:
                print(f"{i}/{len(paths)}건", flush=True)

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


if __name__ == "__main__":
    main()
