"""비교용: 이전 방식(LLM 질문 해석 → 표준 항목 연결)의 build_query. 시험용 평가셋 비교가 끝나면 지운다.

    python eval/questions.py --method llm

LLM(src/chatbot/llm.py)이 intent와 조건 표기를 뽑고, 연결 Jev(query._judge)가 표준 ID로 잇는다.
분기·응답 만들기는 src/chatbot/query.respond 그대로 (Jev 첫 요청의 조각 선택 답은 쓰지 않음).
"""
import json
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "chatbot"))
import query as Q  # noqa: E402
from llm import llm_json  # noqa: E402
from preprocess import make_key  # noqa: E402

SYSTEM = """너는 회사 인력·프로젝트 검색 챗봇의 질문 해석기다. 질문에서 검색 목적(intent)과 조건을 뽑아 JSON 객체 하나로 답한다.

조건 표기 규칙 (가장 중요):
- 질문에 나오는 고객사·프로젝트·기술·역할·직무·스킬셋·도메인은 하나도 빠뜨리지 않는다.
- text는 질문 속 글자를 그대로 복사한다. 번역·정식 명칭으로 바꾸기·철자 고치기·띄어쓰기 고치기 금지.
- 이름을 잘라내지 않는다. 앞뒤 번호·수식어·괄호·연도·차수도 이름의 일부다 ("제3생명", "SW 품질 담당", "2021 차세대 구축 2차").
- 이름 뒤 조사(은·는·이·가·을·를·로·으로·에서·랑·도)와 "쪽", "분야", "프로젝트", "직무", "스킬셋" 같은 말은 뺀다.
- 프로젝트 이름은 하나로 통째로 적는다. 이름 안의 고객사·연도는 쪼개서 따로 적지 않는다.
  "OO 프로젝트"처럼 회사 이름 뒤에 "프로젝트"만 붙었으면 그 회사는 clientIds.
- 쉼표나 슬래시로 붙은 도메인 이름은 하나다 ("교육/연구").

intent (위에서부터 먼저 맞는 것 하나):
""" + "\n".join(f"- {k}: {v}" for k, v in Q.INTENTS.items()) + """

conditions의 field:
- skillIds: 기술·언어·프레임워크·도구·제품 (자바, Spring, Kubernetes)
- roleIds: 프로젝트에서 맡는 역할 (PM, PL, DBA, 백엔드 개발자, 데이터 엔지니어, UX 디자이너, 운영 담당). "~로 참여", "~ 해본"의 역할도 여기
- jobIds: "직무" 앞의 이름. 또는 꾸밈말 없이 "개발자", "아키텍트"만 쓴 직군 표현
- skillsetIds: "스킬셋" 앞의 이름만
- domainIds: 산업·도메인 (통신, 금융, 제조, 공공, 미디어)
- clientIds: 고객사·회사 이름
- projectIds: 조건으로 거는 특정 프로젝트 이름. "~와 비슷한"의 기준 프로젝트는 여기 넣지 말고 similarProject에만
- certificationIds: 자격증, teamIds: 팀 이름

그 밖의 칸 (없으면 null):
- availability: 투입·지원이 가능해야 하는 시점 표현 원문 ("5월", "다음 달")
- period: 프로젝트를 수행한 시기 표현 원문 ("작년", "2022년"). 프로젝트 이름 안의 연도는 아니다
- employeeName: 특정 사람 이름 (이름 끝 글자를 조사로 보고 자르지 않는다)
- similarProject: "~와 비슷한 경험"의 기준 프로젝트 이름 원문
- projectStatus: 끝난·종료된 프로젝트면 "ended"
- minCareerYears: "N년 차 이상"이면 N (숫자)
- limit: "상위 N명"이면 N (숫자)

이전 대화가 있으면 이전 조건은 이미 반영돼 있으니, 이번 질문에서 새로 더해진 조건만 적는다. intent는 이번 질문까지 반영한 최종 목적.

예시 (이름은 지어낸 것):
질문: 가나물산 스마트 물류센터 WMS 고도화 2차 끝나고 QA 담당으로 들어간 팀원들 기술 보여줘
답: {"intent": "project_review", "conditions": [{"field": "projectIds", "text": "가나물산 스마트 물류센터 WMS 고도화 2차"}, {"field": "roleIds", "text": "QA 담당"}], "availability": null, "period": null, "employeeName": null, "similarProject": null, "projectStatus": "ended", "minCareerYears": null, "limit": null}
질문: 3월부터 들어갈 수 있는 제3보험 쪽 엣지 플랫폼 엔지니어 중 노드js 되는 사람 5명
답: {"intent": "available_staff", "conditions": [{"field": "domainIds", "text": "제3보험"}, {"field": "roleIds", "text": "엣지 플랫폼 엔지니어"}, {"field": "skillIds", "text": "노드js"}], "availability": "3월", "period": null, "employeeName": null, "similarProject": null, "projectStatus": null, "minCareerYears": null, "limit": 5}"""

