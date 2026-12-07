"""비교 도구 compare_people (분기 ④ 성장 확인, JEV-193): 한 명 vs 같은 기술·스킬셋 보유자 평균

    입력  args = {"focus": route() 의 focus}  {skillIds, memberSkillIds, skillsetIds, names}
          prev["search_people"] = {"candidates": [대상 1명], "peers": [비교 집단]}   peers 는 백엔드가 보냄 (#123 댓글의 형식)
              사람 = {"employeeId", "careerYears", "memberSkills": {MS ID: 숙련도 0~3}, "skillsets": {SS ID: {"level": 1~5, "years"}}}
    출력  {"status": "ok", "table": {...}, "points": [...], "basis": {...}}
          비교 기준을 못 정하면 {"status": "error", "kind": "ask", "error", "ask": {"about": "basis", "question", "options"}}
              에이전트는 재실행하지 않고 멈춘다 (이어서 실행은 #137). 비교할 사람·peers 가 없으면 kind missing (재실행 안 함)

    비교 기준 (위에서 먼저 맞는 것)
        1. 질문의 기술 → 보유기술(focus.memberSkillIds) 중 누군가 가진 첫 번째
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

QUESTION = "어떤 기술을 기준으로 평균과 비교할까요?"
OPTIONS = 3


def _avg(xs: list) -> float | None:
    xs = [x for x in xs if isinstance(x, (int, float))]
    return round(mean(xs), 2) if xs else None


def _basis(me: dict, peers: list[dict], focus: dict) -> dict | None:
    """비교 기준 → {type, id, level(사람→값), years(사람→값), has(사람→bool)}"""
    everyone = [me, *peers]
    ms = next((m for m in focus.get("memberSkillIds") or []
               if any(m in (p.get("memberSkills") or {}) for p in everyone)), None)
    if ms:
        return {"type": "memberSkill", "id": ms, "has": lambda p: ms in (p.get("memberSkills") or {}),
                "level": lambda p: (p.get("memberSkills") or {}).get(ms, 0), "years": lambda p: p.get("careerYears")}
    mine = me.get("skillsets") or {}
    ss = next((s for s in focus.get("skillsetIds") or [] if s in mine), None) \
        or max(mine, key=lambda s: (mine[s].get("years") or 0), default=None)
    if ss:
        return {"type": "skillset", "id": ss, "has": lambda p: ss in (p.get("skillsets") or {}),
                "level": lambda p: p["skillsets"][ss].get("level"), "years": lambda p: p["skillsets"][ss].get("years")}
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
    found = prev.get("search_people") or {}
    people, peers = found.get("candidates") or [], found.get("peers")
    if not people:
        return {"status": "error", "kind": "missing", "error": "비교할 사람 없음"}
    if peers is None:
        return {"status": "error", "kind": "missing", "error": "비교 집단(peers) 없음: 서버 검색 결과에 peers 가 필요"}
    me = people[0]                        # ponytail: 이름 검색이 여러 명이면 첫 사람. 동명이인 되묻기는 search_people 쪽
    peers = [p for p in peers if p.get("employeeId") != me.get("employeeId")]
    b = _basis(me, peers, args.get("focus") or {})
    if not b:
        return _no_basis(me)
    from agent import names
    n = names()
    name = n.get(b["id"], b["id"])
    if b["type"] == "memberSkill":
        name = ((args.get("focus") or {}).get("names") or [name])[0]
        metrics = [{"key": "level", "label": f"{name} 숙련도"}, {"key": "years", "label": "총 경력(년)"}]
    else:
        metrics = [{"key": "level", "label": f"{name} 수준"}, {"key": "years", "label": "직무별 경력(년)"}]
    holders = [p for p in peers if b["has"](p)]
    point = lambda p, me_=False: {"employeeId": p.get("employeeId"), "level": b["level"](p), "years": b["years"](p), "self": me_}
    return {"status": "ok",
            "basis": {"type": b["type"], "id": b["id"], "name": name, "peers": len(holders)},
            "table": {"metrics": metrics,
                      "people": [{"employeeId": me.get("employeeId"), "values": {"level": b["level"](me), "years": b["years"](me)}}],
                      "average": {"level": _avg([b["level"](p) for p in holders]), "years": _avg([b["years"](p) for p in holders])}},
            "points": [point(me, True)] + [point(p) for p in holders]}
