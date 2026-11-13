"""호출 전 규칙·후보 찾기 평가 (정답지 대조)

사용법 (저장소 루트에서):
    python eval/candidates.py                     # data/generated 전체
    python eval/candidates.py --show-wrong 20     # 규칙 오답 예시 출력

보는 것
    규칙 정확도  : 규칙으로 확정한 mention 중 정답과 같은 비율
    Jev로 넘길 수: 규칙으로 못 끝낸 mention 수
    후보 적중률  : Jev로 넘길 mention 중 정답 ID가 후보 상위 1·5·10개 안에 있는 비율
                   (정답이 표준 ID인 것만. EXCLUDED·HR_REVIEW는 후보로 맞힐 대상이 아님)
"""
import argparse
import collections
import glob
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "preprocess"))
sys.path.insert(0, os.path.join(ROOT, "src", "normalize"))
from candidates import resolve  # noqa: E402
from parser import parse_profile  # noqa: E402
from preprocess import preprocess_profile  # noqa: E402

LABELS = ("EXCLUDED", "HR_REVIEW:UNDECIDABLE", "HR_REVIEW:NEW")


def pct(a: int, b: int) -> str:
    return f"{a / b:6.1%}" if b else "     -"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profiles", default=os.path.join(ROOT, "data", "generated", "*.md"))
    ap.add_argument("--gold", default=os.path.join(ROOT, "data", "gold", "gold_normalize.jsonl"))
    ap.add_argument("--show-wrong", type=int, default=0)
    args = ap.parse_args()

    with open(args.gold, encoding="utf-8") as f:
        gold = {g["mention_id"]: g for g in map(json.loads, f) if g["mention_id"]}

    s = collections.defaultdict(collections.Counter)
    wrong = []
    for path in sorted(glob.glob(args.profiles)):
        for m in preprocess_profile(parse_profile(path))["mentions"]:
            g = gold.get(m["mention_id"])
            if not g:
                continue
            r, t, answer = resolve(m), m["type"], g["gold"]
            st = s[t]
            st["전체"] += 1
            if r["decision"] is not None:
                st["규칙"] += 1
                st["규칙 정답"] += r["decision"] == answer
                if r["decision"] != answer:
                    wrong.append((t, r["rule"], m["raw"], r["decision"], answer, g["rules"]))
                continue
            st["Jev"] += 1
            if answer in LABELS:
                st["Jev: 라벨 정답"] += 1
                continue
            ids = [c for c, _ in r["candidates"]]
            st["Jev: ID 정답"] += 1
            for n in (1, 5, 10):
                st[f"@{n}"] += answer in ids[:n]
            st["후보 안"] += answer in ids                   # 넘긴 후보 전체 중 (작은 목록은 전체를 넘김)
            st["후보 수"] += len(ids)
            st[f"난이도 {g['level'] or '-'}"] += 1
            st[f"난이도 {g['level'] or '-'} 후보 안"] += answer in ids

    total = collections.Counter()
    print(f"{'유형':<12}{'전체':>7}{'규칙':>7}{'규칙정확':>9}{'Jev로':>7}{'라벨':>6}{'@1':>8}{'@5':>8}{'@10':>8}"
          f"{'후보 안':>8}{'평균 후보':>8}")
    for t, st in list(s.items()) + [("합계", None)]:
        if st is None:
            st = total
        else:
            total.update(st)
        n = st["Jev: ID 정답"]
        print(f"{t:<12}{st['전체']:>7}{st['규칙']:>7}{pct(st['규칙 정답'], st['규칙']):>9}{st['Jev']:>7}"
              f"{st['Jev: 라벨 정답']:>6}{pct(st['@1'], n):>8}{pct(st['@5'], n):>8}{pct(st['@10'], n):>8}"
              f"{pct(st['후보 안'], n):>8}{st['후보 수'] / n if n else 0:>9.0f}")

    print("\n후보 적중률(후보 안) 난이도별:", ", ".join(
        f"{lv} {pct(total[f'난이도 {lv} 후보 안'], total[f'난이도 {lv}']).strip()} ({total[f'난이도 {lv}']})"
        for lv in ("easy", "medium", "hard", "-") if total[f"난이도 {lv}"]))
    print(f"규칙 오답 {len(wrong)}건:", dict(collections.Counter((w[0], w[1]) for w in wrong)))
    for w in wrong[: args.show_wrong]:
        print("  ", w)


if __name__ == "__main__":
    main()
