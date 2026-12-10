"""판정 후 처리: 확신도 분기(자동 반영·재질의·HR 검토) + 표준 ID 매핑 출력

분기 (config/models.yml thresholds, 판정한 모델 기준):
    규칙 판정, 또는 확신도 ≥ auto        → AUTO (표준 ID) / EXCLUDED
        auto = 유형별 값(auto_by_type, 고객사 0.8)이 있으면 그 값, 없으면 auto(0.7). 미측정(None) 모델은 자동 확정 안 함
    review ≤ 확신도 < auto → 재질의(RETRY=True일 때만, 기본 끔) 또는 HR + 1순위 제안
    확신도 < review, HR_REVIEW 라벨, 호출 실패 → HR (review 이상이면 1순위 제안 포함)

출력 (mention 하나) — 형식은 docs/normalize_output.md
흐름 연결(판정 → 재질의 → 출력)은 src/pipeline.py
"""
from __future__ import annotations

from src.normalize import judge
from src.normalize.candidates import OWN_CLIENT
from src.normalize.judge import LABELS, JevError, _by_id, call, item_question, state_text

# 재질의 끔: 개발용 200건에서 호출 1,289번(전체의 13%)으로 자동 반영 13건뿐 (#70 비교). 다른 모델에서 다시 볼 때 True
RETRY = False
RETRY_TOP = 3       # 재질의 보기: 1차 확률 상위 표준 ID 최대 3개 (+ 라벨)
SUGGEST_MIN = 0.1   # HR 제안에 넣을 최소 확률 (씨쁠쁠 → C# 0.08 같은 엉뚱한 제안 방지)
HR_LABELS = ("HR_REVIEW:UNDECIDABLE", "HR_REVIEW:NEW")


def _model(r: dict) -> str:
    """기준값을 볼 모델. 별칭은 저장한 모델 (기본 모델 기준으로 보면 대체 모델이 저장한 별칭이 매번 HR로 감)"""
    return r.get("source") or r["by"].removesuffix("-retry")


def thresholds(kind: str | None = None, model: str | None = None) -> tuple[float | None, float]:
    """(자동 확정, 제안 표시) 기준값. 자동은 judge.auto_threshold (모델·유형별), 제안은 그 모델 값 → 없으면 기본 모델 값."""
    review = judge.model_config(model if model in judge.models()["models"] else None)["thresholds"].get("review")
    return judge.auto_threshold(model, kind), review or judge.model_config()["thresholds"]["review"]


def _name(cid: str | None) -> str | None:
    return _by_id().get(cid, {}).get("name") if cid else None


# ---------------------------------------------------------------------------
# 분기
# ---------------------------------------------------------------------------

def route(r: dict) -> str:
    """AUTO / RETRY / HR. 판정 결과의 type·by로 그 유형·모델의 기준값을 쓴다."""
    auto, review = thresholds(r.get("type"), _model(r))
    if r["by"] == "rule":
        return "AUTO"
    if r["by"] == "error" or r["decision"] in HR_LABELS:     # HR 별칭이라도 라벨(HR_REVIEW:NEW 등) 결정은 HR로
        return "HR"
    if r.get("source") == "hr":                              # HR 확정 별칭은 확신도·모델 기준과 관계없이 확정
        return "AUTO"
    if r["confidence"] < review:
        return "HR"
    if auto is not None and r["confidence"] >= auto:        # 기준 미측정 모델은 자동 확정 안 함
        return "AUTO"
    return "RETRY" if RETRY else "HR"


def retry(mentions: list[dict], results: list[dict], near: list[str] | None = None) -> dict[str, dict]:
    """재질의 구간 mention을 상위 후보로 좁혀 한 요청으로 다시 묻는다. {mention_id: 새 답} (실패하면 빈 dict → HR)"""
    by_id = {m["mention_id"]: m for m in mentions}
    questions, qmap = {}, {}
    for i, r in enumerate(results):
        if route(r) != "RETRY" or r.get("reused"):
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
        resp = call(state, questions, kind="재질의")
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
    auto, review = thresholds(m["type"], _model(r))
    status, decision, conf, by, reason = route(r), r["decision"], r["confidence"], r["by"], r["reason"]
    hr_reason = None
    if status == "RETRY":
        if again and again["choice"] not in LABELS and auto is not None and again["confidence"] >= auto:
            status, decision, conf, by = "AUTO", again["choice"], again["confidence"], f"{r['by']}-retry"
            reason = f"재질의: {_name(decision)} 선택 (확률 {conf:.2f}) ← 1차 {r['reason']}"
        else:
            status, hr_reason = "HR", "LOW_CONFIDENCE"
            if again:
                reason += f" / 재질의 {again['choice']} {again['confidence']:.2f}"
    elif status == "HR":
        hr_reason = ("ERROR" if r["by"] == "error" else
                     decision.split(":")[1] if decision in HR_LABELS else "LOW_CONFIDENCE")
    if status == "AUTO" and (decision == "EXCLUDED" or (m["type"] == "CLIENT" and decision == OWN_CLIENT)):
        status = "EXCLUDED"                                 # Jev가 자사(C80)를 골라도 규칙과 같이 제외

    hr = status == "HR"
    show = hr and r["by"] != "error" and r["confidence"] >= review     # review 미만은 제안 없이
    return {
        "mention_id": m["mention_id"],
        "row_id": m["row_id"],
        "type": m["type"],
        "source_field": m["source_field"],
        "fragment_index": m["fragment_index"],              # 칸 안 순번 (0부터)
        "raw": m["raw"],
        "status": status,                                   # AUTO / EXCLUDED / HR
        "standard_id": decision if status == "AUTO" else None,
        "standard_name": _name(decision) if status == "AUTO" else None,
        "hr_reason": hr_reason,                             # NEW / UNDECIDABLE / LOW_CONFIDENCE / ERROR
        "suggestions": _suggestions(r["probabilities"]) if show else [],
        "confidence": round(conf, 3),
        "by": by,                                           # rule / alias / jev / jev-retry / error
        "model_version": judge.models()["models"].get(r["by"], {}).get("model"),   # 판정한 모델 버전 (규칙·별칭·실패는 null)
        "reason": reason,
    }
