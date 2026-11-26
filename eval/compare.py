"""방식 비교 한 장 요약: 세트(개발용·개발용2·검증용) × 방식 → 완전 일치, 틀린 ID, LLM 호출, 개발용과 검증용 차이

    python eval/compare.py                         # 개발용·개발용2·검증용 × LLM·Jev
    python eval/compare.py --methods jev           # 한 방식만

고칠 때는 개발용·개발용2(문항을 봐도 됨)만 보고, 검증용(val)은 이 요약의 합계로만 판단한다.
받아들이는 기준: 개발용2가 올라도 검증용이 떨어지거나 '차이'(dev2 - val)가 벌어지면 버린다.
개발용(dev)은 옛 뼈대 31개라 점수가 부풀어 있다 (dev - val 차이로 개발용에 맞춘 정도를 본다).
eval/questions.py를 세트·방식마다 돌려 합계 줄만 읽는다 (캐시를 쓰므로 두 번째부터 빠름).
"""
import argparse
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PATTERNS = {
    "exact": r"전체 완전 일치 ([\d.]+)%",
    "query": r"query \d+개: intent 정답 [\d.]+% · 완전 일치 ([\d.]+)%",
    "type": r"응답 type 정답 ([\d.]+)%",
    "wrong": r"틀린 ID (\d+)건",
    "llm": r"LLM 호출 (\d+)개",
}


def run(set_name: str, method: str) -> dict:
    out = subprocess.run([sys.executable, os.path.join(HERE, "questions.py"), "--set", set_name, "--method", method,
                          "--examples", "0"], capture_output=True, text=True, check=True).stdout
    return {k: float(m[1]) if (m := re.search(p, out)) else None for k, p in PATTERNS.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sets", nargs="+", default=["dev", "dev2", "val"])
    ap.add_argument("--methods", nargs="+", default=["llm", "jev"], choices=("llm", "jev"))
    args = ap.parse_args()
    print(f"{'방식':<5} {'세트':<5} {'완전 일치':>8} {'query':>7} {'type':>7} {'틀린 ID':>7} {'LLM':>5}")
    for m in args.methods:
        r = {s: run(s, m) for s in args.sets}
        for s, x in r.items():
            print(f"{m:<5} {s:<5} {x['exact']:>7.1f}% {x['query']:>6.1f}% {x['type']:>6.1f}% {x['wrong']:>7.0f} {x['llm']:>5.0f}")
        for s in [s for s in ("dev", "dev2") if s in r and "val" in r]:
            print(f"{m:<5} 차이  {s} - val = {r[s]['exact'] - r['val']['exact']:+.1f}%p")


if __name__ == "__main__":
    main()
