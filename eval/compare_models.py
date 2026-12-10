"""판정 모델 비교표: judge.py로 같은 표본을 모델마다 돌린 결과 → 정확도·비용·시간 한 표 (호출 없음)

사용법 (저장소 루트에서):
    for m in jev gemini_decision openai_decision gpt gemini; do
      python eval/judge.py --target 2000 --seed 7 --no-cache --model $m --name s_$m --profiles '...' --gold ...
    done
    python eval/compare_models.py jev gemini_decision openai_decision gpt gemini          # out/judge/s_<모델>.*
    python eval/compare_models.py --prefix m jev gpt                                     # out/judge/m_<모델>.*

보는 것 (마크다운 표로 출력)
    1순위 정답    : 모델 판정 중 1순위 답이 정답인 비율 (호출 실패는 오답)
    공통 성공 정답 : 모든 모델이 실패 없이 판정한 같은 mention에서의 정답률 (호출 한도 실패를 빼고 실력만 비교)
    자동화율·위험 오류·HR : 모든 모델에 기본 모델(Jev)의 유형별 기준값을 똑같이 적용
    비용·시간     : judge.py가 남긴 <이름>.summary.json (캐시 없이 돌려야 전부 잡힘)
    유형별 1순위 정답 : 모델 판정 건수가 많은 유형 5개
"""
import argparse
import collections
import importlib.util
import json
import os

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
_spec = importlib.util.spec_from_file_location("eval_judge", os.path.join(ROOT, "eval", "judge.py"))   # src judge와 이름이 겹쳐 파일로 읽음
ej = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ej)


def table(rows: list[dict]) -> str:
    keys = list(rows[0])
    return "\n".join(["| " + " | ".join(keys) + " |", "|" + "---|" * len(keys)]
                     + ["| " + " | ".join(str(r[k]) for k in keys) + " |" for r in rows])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--prefix", default="s", help="결과 파일 이름 앞부분: out/judge/<prefix>_<모델>.jsonl")
    args = ap.parse_args()

    path = lambda m, ext: os.path.join(ROOT, "out", "judge", f"{args.prefix}_{m}.{ext}")
    recs = {m: [json.loads(x) for x in open(path(m, "jsonl"), encoding="utf-8")] for m in args.models}
    common = set.intersection(*({r["mention_id"] for r in rs if r["by"] not in ("rule", "error")} for rs in recs.values()))
    auto_t = lambda r: ej.judge.auto_threshold(None, r["type"])       # 기본 모델 기준값 (모델마다 같게)
    acc = lambda rs: f"{sum(r['decision'] == r['gold'] for r in rs) / max(1, len(rs)):.1%}"

    rows, types = [], {}
    for m, rs in recs.items():
        with open(path(m, "summary.json"), encoding="utf-8") as f:
            s = json.load(f)
        model = [r for r in rs if r["by"] != "rule"]
        failed = sum(r["by"] == "error" for r in model)
        auto = [r for r in rs if ej.route(r, auto_t(r)) == "auto"]
        bad = sum(r["decision"] != r["gold"] for r in auto)
        rows.append({
            "모델": m, "판정": len(model), "실패": failed, "1순위 정답": acc(model),
            "공통 성공 정답": acc([r for r in model if r["mention_id"] in common]),
            "자동화율": f"{len(auto) / len(rs):.1%}", "자동 정밀도": f"{(len(auto) - bad) / max(1, len(auto)):.2%}",
            "위험 오류": bad, "HR": len(rs) - len(auto),
            "호출": s["calls"], "입력 토큰": f"{s['input_tokens']:,}", "출력 토큰": f"{s['output_tokens']:,}",
            "비용($)": s["cost_usd"],
            "1천 건당($)": round(s["cost_usd"] / max(1, len(model) - failed) * 1000, 3),   # 실패 호출은 토큰이 안 잡혀 성공 건으로 나눔
            "전체(분)": round(s["wall_s"] / 60, 1), "호출 p50(초)": s["call_p50_s"], "호출 p95(초)": s["call_p95_s"]})
        by_type = collections.defaultdict(list)
        for r in model:
            by_type[r["type"]].append(r)
        types[m] = by_type

    print(table(rows))
    print(f"\n공통 성공 = 모든 모델이 실패 없이 판정한 {len(common):,}건 · 표본 {len(rs):,}건 (규칙 확정 포함) · "
          f"동시 요청 {s['workers']} · 캐시 {'켬 (비용·시간은 새 호출만)' if s['cache'] else '끔'}")

    first = types[args.models[0]]
    top = sorted(first, key=lambda t: -len(first[t]))[:5]
    print("\n유형별 1순위 정답\n")
    print(table([{"모델": m, **{f"{t} ({len(first[t])})": acc(types[m][t]) for t in top}} for m in args.models]))


if __name__ == "__main__":
    main()
