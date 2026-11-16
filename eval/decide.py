"""판정 후 처리 평가: 분기(자동 반영·재질의·HR) 결과를 정답지와 대조 — 개발용 가상 프로필 전용

사용법 (저장소 루트에서):
    python eval/decide.py                 # 전체 (Jev 응답은 캐시 사용)
    python eval/decide.py --no-retry      # 재질의 끄고 비교 (중간 구간은 바로 HR)

별칭(alias)은 끈다: 이전 실행에서 저장한 답을 다시 읽으면 점수가 부풀려진다.
출력: 상태별 건수·정밀도, 위험 오류, 재질의 효과, HR 사유별 건수와 제안 정답률
"""
import argparse
import collections
import concurrent.futures
import glob
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "preprocess"))
sys.path.insert(0, os.path.join(ROOT, "src", "normalize"))
import decide  # noqa: E402
from judge import neighbors  # noqa: E402
from parser import parse_profile  # noqa: E402
from preprocess import preprocess_profile  # noqa: E402


def pct(a, b):
    return f"{a / b:.1%}" if b else "-"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profiles", default=os.path.join(ROOT, "data", "generated", "*.md"))
    ap.add_argument("--gold", default=os.path.join(ROOT, "data", "gold", "gold_normalize.jsonl"))
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--no-retry", action="store_true")
    args = ap.parse_args()
    if args.no_retry:
        decide.retry = lambda *a, **k: {}

    with open(args.gold, encoding="utf-8") as f:
        gold = {g["mention_id"]: g["gold"] for g in map(json.loads, f) if g["mention_id"]}
    jobs = []
    for path in sorted(glob.glob(args.profiles)):
        ms = [m for m in preprocess_profile(parse_profile(path))["mentions"] if m["mention_id"] in gold]
        rows = collections.defaultdict(list)
        for m in ms:
            rows[m["row_id"]].append(m)
        jobs += [(rows[r], neighbors(ms, r)) for r in rows]

    out = []
    with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        for i, (o, _) in enumerate(pool.map(lambda j: decide.decide_row(*j, use_alias=False), jobs), 1):
            out += o
            if i % 500 == 0:
                print(f"{i}/{len(jobs)}행", flush=True)
    print()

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
    for o in bad[:15]:
        print("   위험", (o["type"], o["raw"], o["status"], o["standard_id"], gold[o["mention_id"]], o["confidence"], o["by"]))


if __name__ == "__main__":
    main()
