"""비교 도구 compare_people (분기 ④ 성장 확인, JEV-193): 한 명 vs 같은 기술·스킬셋 보유자 평균

    입력  args = {"focus": route() 의 focus}  {skillIds, memberSkillIds, skillsetIds, names}
          prev["search_people"]["candidates"][0]["employeeId"] = 대상 (검색 결과 형식 그대로, 분기 ④ 전용 칸 없음)
    데이터 backend.py 로 직접 가져온다 (#139, 검색 결과에 비교 집단을 싣지 않음)
          backend.capabilities(대상)  {"employeeId", "careerYears", "memberSkills": {MS ID: 숙련도 0~3}, "skillsets": {SS ID: {"level": 1~5, "years"}}}
          backend.holders(기준 ID)    [{"employeeId", "careerYears"?, "level", "years"?}]  그 보유기술·스킬셋을 가진 사람만 (보이는 범위는 백엔드 권한)
    출력  {"status": "ok", "table": {...}, "points": [...], "basis": {...}}
          비교 기준을 못 정하면 {"status": "error", "kind": "ask", "error", "ask": {"about": "basis", "question", "options"}}
              에이전트는 재실행하지 않고 멈춘다 (이어서 실행은 #137). 비교할 사람이 없으면 kind missing (재실행 안 함)
          백엔드 오류는 backend 의 kind 그대로 {"status": "error", "kind": network | request | missing} (재실행 규칙은 #136)

    비교 기준 (위에서 먼저 맞는 것)
        1. 질문의 기술 → 보유기술(focus.memberSkillIds) 중 대상이 가졌거나 보유자가 있는 첫 번째
        2. 질문의 스킬셋(focus.skillsetIds) 중 대상이 가진 첫 번째
        3. 대상이 가진 스킬셋 중 그 직무 경력(years)이 가장 긴 것
        4. 없으면 기준 없음 (되묻기용 보기 = 대상의 보유기술, 숙련도 높은 순 3개)

    지표 (두 개, 산점도 축과 같음)
        보유기술 기준  level = 숙련도 (0 없음 · 1 하 · 2 중 · 3 상, 대상에게 없으면 0)   years = 총 경력(년)
        스킬셋 기준    level = 스킬셋 수준 (Lv.1~5)                                     years = 그 직무 경력(년)
    평균 = 기준을 가진 비교 집단(대상 본인 제외)의 산술 평균, 소수 둘째 자리. 비교 집단이 0명이면 None
    점수는 서버가 준 값만 쓴다 (새 점수를 만들지 않음).
"""
from __future__ import annotations

from statistics import mean

import backend

QUESTION = "어떤 기술을 기준으로 평균과 비교할까요?"
OPTIONS = 3


def _avg(xs: list) -> float | None:
    xs = [x for x in xs if isinstance(x, (int, float))]
    return round(mean(xs), 2) if xs else None


def _basis(me: dict, focus: dict) -> dict | None:
    """비교 기준 → {type, id, rows(보유자), level·years(대상 값)}. 보유자는 backend.holders()"""
    mine_ms = me.get("memberSkills") or {}
    for ms in focus.get("memberSkillIds") or []:
        rows = backend.holders(member_skill_id=ms)
        if ms in mine_ms or rows:
            return {"type": "memberSkill", "id": ms, "rows": rows, "level": mine_ms.get(ms, 0), "years": me.get("careerYears")}
    mine = me.get("skillsets") or {}
    ss = next((s for s in focus.get("skillsetIds") or [] if s in mine), None) \
        or max(mine, key=lambda s: (mine[s].get("years") or 0), default=None)
    if ss:
        return {"type": "skillset", "id": ss, "rows": backend.holders(skillset_id=ss),
                "level": mine[ss].get("level"), "years": mine[ss].get("years")}
    return None


def _no_basis(me: dict) -> dict:
    from query import member_skill_ids   # 보유기술 → 기술 ID (보기를 고르면 질문 조건 skillIds 로 들어감)
    to_skill = {m: s for s, ms in member_skill_ids().items() if s.startswith("S") for m in ms or []}
    from agent import names
    n, held = names(), me.get("memberSkills") or {}
    skills = dict.fromkeys(to_skill[m] for m in sorted(held, key=lambda m: -held[m]) if m in to_skill)
    return {"status": "error", "kind": "ask", "error": "비교 기준 없음: 질문에 기술·스킬셋이 없고 대상에게 스킬셋도 없음",
            "ask": {"about": "basis", "question": QUESTION,
                    "options": [{"label": n.get(s, s), "field": "skillIds", "standardId": s} for s in list(skills)[:OPTIONS]]}}


def run(args: dict, prev: dict) -> dict:
    people = (prev.get("search_people") or {}).get("candidates") or []
    if not people or not people[0].get("employeeId"):
        return {"status": "error", "kind": "missing", "error": "비교할 사람 없음"}
    try:                                  # ponytail: 이름 검색이 여러 명이면 첫 사람. 동명이인 되묻기는 search_people 쪽 (#137)
        me = backend.capabilities(people[0]["employeeId"])
        b = _basis(me, args.get("focus") or {})
    except backend.BackendError as e:
        return {"status": "error", "kind": e.kind, "error": str(e)}
    if not b:
        return _no_basis(me)
    from agent import names
    n = names()
    name = n.get(b["id"], b["id"])
    if b["type"] == "memberSkill":
        name = ((args.get("focus") or {}).get("names") or [name])[0]
        metrics = [{"key": "level", "label": f"{name} 숙련도"}, {"key": "years", "label": "총 경력(년)"}]
        years = "careerYears"
    else:
        metrics = [{"key": "level", "label": f"{name} 수준"}, {"key": "years", "label": "직무별 경력(년)"}]
        years = "years"
    holders = [r for r in b["rows"] if r.get("employeeId") != me["employeeId"]]   # 평균은 본인 제외
    return {"status": "ok",
            "basis": {"type": b["type"], "id": b["id"], "name": name, "peers": len(holders)},
            "table": {"metrics": metrics,
                      "people": [{"employeeId": me["employeeId"], "values": {"level": b["level"], "years": b["years"]}}],
                      "average": {"level": _avg([r.get("level") for r in holders]), "years": _avg([r.get(years) for r in holders])}},
            "points": [{"employeeId": me["employeeId"], "level": b["level"], "years": b["years"], "self": True}]
                      + [{"employeeId": r["employeeId"], "level": r.get("level"), "years": r.get(years), "self": False} for r in holders]}
