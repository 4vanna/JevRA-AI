"""Jev 판정 소량 시험 (정답지 대조)

사용법 (저장소 루트에서):
    python eval/judge.py --target 100            # Jev 판정 mention이 100건 이상 될 때까지 행을 무작위로 뽑는다
    python eval/judge.py --target 100 --seed 7   # 다른 표본
    python eval/judge.py --target 100 --model gemini_decision   # 이 모델만으로 (fallback 끔)

출력
    유형별 정답률 (Jev 판정만 / 규칙 포함), 확신도 구간별 정답률, 토큰·비용, 틀린 예시
    out/judge/<seed>.jsonl : mention별 판정 결과 + 정답 (다시 보기용)
"""
import argparse
import collections
import glob
import json
import os
import random
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "preprocess"))
sys.path.insert(0, os.path.join(ROOT, "src", "normalize"))
from candidates import resolve  # noqa: E402
import judge  # noqa: E402
from judge import judge_row  # noqa: E402
from parser import parse_profile  # noqa: E402
from preprocess import preprocess_profile  # noqa: E402

BINS = [(0.9, 1.01), (0.8, 0.9), (0.6, 0.8), (0.0, 0.6)]


def pct(a: int, b: int) -> str:
    return f"{a / b:6.1%}" if b else "     -"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=int, default=100, help="Jev로 판정할 mention 수 (대략)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--profiles", default=os.path.join(ROOT, "data", "generated", "*.md"))
    ap.add_argument("--gold", default=os.path.join(ROOT, "data", "gold", "gold_normalize.jsonl"))
    ap.add_argument("--show-wrong", type=int, default=15)
    ap.add_argument("--model", help="models.yml의 모델 키. 지정하면 그 모델만 쓴다 (fallback 끔)")
    args = ap.parse_args()
    if args.model:
        judge.models().update(default=args.model, fallback=None)

    with open(args.gold, encoding="utf-8") as f:
        gold = {g["mention_id"]: g for g in map(json.loads, f) if g["mention_id"]}

    rows = collections.defaultdict(list)
    for path in sorted(glob.glob(args.profiles)):
        for m in preprocess_profile(parse_profile(path))["mentions"]:
            if m["mention_id"] in gold:
                rows[m["row_id"]].append(m)
    order = list(rows)
    random.Random(args.seed).shuffle(order)

    picked, jev_n = [], 0
    for rid in order:                      # Jev로 갈 mention이 있는 행만, 목표 수가 찰 때까지
        n = sum(resolve(m)["decision"] is None for m in rows[rid])
        if n:
            picked.append(rid)
            jev_n += n
        if jev_n >= args.target:
            break

    os.makedirs(os.path.join(ROOT, "out", "judge"), exist_ok=True)
    out_path = os.path.join(ROOT, "out", "judge", f"{args.seed}.jsonl")
    s, bins, usage, wrong = collections.defaultdict(collections.Counter), collections.Counter(), collections.Counter(), []
    by_model = collections.Counter()
    with open(out_path, "w", encoding="utf-8") as out:
        for i, rid in enumerate(picked, 1):
            ms = {m["mention_id"]: m for m in rows[rid]}
            results, u = judge_row(rows[rid])
            usage.update(u)
            for r in results:
                m, g = ms[r["mention_id"]], gold[r["mention_id"]]
                ok = r["decision"] == g["gold"]
                st = s[m["type"]]
                by = r["by"] if r["by"] in ("rule", "error") else "jev"     # 모델 판정은 모델 이름과 무관하게 한 칸
                by_model[r["by"]] += 1
                st[by] += 1
                st[f"{by} 정답"] += ok
                if by == "jev":
                    lo = next(b for b in BINS if b[0] <= r["confidence"] < b[1])
                    bins[(lo, "n")] += 1
                    bins[(lo, "ok")] += ok
                    if not ok:
                        wrong.append((m["type"], m["raw"], r["decision"], g["gold"], round(r["confidence"], 2), g["rules"]))
                out.write(json.dumps({**r, "type": m["type"], "raw": m["raw"], "gold": g["gold"],
                                      "rules": g["rules"], "level": g["level"]}, ensure_ascii=False) + "\n")
            print(f"\r{i}/{len(picked)}행", end="", flush=True)
    print()

    total = collections.Counter()
    print(f"{'유형':<12}{'모델':>6}{'모델정답':>9}{'규칙':>6}{'규칙정답':>9}{'전체정답':>9}")
    for t, st in list(s.items()) + [("합계", None)]:
        if st is None:
            st = total
        else:
            total.update(st)
        print(f"{t:<12}{st['jev']:>6}{pct(st['jev 정답'], st['jev']):>9}{st['rule']:>6}{pct(st['rule 정답'], st['rule']):>9}"
              f"{pct(st['jev 정답'] + st['rule 정답'], st['jev'] + st['rule']):>9}")

    print("\n판정 주체:", dict(by_model), f"(호출 실패 → HR 검토 {by_model['error']}건)")
    print("\n확신도 구간별 (모델 판정):")
    for b in BINS:
        print(f"  {b[0]:.1f} 이상 {min(b[1], 1.0):.1f} 미만: {bins[(b, 'n')]:>4}건, 정답 {pct(bins[(b, 'ok')], bins[(b, 'n')])}")
    cost = usage["input_tokens"] / 1e6 * judge.model_config()["price_per_m_input"]   # ponytail: fallback 섞이면 default 단가로 근사
    print(f"\n토큰: 입력 {usage['input_tokens']:,} / 출력 {usage['output_tokens']:,} → 약 ${cost:.4f}"
          f" (모델 판정 1건당 입력 {usage['input_tokens'] // max(1, total['jev']):,} 토큰)")
    print(f"결과: {out_path}")
    print(f"\n틀린 예시 {len(wrong)}건 중 {min(len(wrong), args.show_wrong)}건:")
    for w in wrong[: args.show_wrong]:
        print("  ", w)


if __name__ == "__main__":
    main()
