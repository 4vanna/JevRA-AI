"""유형별 확신도 보정: 정규화 결과(data/template/normalized) × 정답지 → 확신도 구간별 Jev 1순위 정답률, 기준값별 자동화율·정밀도. 호출 없음

    python eval/calibration.py [데이터 폴더]

구간 정답률 = 표준 ID·EXCLUDED 로 답한 건만 (HR 라벨 답은 기준값과 무관하게 HR → '라벨답'으로 따로)
Jev 1순위 = AUTO 표준 ID / EXCLUDED / HR 라벨(NEW·UNDECIDABLE) / LOW_CONFIDENCE 는 제안 1순위
    (review 0.5 미만은 제안이 없어 1순위를 모른다 → 구간 표에만 '모름'으로)
기준값 t 로 자동 확정 = 확신도 ≥ t 이고 1순위가 HR 라벨이 아님 (decide.route 와 같음)
결과: out/eval/calibration.json
"""
import collections
import glob
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
DATA = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "data", "template")
BINS = [0.0, 0.5, 0.6, 0.7, 0.8, 0.9, 1.01]
CUTS = [0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8]
LABELS = ("HR_REVIEW:NEW", "HR_REVIEW:UNDECIDABLE")


def choice(m: dict) -> str | None:
    if m["status"] == "AUTO":
        return m["standard_id"]
    if m["status"] == "EXCLUDED":
        return "EXCLUDED"
    if m["hr_reason"] in ("NEW", "UNDECIDABLE"):
        return "HR_REVIEW:" + m["hr_reason"]
    return m["suggestions"][0]["standard_id"] if m["suggestions"] else None


def rows() -> list[tuple[str, float, str | None, bool]]:
    gold = {}
    for line in open(os.path.join(DATA, "gold_normalize.jsonl")):
        g = json.loads(line)
        gold[g["mention_id"]] = set(g["gold"] if isinstance(g["gold"], list) else [g["gold"]])
    out = []
    for f in sorted(glob.glob(os.path.join(DATA, "normalized", "*.json"))):
        for m in json.load(open(f))["mentions"]:
            if m["by"] == "jev" and m["mention_id"] in gold:
                c = choice(m)
                out.append((m["type"], m["confidence"], c, c in gold[m["mention_id"]]))
    return out


def bins(rs) -> list[dict]:
    out = []
    for lo, hi in zip(BINS, BINS[1:]):
        b = [r for r in rs if lo <= r[1] < hi]
        ids = [r for r in b if r[2] is not None and r[2] not in LABELS]
        out.append({"bin": f"{lo:.1f}~{min(hi, 1):.1f}", "n": len(b), "label": sum(r[2] in LABELS for r in b),
                    "unknown": sum(r[2] is None for r in b),
                    "acc": round(sum(r[3] for r in ids) / len(ids), 4) if ids else None})
    return out


def sweep(rs) -> list[dict]:
    out = []
    for t in CUTS:
        auto = [r for r in rs if r[1] >= t and r[2] not in LABELS]
        out.append({"t": t, "auto": len(auto), "auto_rate": round(len(auto) / len(rs), 4),
                    "wrong": sum(not r[3] for r in auto),
                    "precision": round(sum(r[3] for r in auto) / len(auto), 4) if auto else None})
    return out


def main():
    rs = rows()
    by_type = collections.defaultdict(list)
    for r in rs:
        by_type[r[0]].append(r)
    result = {"ALL": {"n": len(rs), "bins": bins(rs), "sweep": sweep(rs)}}
    result |= {k: {"n": len(v), "bins": bins(v), "sweep": sweep(v)} for k, v in sorted(by_type.items(), key=lambda x: -len(x[1]))}

    for k, v in result.items():
        print(f"\n## {k} (Jev 판정 {v['n']}건)")
        print("구간    " + "  ".join(f"{b['bin']:>9}" for b in v["bins"]))
        print("건수    " + "  ".join(f"{b['n']:>9}" for b in v["bins"]))
        print("라벨답  " + "  ".join(f"{b['label']:>9}" for b in v["bins"]))
        print("ID정답률" + "  ".join(("-" if b["acc"] is None else f"{b['acc']:.1%}").rjust(9) for b in v["bins"]))
        print("기준값  " + "  ".join(f"{s['t']:>7}" for s in v["sweep"]))
        print("자동화  " + "  ".join(f"{s['auto_rate']:>7.1%}" for s in v["sweep"]))
        print("오답    " + "  ".join(f"{s['wrong']:>7}" for s in v["sweep"]))
    os.makedirs(os.path.join(ROOT, "out", "eval"), exist_ok=True)
    json.dump(result, open(os.path.join(ROOT, "out", "eval", "calibration.json"), "w"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
