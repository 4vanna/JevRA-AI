"""어려운 질문의 조건 표기 뽑기 (LLM). 분기 Jev가 '어려운 질문'으로 고른 질문만 여기로 온다.

LLM은 조건 표기를 질문 글자 그대로 뽑기만 한다. 표준 ID는 만들지 않는다 (연결은 Jev, query.conditions).
결과는 Jev 낱말 라벨(query.pick)과 같은 모양 {종류: [(조각, 확신)]}이라 뒤의 조각 정리·연결을 그대로 탄다.
질문에 없는 표기는 버린다 (지어낸 조건 방지). 프롬프트 예시는 지어낸 이름 (평가셋 문장 아님).
"""
from __future__ import annotations

import re

from preprocess import make_key
from llm import env, llm_json

SYSTEM = """너는 회사 인력·프로젝트 검색 챗봇의 질문에서 조건 이름을 뽑는다. JSON 객체 하나로 답한다.

규칙 (가장 중요):
- 질문에 나오는 고객사·프로젝트·기술·역할·직무·스킬셋·도메인·사람 이름은 하나도 빠뜨리지 않는다.
- text는 질문 속 글자를 그대로 복사한다. 번역·정식 명칭으로 바꾸기·철자 고치기·띄어쓰기 고치기 금지.
- 이름을 잘라내지 않는다. 앞뒤 번호·수식어·괄호·연도·차수도 이름의 일부다 ("제3생명", "SW 품질 담당", "2021 차세대 구축 2차").
- 이름 뒤 조사(은·는·이·가·을·를·로·으로·에서·랑·도)와 "쪽", "분야", "프로젝트", "직무", "스킬셋" 같은 말은 뺀다.
- 프로젝트 이름은 하나로 통째로 적는다. 이름 안의 고객사·연도는 쪼개서 따로 적지 않는다.
  "OO 프로젝트"처럼 회사 이름 뒤에 "프로젝트"만 붙었으면 그 회사는 clientIds.
- 기간·시점·인원 수·경력 연수는 적지 않는다 (따로 처리한다).
- 이전 대화가 있으면 이번 질문에서 새로 나온 이름만 적는다.

field:
- skillIds: 기술·언어·프레임워크·도구·제품 (자바, Spring, Kubernetes)
- roleIds: 프로젝트에서 맡는 역할 (PM, PL, DBA, 백엔드 개발자, 데이터 엔지니어, 운영 담당)
- jobIds: "직무" 앞의 이름. 또는 꾸밈말 없이 "개발자", "아키텍트"만 쓴 직군 표현
- skillsetIds: "스킬셋" 앞의 이름만
- domainIds: 산업·도메인 (통신, 금융, 제조, 공공, 미디어)
- clientIds: 고객사·회사·기관 이름
- projectIds: 특정 프로젝트 이름 ("~와 비슷한"의 기준 프로젝트도 여기)
- employeeName: 특정 사람 이름 (이름 끝 글자를 조사로 보고 자르지 않는다)

형식: {"conditions": [{"field": "...", "text": "..."}]}

예시 (이름은 지어낸 것):
질문: 가나물산 스마트 물류센터 WMS 고도화 2차 끝나고 QA 담당으로 들어간 팀원들 기술 보여줘
답: {"conditions": [{"field": "projectIds", "text": "가나물산 스마트 물류센터 WMS 고도화 2차"}, {"field": "roleIds", "text": "QA 담당"}]}
질문: 3월부터 들어갈 수 있는 제3보험 쪽 엣지 플랫폼 엔지니어 중 노드js 되는 사람 5명
답: {"conditions": [{"field": "domainIds", "text": "제3보험"}, {"field": "roleIds", "text": "엣지 플랫폼 엔지니어"}, {"field": "skillIds", "text": "노드js"}]}"""

MODEL = env("CHATBOT_PARSE_MODEL") or "gpt-4o"   # 조건 표기 추출 모델 (되묻는 문장은 CHATBOT_LLM_MODEL 그대로)
TIMEOUT = 5         # 초. 정상 호출은 1.5초 안 (실측 평균 0.9초). 넘으면 재시도 없이 Jev 낱말 라벨로 (가끔 60초까지 응답이 없음)

# LLM 칸 → Jev 낱말 라벨 종류 (역할·직무·스킬셋은 'work': 뒤의 조각 정리가 표시 단어로 가른다)
KIND = {"skillIds": "skillIds", "clientIds": "clientIds", "domainIds": "domainIds", "roleIds": "work", "jobIds": "work",
        "skillsetIds": "work", "employeeName": "employeeName", "projectIds": "projectIds"}


def picks(question: str, user_message: str) -> dict[str, list[tuple[str, float]]]:
    """질문 → {종류: [(조각, 1.0)]}. 질문에 없는 표기는 버린다. LLMError는 호출하는 쪽이 받아 Jev 방식으로."""
    ans = llm_json(SYSTEM, user_message + f"\n질문: {question}", model=MODEL, timeout=TIMEOUT, retries=0)
    key_q = make_key(question)
    out: dict[str, list[tuple[str, float]]] = {}
    for c in ans.get("conditions") or []:
        if not isinstance(c, dict) or not isinstance(c.get("text"), str):
            continue
        text, kind = c["text"].strip(), KIND.get(c.get("field"))
        if kind in ("projectIds", "clientIds") and re.search(r"\s*프로젝트$", text):
            text = re.sub(r"\s*프로젝트$", "", text)            # "한미반도체 프로젝트": 한 낱말 + 프로젝트는 고객사
            kind = "clientIds" if len(text.split()) == 1 else kind
        if not kind or not text or make_key(text) not in key_q:
            continue
        for word in ("스킬셋", "직무"):                        # "금융 스킬셋"은 도메인이 아니라 스킬셋 (표시 단어가 이긴다)
            if re.search(re.escape(text) + r"\s*" + word, question):
                kind = "work"
        if (text, 1.0) not in out.setdefault(kind, []):
            out[kind].append((text, 1.0))
    return out
