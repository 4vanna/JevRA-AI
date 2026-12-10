"""비교 도구 compare_people (분기 ④ 성장 확인, JEV-193): 한 명 vs 같은 기술·스킬셋 보유자 평균

    입력  args = {"focus": route() 의 focus}  {skillIds, memberSkillIds, skillsetIds, names}
          prev["search_people"]["candidates"][0]["employeeId"] = 대상 (검색 결과 형식 그대로, 분기 ④ 전용 칸 없음)
    데이터 backend.py 로 직접 가져온다 (#139, 검색 결과에 비교 집단을 싣지 않음)
          backend.capabilities(대상)  {"employeeId", "careerYears", "memberSkills": {MS ID: 숙련도 0~3}, "skillsets": {SS ID: {"level": 1~5, "years"}}}
          backend.holders(기준 ID)    [{"employeeId", "careerYears"?, "level", "years"?}]  그 보유기술·스킬셋을 가진 사람만 (보이는 범위는 백엔드 권한)
    출력  {"status": "ok", "table": {...}, "points": [...], "basis": {...}}
          비교 기준을 못 정하면 {"status": "ask", "ask": {"about": "basis", "question", "options"}}
              에이전트가 되묻고, 고른 기술을 조건에 더해 이 단계부터 다시 (#137). 비교할 사람이 없으면 kind missing (재실행 안 함)
          백엔드 오류는 backend 의 kind 그대로 {"status": "error", "kind": network | request | missing} (재실행 규칙은 #136)

    비교 기준 (위에서 먼저 맞는 것)
        1. 질문의 기술 → 보유기술(focus.memberSkillIds) 중 대상이 가진 첫 번째 (대상에게 없으면 수준 0으로 비교하지 않음)
        2. 질문의 스킬셋(focus.skillsetIds) 중 대상이 가진 첫 번째
        3. 질문에 기술·스킬셋이 없을 때만: 대상이 가진 스킬셋 중 그 직무 경력(years)이 가장 긴 것
        4. 없으면 기준 없음 → 되묻기 (보기 = 대상의 보유기술, 숙련도 높은 순 3개)
           질문한 기술·스킬셋으로 비교할 수 없을 때(대상에게 보유기술·스킬셋 없음)도 다른 것으로 바꾸지 않고 되묻는다

    지표 (두 개, 산점도 축과 같음)
        보유기술 기준  level = 숙련도 (0 없음 · 1 하 · 2 중 · 3 상)   years = 총 경력(년)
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
    # 후보가 여러 개면 대상이 실제로 가진 첫 번째. 없는 기술을 수준 0으로 비교하지 않는다 (#181)
    if ms := next((m for m in focus.get("memberSkillIds") or [] if m in mine_ms), None):
        return {"type": "memberSkill", "id": ms, "rows": backend.holders(member_skill_id=ms), "level": mine_ms[ms],
                "years": me.get("careerYears"), "grade": None}
    if focus.get("requireMemberSkill"):
        return None  # 기술을 명시했는데 이름이 없거나 보유 기록이 없으면 스킬셋으로 대신 비교하지 않는다.
    mine = me.get("skillsets") or {}
    ss = next((s for s in focus.get("skillsetIds") or [] if s in mine), None)
    if not ss and not _asked(focus):                                   # 질문한 것이 있으면 다른 스킬셋으로 바꾸지 않음
        ss = max(mine, key=lambda s: (mine[s].get("years") or 0), default=None)
    if ss:
        return {"type": "skillset", "id": ss, "rows": backend.holders(skillset_id=ss),
                "level": mine[ss].get("level"), "years": mine[ss].get("years"), "jobId": mine[ss].get("jobId"),
                "grade": mine[ss].get("jobGradeId")}
    return None


def _asked(focus: dict) -> bool:
    return bool(focus.get("skillIds") or focus.get("memberSkillIds") or focus.get("skillsetIds"))


def _no_basis(me: dict, focus: dict) -> dict:
    from query import member_skill_ids   # 보유기술 → 기술 ID (보기를 고르면 질문 조건 skillIds 로 들어감)
    to_skill = {m: s for s, ms in member_skill_ids().items() if s.startswith("S") for m in ms or []}
    from agent import names
    n, held = names(), me.get("memberSkills") or {}
    skills = dict.fromkeys(to_skill[m] for m in sorted(held, key=lambda m: -held[m]) if m in to_skill)
    asked = list(dict.fromkeys([*(focus.get("names") or []), *(n.get(s, s) for s in focus.get("skillsetIds") or [])]))
    question = f"이 직원은 {', '.join(asked)} 보유 기록이 없어 비교할 수 없어요. 어떤 기술로 비교할까요?" if asked else QUESTION
    return {"status": "ask", "error": "비교 기준 없음: " + ("질문한 기술·스킬셋으로 비교할 수 없음" if asked else "질문에 기술·스킬셋이 없고 대상에게 스킬셋도 없음"),
            "ask": {"about": "basis", "question": question,
                    "options": [{"label": n.get(s, s), "field": "skillIds", "standardId": s} for s in list(skills)[:OPTIONS]]}}


def run(args: dict, prev: dict) -> dict:
    people = (prev.get("search_people") or {}).get("candidates") or []
    if not people or not people[0].get("employeeId"):
        return {"status": "error", "kind": "missing", "error": "비교할 사람 없음"}
    focus = args.get("focus") or {}
    try:                                  # 동명이인은 search_people 이 되물어 한 명만 온다 (#137)
        me = backend.capabilities(people[0]["employeeId"])
        b = _basis(me, focus)
    except backend.BackendError as e:
        return {"status": "error", "kind": e.kind, "error": str(e)}
    if not b:
        return _no_basis(me, focus)
    from agent import names
    from query import member_skill_ids
    n = names()
    name = n.get(b["id"], b["id"])
    if b["type"] == "memberSkill":                                     # 보유기술 이름 대신 질문한 기술 이름 (되묻기로 기술이 늘어도 비교한 것)
        ms = member_skill_ids()
        name = next((label for s, label in zip(focus.get("skillIds") or [], focus.get("names") or []) if b["id"] in (ms.get(s) or [])), name)
        metrics = [{"key": "level", "label": f"{name} 숙련도"}, {"key": "years", "label": "총 경력(년)"}]
        years = "careerYears"
    else:
        metrics = [{"key": "level", "label": f"{name} 수준"}, {"key": "years", "label": "직무별 경력(년)"}]
        years = "years"
    holders = [r for r in b["rows"] if r.get("employeeId") != me["employeeId"]]   # 평균은 본인 제외
    return {"status": "ok",
            "basis": {"type": b["type"], "id": b["id"], "name": name, "peers": len(holders), "jobId": b.get("jobId")},
            "table": {"metrics": metrics,
                      "people": [{"employeeId": me["employeeId"], "values": {"level": b["level"], "years": b["years"]}}],
                      "average": {"level": _avg([r.get("level") for r in holders]), "years": _avg([r.get(years) for r in holders])}},
            "points": [{"employeeId": me["employeeId"], "level": b["level"], "years": b["years"], "grade": b.get("grade"), "self": True}]
                      + [{"employeeId": r.get("employeeId"), "name": r.get("name"), "level": r.get("level"), "years": r.get(years),
                          "grade": r.get("grade") if b["type"] == "skillset" else None, "self": False} for r in holders]}