# 연결 못 한 표기는 다른 칸으로 한 번 더 (LLM이 칸을 헷갈린 경우)
FALLBACK = {"projectIds": ["clientIds", "domainIds"], "clientIds": ["projectIds"], "skillIds": ["skillsetIds", "roleIds"],
            "roleIds": ["skillIds", "jobIds"], "jobIds": ["roleIds", "skillsetIds"], "skillsetIds": ["roleIds", "skillIds"]}


def link(question: str, items: list[tuple[str, str]]) -> list[dict]:
    out = Q._judge(question, items)
    for alt in range(2):
        todo = [(i, FALLBACK[r["field"]][alt]) for i, r in enumerate(out)
                if r["status"] == "unresolved" and len(FALLBACK.get(r["field"], [])) > alt]
        if not todo:
            break
        again = Q._judge(question, [(f, re.sub(r"\s*프로젝트$", "", out[i]["text"]) or out[i]["text"]) for i, f in todo])
        for (i, _), r in zip(todo, again):
            if r["status"] == "linked" and r["confidence"] >= Q.CONFIDENT:
                out[i] = {**r, "text": out[i]["text"]}
    return out


def parse(req: dict, base: dict) -> dict:
    """LLM 질문 해석 → 검사한 결과. 질문에 없는 표기는 버린다."""
    ans = llm_json(SYSTEM, Q._user_message(req, base))
    q = req["question"]
    in_q = lambda v: v.strip() if isinstance(v, str) and v.strip() and make_key(v) in make_key(q) else None
    num = lambda v: int(v) if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()) else None
    conds, names = [], []
    for c in ans.get("conditions") or []:
        text = in_q(c.get("text")) if isinstance(c, dict) else None
        if not text:
            continue
        field = c.get("field")
        if field == "employeeName":
            names.append(text)
            continue
        for word, f in (("스킬셋", "skillsetIds"), ("직무", "jobIds")):
            if re.search(re.escape(text) + r"\s*" + word, q):
                field = f
        if field in Q.FIELD_TYPE and (field, text) not in conds:
            conds.append((field, text))
    similar = in_q(ans.get("similarProject"))
    if not similar and "비슷" in q:
        similar = next((t for f, t in conds if f == "projectIds"), None)
    return {"intent": ans.get("intent") if ans.get("intent") in Q.INTENTS else None, "conditions": conds,
            "availability": ans.get("availability"), "period": ans.get("period"),
            "employeeName": in_q(ans.get("employeeName")) or (names[0] if names else None), "similarProject": similar,
            "projectStatus": "ended" if ans.get("projectStatus") == "ended" else None,
            "minCareerYears": num(ans.get("minCareerYears")), "limit": num(ans.get("limit"))}


def build_query(req: dict, first: dict | None = None) -> dict:
    asked = req.get("askedAt") or "2026-11-25"
    base = Q._base(req)
    p = parse(req, base)
    items = [c for c in p["conditions"] if c[1] != p["similarProject"]]
    items += [("projectIds", p["similarProject"])] if p["similarProject"] else []
    resolved = link(req["question"], items)
    projects = [r["text"] for r in resolved if r["field"] == "projectIds" and r["status"] == "linked"]
    for r in resolved:
        if r["field"] == "clientIds" and r["status"] == "linked" and any(Q._in_project(req["question"], r["text"], t) for t in projects):
            r.update(status="excluded", standardIds=[], hrReason="IN_PROJECT_NAME")
    filters = json.loads(json.dumps(base["filters"]))
    target = dict(base["target"])
    for r in resolved:
        if r["status"] != "linked":
            continue
        if p["similarProject"] and r["text"] == p["similarProject"] and r["field"] == "projectIds":
            target["similarToProjectId"] = r["standardIds"][0]
            continue
        bucket = filters.setdefault(r["field"], [])
        bucket += [i for i in r["standardIds"] if i not in bucket]
    if filters.get("skillIds"):
        ms = [m for s in filters["skillIds"] for m in Q.member_skill_ids().get(s, [])]
        if ms:
            filters["memberSkillIds"] = list(dict.fromkeys(ms))
    if (avail := Q.resolve_month(p["availability"], asked)):
        filters["availability"] = avail
    if (period := Q.resolve_period(p["period"], asked)):
        filters["period"] = period
    if p["projectStatus"]:
        filters["projectStatus"] = p["projectStatus"]
    if p["minCareerYears"]:
        filters["minCareerYears"], filters["careerScope"] = p["minCareerYears"], "total"
    if p["employeeName"]:
        target["employeeName"] = p["employeeName"]
        resolved.append({"text": p["employeeName"], "field": "employeeName", "standardIds": [], "status": "name"})
    intent = p["intent"] or base["intent"] or "employee_search"
    if intent == "employee_search" and (filters.get("clientIds") or target.get("similarToProjectId")):
        intent = "similar_experience"
    return {"type": "query", "intent": intent,
            "filters": filters, "target": target, "resolved": resolved, "limit": p["limit"] or Q.DEFAULT_LIMIT}
