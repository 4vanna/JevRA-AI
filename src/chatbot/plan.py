"""질문 해석(query) → 화면이 쓸 네 칸: 분기 · 찾을 것 · 보여줄 것 · 펼칠 정보 (+ 범위, 성장 확인의 비교 기술)

    목적 7개 → 분기 4개. 분기마다 찾을 것·보여줄 것·기본 펼칠 것 (intent 는 세부 목적으로 그대로 둠)
      people    사람 찾기·투입 가능·단기 지원   → 사람 목록, 관계 그래프
      similar   비슷한 경험 (기준 프로젝트 있을 때) → 사람 목록, 관계 그래프
      aggregate 끝난 프로젝트 점검·기술 분포     → 인원 수 집계
      growth    성장 확인                        → 한 사람, 평균 대비
    펼칠 정보: 질문 해석 LLM 이 뽑은 것 (query["expand"]). 해석을 거치지 않은 응답(되묻기 보기 고르기)만 낱말 규칙
"""
from __future__ import annotations

import functools
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "preprocess"), os.path.join(HERE, "..", "normalize")]
from preprocess import _standard  # noqa: E402

BRANCH = {"employee_search": "people", "available_staff": "people", "short_term_support": "people",
          "similar_experience": "similar", "project_review": "aggregate", "skill_distribution": "aggregate", "growth_check": "growth"}
FIND = {"people": "people", "similar": "people", "aggregate": "count", "growth": "person"}
VIEW = {"people": "graph", "similar": "graph", "aggregate": "aggregate", "growth": "average"}
# 말하지 않았을 때 기본 펼칠 것: 그냥 사람 찾기는 없음, 투입·단기 지원은 지금 하는 프로젝트를 봐야 해서 프로젝트
EXPAND_DEFAULT = {"employee_search": [], "available_staff": ["project"], "short_term_support": ["project"],
                  "similar_experience": ["project", "role"], "project_review": ["skill", "role"], "skill_distribution": ["skill"],
                  "growth_check": []}
EXPAND_WORD = {"기술": "skill", "스택": "skill", "도메인": "domain", "고객사": "client", "프로젝트": "project", "역할": "role",
               "이력": "project", "경력": "project"}
# 펼칠 것 = 보여달라는 관계: 조사 "의" 뒤("사람들의 도메인") 또는 "알려줘·보여줘·뭐" 앞("도메인 알려줘"). 이름 바로 뒤("금융 도메인")는 조건
_W = "|".join(EXPAND_WORD)
EXPAND_RE = re.compile(rf"(?:의|들)\s*({_W})|({_W})\s*(?:은|는|을|를|이|가|도)?\s*(?:알려|보여|뭐|무엇|어떤|어때|정리)")


@functools.lru_cache(maxsize=1)
def names() -> dict[str, str]:
    """표준 ID → 이름. ID 앞글자(S·MS·C·P·R·D…)가 섹션마다 달라 한 사전에 담는다."""
    out = {}
    for rows in _standard().values():
        for r in rows:
            if "id" in r:
                out[r["id"]] = str(next(v for k, v in r.items() if k != "id"))
    return out


def plan(q: dict, question: str, member_skill_ids: dict[str, list[str]]) -> dict:
    """query → {branch, find, view, expand, scope} (+ growth 는 비교할 기술 focus)"""
    intent = q.get("intent")
    f = q.get("filters") or {}
    if intent == "similar_experience" and not (q.get("target") or {}).get("similarToProjectId"):
        intent = "employee_search"        # 고객사로 찾기("SK텔레콤 프로젝트에서 Java 한 사람")는 사람 찾기. 비슷한 경험은 기준 프로젝트가 있을 때만
    branch = BRANCH.get(intent, "people")
    said = q["expand"] if "expand" in q else list(dict.fromkeys(EXPAND_WORD[a or b] for a, b in EXPAND_RE.findall(question)))
    out = {"branch": branch, "find": FIND[branch], "view": VIEW[branch], "expand": said or EXPAND_DEFAULT.get(intent, []),
           "scope": f.get("scope") or "all"}
    if branch == "growth":
        skills = f.get("skillIds") or []
        out["focus"] = {"via": "기술", "skillIds": skills, "memberSkillIds": [m for s in skills for m in member_skill_ids.get(s, [])],
                        "skillsetIds": f.get("skillsetIds") or [], "names": [names().get(s, s) for s in skills]}
    return out


def decorate(r: dict, question: str, member_skill_ids: dict[str, list[str]]) -> dict:
    """query 응답에 조건 이름(name)과 네 칸을 붙임 (제자리). 모호한 조건(관련 ID 여러 개)의 이름은 질문 표기 그대로"""
    if r.get("type") == "query":
        n = names()
        for x in r.get("resolved") or []:
            x["name"] = x["text"] if x.get("vague") else ", ".join(n.get(i, i) for i in x.get("standardIds") or []) or None
        r.update(plan(r, question, member_skill_ids))
    return r


if __name__ == "__main__":   # 자체 점검
    ms = {"S001": ["MS001"]}
    assert plan({"intent": "project_review", "filters": {}}, "", ms)["view"] == "aggregate"
    assert plan({"intent": "similar_experience", "filters": {}, "target": {}}, "", ms)["branch"] == "people"   # 기준 프로젝트 없으면 사람 찾기
    assert plan({"intent": "employee_search", "filters": {}}, "사람들의 도메인 알려줘", ms)["expand"] == ["domain"]
    assert plan({"intent": "employee_search", "filters": {}, "expand": []}, "금융 도메인 PM", ms)["expand"] == []
    g = plan({"intent": "growth_check", "filters": {"skillIds": ["S001"]}}, "", ms)
    assert (g["view"], g["focus"]["memberSkillIds"]) == ("average", ["MS001"])
    print("ok")
