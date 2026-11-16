"""판정 후 처리: 확신도 분기(자동 반영·재질의·HR 검토) + 표준 ID 매핑 출력

분기 (config/models.yml thresholds):
    규칙 판정, 또는 확신도 ≥ auto        → AUTO (표준 ID) / EXCLUDED
    review ≤ 확신도 < auto (표준 ID·EXCLUDED) → 재질의: 상위 후보로 좁혀 한 번 더. ≥ auto면 AUTO, 아니면 HR
    확신도 < review, HR_REVIEW 라벨, 호출 실패 → HR (review 이상이면 1순위 제안 포함)

출력 (mention 하나) — 형식은 docs/normalize_output.md
"""
from __future__ import annotations

import collections

import judge
from judge import LABELS, JevError, _by_id, call, item_question, judge_row, neighbors, state_text

RETRY_TOP = 3       # 재질의 보기: 1차 확률 상위 표준 ID 최대 3개 (+ 라벨)
SUGGEST_MIN = 0.1   # HR 제안에 넣을 최소 확률 (씨쁠쁠 → C# 0.08 같은 엉뚱한 제안 방지)
HR_LABELS = ("HR_REVIEW:UNDECIDABLE", "HR_REVIEW:NEW")


def thresholds() -> tuple[float, float]:
    t = judge.model_config()["thresholds"]
    return t["auto"], t["review"]


def _name(cid: str | None) -> str | None:
    return _by_id().get(cid, {}).get("name") if cid else None


# ---------------------------------------------------------------------------
# 분기
# ---------------------------------------------------------------------------

def route(r: dict) -> str:
    """AUTO / RETRY / HR"""
    auto, review = thresholds()
    if r["by"] == "rule":
        return "AUTO"
    if r["by"] == "error" or r["decision"] in HR_LABELS or r["confidence"] < review:
        return "HR"
    return "AUTO" if r["confidence"] >= auto else "RETRY"


def retry(mentions: list[dict], results: list[dict], near: list[str] | None = None) -> dict[str, dict]:
    """재질의 구간 mention을 상위 후보로 좁혀 한 요청으로 다시 묻는다. {mention_id: 새 답} (실패하면 빈 dict → HR)"""
    by_id = {m["mention_id"]: m for m in mentions}
    questions, qmap = {}, {}
    for i, r in enumerate(results):
        if route(r) != "RETRY":
            continue
        ids = [c for c in r["probabilities"] if c not in LABELS][:RETRY_TOP]
        if r["decision"] not in LABELS and r["decision"] not in ids:
            ids.insert(0, r["decision"])
        if r["decision"] == "EXCLUDED" or not ids:        # EXCLUDED는 좁힐 후보가 없다 → 그대로 HR
            continue
        questions[f"r{i}"] = item_question(by_id[r["mention_id"]], ids)
        qmap[f"r{i}"] = r["mention_id"]
    if not questions:
        return {}
    state = state_text(mentions[0]["context"])
    if near:
        state += " / 같은 사람의 인접 행 프로젝트: " + "; ".join(near)
    try:
        resp = call(state, questions)
    except JevError:
        return {}
    return {qmap[q]: a for q, a in resp["answers"].items() if q in qmap}


# ---------------------------------------------------------------------------
# 출력
# ---------------------------------------------------------------------------

def _suggestions(probs: dict) -> list[dict]:
    return [{"standard_id": c, "name": _name(c), "probability": round(p, 3)}
            for c, p in probs.items() if c not in LABELS and p >= SUGGEST_MIN]


def output(m: dict, r: dict, again: dict | None) -> dict:
    """mention + 판정 결과(+ 재질의 답) → 최종 출력 한 건"""
    auto, review = thresholds()
    status, decision, conf, by, reason = route(r), r["decision"], r["confidence"], r["by"], r["reason"]
    hr_reason = None
    if status == "RETRY":
        if again and again["choice"] not in LABELS and again["confidence"] >= auto:
            status, decision, conf, by = "AUTO", again["choice"], again["confidence"], f"{r['by']}-retry"
            reason = f"재질의: {_name(decision)} 선택 (확률 {conf:.2f}) ← 1차 {r['reason']}"
        else:
            status, hr_reason = "HR", "LOW_CONFIDENCE"
            if again:
                reason += f" / 재질의 {again['choice']} {again['confidence']:.2f}"
    elif status == "HR":
        hr_reason = ("ERROR" if r["by"] == "error" else
                     decision.split(":")[1] if decision in HR_LABELS else "LOW_CONFIDENCE")
    if status == "AUTO" and decision == "EXCLUDED":
        status = "EXCLUDED"

    hr = status == "HR"
    show = hr and r["by"] != "error" and r["confidence"] >= review     # review 미만은 제안 없이
    return {
        "mention_id": m["mention_id"],
        "row_id": m["row_id"],
        "type": m["type"],
        "source_field": m["source_field"],
        "raw": m["raw"],
        "status": status,                                   # AUTO / EXCLUDED / HR
        "standard_id": decision if status == "AUTO" else None,
        "standard_name": _name(decision) if status == "AUTO" else None,
        "hr_reason": hr_reason,                             # NEW / UNDECIDABLE / LOW_CONFIDENCE / ERROR
        "suggestions": _suggestions(r["probabilities"]) if show else [],
        "confidence": round(conf, 3),
        "by": by,                                           # rule / alias / jev / jev-retry / error
        "reason": reason,
    }


def decide_row(mentions: list[dict], near: list[str] | None = None,
               use_alias: bool = True) -> tuple[list[dict], collections.Counter]:
    """한 행: 판정(별칭·규칙·Jev) → 재질의 → 출력. (출력 목록, 토큰 사용량). 평가에서는 use_alias=False"""
    results, usage = judge_row(mentions, near, use_alias)
    again = retry(mentions, results, near)
    by_id = {m["mention_id"]: m for m in mentions}
    return [output(by_id[r["mention_id"]], r, again.get(r["mention_id"])) for r in results], usage


def normalize_profile(pre: dict, use_alias: bool = True) -> dict:
    """전처리 결과(preprocess_profile) → 정규화 결과 (프로필 하나)"""
    rows = collections.defaultdict(list)
    for m in pre["mentions"]:
        rows[m["row_id"]].append(m)
    out, usage = [], collections.Counter()
    for rid, ms in rows.items():
        o, u = decide_row(ms, neighbors(pre["mentions"], rid), use_alias)
        out += o
        usage.update(u)
    return {"file_id": pre["file_id"], "member_id": pre.get("member_id"),
            "summary": dict(collections.Counter(o["status"] for o in out)), "mentions": out}


if __name__ == "__main__":
    # python src/normalize/decide.py out/preprocessed/V072.json --out out/normalized
    import argparse
    import json
    import os

    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+", help="전처리 결과 JSON (src/preprocess/run.py 출력)")
    ap.add_argument("--out", default=os.path.join("out", "normalized"))
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    for path in args.files:
        with open(path, encoding="utf-8") as f:
            result = normalize_profile(json.load(f))
        dst = os.path.join(args.out, f"{result['file_id']}.json")
        with open(dst, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(dst, result["summary"])
