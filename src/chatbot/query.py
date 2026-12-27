"""(local 복사본: JevRA-AI src/chatbot/query.py 를 복사해 고침. 모호한 조건 = 관련 표준 ID 여러 개, 못 찾은 조건만 되묻기)
챗봇 질문 → 응답 (query / clarify / notice). 질문 해석과 표준 ID 고르기는 LLM, 확정 규칙·기간·되묻기는 코드 (Jev 호출 없음)

    입력 검사         빈 입력·2자 미만·500자 초과 → INVALID_INPUT
    질문 해석 (LLM 1) 처리 방식(검색 / 목적 되묻기 / 대상 되묻기 / 범위 밖)·목적(intent)·조건 표기(질문 글자 그대로 + 영문·정식 표기 힌트)
                     질문에 없는 표기는 버린다. "○○ (도메인) 스킬셋·직무"는 표시 단어가 종류를 정한다. 범위 밖이면 notice
    규칙 확정         일반 표현("금융" → 제1·제2금융), 꾸밈말 없는 직군("개발자"), 정규화 규칙(키 일치·역할 핵심어 "개발 DA" → DA).
                     LLM이 고른 종류 → 헷갈리기 쉬운 종류 → 나머지 표 순 (표시 단어가 있으면 그 표만)
                     "고객사 도메인 프로젝트"처럼 모든 낱말이 고객사·도메인이면 나눈다
    ID 고르기 (LLM 2) 규칙으로 못 끝낸 표기만. 모든 표에서 글자 비슷한 후보 + Jev 뜻 후보 → 같은 것 / 관련 / 없음
                     후보에 없는 ID는 버림
    연결 확인 (⑤-5)   후보가 있는데 하나로 못 정함(LLM② 실패·답이 후보 밖) → 후보 3개 + 빼고 찾기 + 직접 입력 되묻기
                     후보조차 없음(LLM② "없음") → 그 조건만 빼고 계속 / 이번 질문 조건이 하나도 연결 안 됨 → NOT_FOUND
    규칙              기간("다음 달", "5월"은 askedAt 기준), 끝난 프로젝트, N년 차 이상, N명
    되묻기            목적·대상 모호, 필수 칸(투입 시점·성장 확인 대상) 빔 → LLM이 되물을 문장 (실패하면 정해 둔 문구). 보기는 정해 둔 것
    이어지는 질문      history의 마지막 assistant query, 또는 pending 조건에 새 조건을 더한다 (목적은 앞 목적 그대로).
                     교체 요청("기술만 Java로 바꿔서")이면 그 칸을 지우고 바꾼다. 비교에서 새 기준을 말하면 이전 기준을 지운다
    사람              이름(employeeName)만 넘긴다. 이름 → 구성원 ID와 권한은 BE

요청·응답 형식: docs/chatbot_query.md
"""
from __future__ import annotations

import functools
import json
import math
import re

from src.normalize import judge
from src.normalize.candidates import FULL_LIST_MAX, index, key_of, record, resolve  # noqa: E402
from src.chatbot.llm import LLMError, env, llm_json  # noqa: E402
from src.preprocess.preprocess import _mention as mention, _standard, base_item, make_key, preprocess_client, preprocess_project, preprocess_role, preprocess_skill  # noqa: E402

# 조건 칸 → 정규화 유형 (확정 규칙·후보 목록)
FIELD_TYPE = {"skillIds": "SKILL", "roleIds": "ROLE", "domainIds": "DOMAIN", "clientIds": "CLIENT", "projectIds": "PROJECT",
              "certificationIds": "CERT_NAME", "jobIds": "JOB", "skillsetIds": "SKILLSET", "jobGradeIds": "JOB_GRADE",
              "teamIds": "TEAM", "memberSkillIds": "MEMBER_SKILL"}
TYPE_SECTION = {"SKILL": "skill", "ROLE": "role", "DOMAIN": "domain", "CLIENT": "client", "PROJECT": "project",
                "CERT_NAME": "certification", "JOB": "job", "SKILLSET": "skillset", "JOB_GRADE": "job_grade", "TEAM": "team", "MEMBER_SKILL": "member_skill"}
ITEM = {"SKILL": preprocess_skill, "CLIENT": preprocess_client, "PROJECT": preprocess_project, "ROLE": preprocess_role}
GENERIC_TYPES = ("DOMAIN",)       # 여러 표준 이름에 걸치는 일반 표현을 모두로 푸는 유형 (금융 → 제1금융·제2금융)
CROSS_FIELDS = ("skillIds", "roleIds", "jobIds", "skillsetIds", "domainIds", "clientIds", "projectIds")   # 못 찾으면 서로의 표도 찾는 칸
OWN_FIELDS = ("certificationIds", "teamIds")       # 자격증·팀 (#138). 다른 표 탐색에 끼우지 않고 이름이 정확히 같을 때만 (own_ids)
# ponytail: LLM① 프롬프트에 칸을 더하면 기존 해석이 흔들려(틀린 ID 증가, 2026-12-07 두 번 측정) 연결 단계 규칙으로만 찾는다
LINK_FIELDS = (*CROSS_FIELDS, *OWN_FIELDS)          # LLM이 뽑는 조건 칸
# 규칙 확정을 먼저 볼 헷갈리기 쉬운 종류 (그다음 프로젝트를 뺀 나머지 표)
NEAR = {"skillIds": ["skillIds", "roleIds"], "clientIds": ["clientIds", "domainIds"], "domainIds": ["domainIds", "clientIds"],
        "roleIds": ["roleIds", "jobIds", "skillsetIds"], "jobIds": ["jobIds", "roleIds", "skillsetIds"],
        "skillsetIds": ["skillsetIds", "roleIds", "jobIds"], "projectIds": ["projectIds", "clientIds"],
        "certificationIds": ["certificationIds"], "teamIds": ["teamIds"]}
MARKERS = {"스킬셋": "skillsetIds", "직무": "jobIds"}       # "○○ (도메인) 스킬셋·직무": 표시 단어가 종류를 정한다
BARE_JOB = {"개발자": "Software Development", "아키텍트": "Architect"}   # 꾸밈말 없이 직군만 쓴 말은 직무 (명세 규칙, 바로 확정). ID는 표준 목록에서 이름으로
# 조건이 아닌 일반어 (LLM이 뽑아도 버림)
STOP = {"사람", "사람들", "팀원", "팀원들", "인력", "경험", "기술", "역할", "직무", "스킬셋", "도메인", "고객사", "분야", "프로젝트", "개발", "운영", "구축", "설계"}   # 개발·운영…: "Java 개발한"의 하는 일 (역할 이름은 "개발자", "운영 담당"처럼)
CANDIDATE_TOP = 3                  # 후보 중 선택 보기 수
PICK_TOP = 15                      # ID 고르기: 표마다 글자 비슷한 후보 수. LLM이 고른 표가 작고(170개 이하) 글자가 하나도 안 겹치면 그 표는 전부
                                   # (한글 "소프트웨어 아키텍쳐"는 영문 이름과 안 겹쳐 ID 순 앞 N개로 잘림. 늘 전부 주면 LLM이 "애매함"을 더 답해 개발용이 떨어짐)

# 질문 해석(LLM①) 모델. local 2026-12-03 개발용3 103문항 + 펼칠 정보 24문항: gpt-4o 목적 78.6% · 조건 재현율 0.886 · 정밀도 0.842 · 펼칠 정보 95.8%
#   → gpt-4.1 80.6% · 0.895 · 0.864 · 95.8% (gpt-5-mini 는 이 호출 형식에서 HTTP 400)
PARSE_MODEL = env("CHATBOT_PARSE_MODEL") or "gpt-4.1"
PICK_MODEL = env("CHATBOT_PICK_MODEL") or "gpt-4o"      # 표준 ID 고르기(LLM②). 이번에 다시 재지 않아 그대로 (되묻는 문장은 CHATBOT_LLM_MODEL)
PARSE_TIMEOUT = 10                 # 초. 정상 호출은 1~2초 (가끔 응답이 오래 없음 → 1번 더 시도, 그래도 안 되면 TEMPORARY_ERROR)
PARSE_RETRIES = 1

INTENTS = {   # 위에서부터 먼저 맞는 것 하나
    "available_staff": "특정 시점(월)에 신규 프로젝트에 투입(배치)할 수 있는 인력. 새 프로젝트에 넣을 사람을 고른다",
    "short_term_support": "팀장이 자기 팀원 중 다른 팀·프로젝트를 잠시 도우러 내보낼 수 있는 사람 (팀장의 팀원 범위)",
    "project_review": "끝난(종료된) 프로젝트에서 팀원들이 쓴 기술·역할 점검",
    "growth_check": "특정 사람이 평균이나 연차 대비 얼마나 잘하는지, 경력 정체 여부",
    "skill_distribution": "전사나 특정 도메인·직무·스킬셋 인력의 기술 구성·분포, 인원 수 (집계)",
    "similar_experience": "기준이 되는 특정 프로젝트와 비슷한 경험이 있는 사람 (그 프로젝트와 견주는 말이 있을 때만)",
    "employee_search": "그 밖에 기술·역할·도메인·직무·고객사·프로젝트 경험·경력 조건에 맞는 사람 찾기",
}
BRANCH = {
    "QUERY": "검색 조건을 만들 수 있다: 무엇을 하려는지가 드러난다 — 조건에 맞는 사람 찾기, 투입 가능 인력, 단기 지원, "
             "전사·조직의 기술 구성이나 인원 집계, 끝난 프로젝트 점검, 특정 사람의 역량이 평균·연차 대비 어떤지(성장 확인), 비슷한 경험. "
             "이전 대화를 이어 조건을 더하는 질문, 되물은 것에 답한 질문도 여기",
    "CLARIFY_PURPOSE": "무엇을 하려는지가 드러나지 않는다: 조건이나 사람 이름만 말하고 무엇을 알고 싶은지 없는 막연한 요청",
    "CLARIFY_TARGET": "'그 사람', '그 프로젝트', '아까 그'처럼 가리키기만 하고 이름이 없는데, 이전 대화에서도 무엇인지 알 수 없다. "
                      "사람·프로젝트·고객사 이름이 질문에 나오면 대상을 아는 것이다",
    "OUT_OF_SCOPE": "구성원의 역량·경력·프로젝트 경험 검색이 아니다: 채용이 필요한 기술·인력이 부족한 기술(채용 판단), 누가 교육을 받아야 하는지(교육 대상 선정). 채용·교육 판단은 이번 서비스 범위 밖. 그 밖에 "
                    "급여·연봉, 인사평가 점수·등급, 승진 시기, 퇴사, 근태·휴가, "
                    "연락처·주소 같은 개인정보, 회사 밖 사람, 사내 업무 절차, 잡담",
}

# ---------------------------------------------------------------------------
# LLM이 보는 글. 예시 이름은 지어낸 것 (평가셋 문장 아님). 고친 뒤에는 eval/compare.py로 세 세트를 함께 본다
# ---------------------------------------------------------------------------
def _list(d):
    return "\n".join(f"- {k}: {v}" for k, v in d.items())


PARSE = f"""너는 회사 인력·프로젝트 검색 챗봇의 질문에서 처리 방식·검색 목적·조건 이름을 정한다. JSON 객체 하나로 답한다.

규칙 (가장 중요):
- 질문에 나오는 고객사·프로젝트·기술·역할·직무·스킬셋·도메인·사람 이름은 하나도 빠뜨리지 않는다.
- text는 질문 속 글자를 그대로 복사한다. 번역·정식 명칭으로 바꾸기·철자 고치기·띄어쓰기 고치기 금지.
- 이름을 잘라내지 않는다. 앞뒤 번호·수식어·괄호·연도·차수도 이름의 일부다 ("제3생명", "SW 품질 담당", "2021 차세대 구축 2차").
- 이름 뒤 조사(은·는·이·가·을·를·로·으로·에서·랑·도)와 "쪽", "분야", "프로젝트", "직무", "스킬셋" 같은 말은 뺀다.
- 프로젝트 이름은 하나로 통째로 적는다. 이름 안의 고객사·연도는 쪼개서 따로 적지 않는다.
  "OO 프로젝트"처럼 회사 이름 뒤에 "프로젝트"만 붙었으면 그 회사는 clientIds.
- 기간·시점·인원 수·경력 연수는 conditions에 적지 않는다 (시점·기간은 따로 처리, 경력은 career 칸).
- "Java 개발한", "운영해 본"처럼 하는 일을 말하는 동사("개발", "운영", "구축")는 역할·직무가 아니다. 적지 않는다.
- 이전 대화가 있으면 이번 질문에서 새로 나온 이름만 적는다.
- 이름이 아니어도 사람을 고를 요구(어떤 일의 경험: "결제 시스템 설계", "대규모 프로젝트 리딩")는 빠뜨리지 않는다.
  text는 질문 글자 그대로, field는 가장 가까운 칸 (어떤 일의 경험은 projectIds).
  이때 text는 그 일을 말하는 부분만 적는다. 따로 적은 다른 조건(기술·역할 이름)과 "경험", "풍부한", "~기반" 같은 꾸밈은 넣지 않는다.
  keywords: 그 일을 프로젝트 이름에서 찾을 핵심 낱말 1~3개 (업무·대상). 붙여 쓴 말은 나눠 적는다.
  "시스템", "프로젝트", "구축", "개발", "플랫폼"처럼 어느 프로젝트에나 있는 말은 넣지 않는다. 이름이 분명한 조건은 keywords를 비운다.
  "A이나 B", "A 또는 B"처럼 둘 중 하나면 되는 경험은 조건 하나로 적는다 (text는 그 부분 전체, keywords는 둘의 핵심 낱말).

preferred: 조건마다 "우대", "있으면 좋다", "선택 사항"인 조건만 true. 필수 조건은 false. 우대 조건도 conditions에 적는다.
sameProject: 고객사·도메인·프로젝트와 기술·역할을 같은 프로젝트에서 만족해야 하면 true.
  "A 고객사 프로젝트에서 B를 사용"은 true. 각각 별개 경험을 요구하면 false. 언급하지 않으면 null.

branch (처리 방식, 하나):
{_list(BRANCH)}

intent (검색 목적, 위에서부터 먼저 맞는 것 하나. 이전 대화를 이어 가는 질문이면 이전 intent 그대로):
{_list(INTENTS)}

field:
- skillIds: 기술·언어·프레임워크·도구·제품 (자바, Spring, Kubernetes)
- roleIds: 프로젝트에서 맡는 역할 (PM, PL, DBA, 백엔드 개발자, 데이터 엔지니어, 운영 담당)
- jobIds: "직무" 앞의 이름. 또는 꾸밈말 없이 "개발자", "아키텍트"만 쓴 직군 표현
- skillsetIds: "스킬셋" 앞의 이름만
- domainIds: 산업·도메인 (통신, 금융, 제조, 공공, 미디어)
- clientIds: 고객사·회사·기관 이름
- projectIds: 특정 프로젝트 이름 ("~와 비슷한"의 기준 프로젝트도 여기)
- employeeName: 특정 사람 이름 (이름 끝 글자를 조사로 보고 자르지 않는다)

프로젝트 이름은 구체적인 사업 이름이거나 어떤 일의 경험 요구일 때 projectIds. 고객사·도메인 이름 뒤에 "프로젝트"만 붙은 말은 프로젝트 이름이 아니다:
  "다라공사 제조 프로젝트" → clientIds "다라공사", domainIds "제조". 고객사·프로젝트 경험을 조건으로 사람을 찾는 것은 employee_search다.

질문한 사람의 역할도 본다: 팀장이 자기 사람을 다른 곳에 내보내는 것은 short_term_support, 영업·PM·HR이 새 프로젝트에 넣을 사람을 찾는 것은 available_staff.

branch 주의: "우리 팀에 ○○ 필요해"처럼 사람을 찾는 말은 사내 구성원 검색(QUERY). 채용·교육 판단을 직접 물을 때만 OUT_OF_SCOPE.
  조건 없이 전사 인력 분포·구성을 묻는 것도 QUERY (skill_distribution). 사람 이름만 있고 무엇을 알고 싶은지 모호하면 CLARIFY_PURPOSE.
  CLARIFY_PURPOSE는 intent를 하나로 정할 수 없을 때만이다. intent를 정할 수 있으면 조건이 적거나 없어도 QUERY (필요한 칸은 뒤에서 따로 되묻는다).

alias: 그 이름의 영문·정식 표기를 알면 적는다 (파이썬 → Python, 쿠버 → Kubernetes). 모르면 빈 문자열.

expand (펼칠 정보): 찾은 사람들에 대해 알고 싶어 하는 관계. 아래 값만, 없으면 [].
- skill: 기술·스택·언어·도구
- role: 프로젝트에서 맡은 역할
- domain: 산업·업종·도메인
- client: 고객사·회사·기관
- project: 프로젝트 목록·이력·경력 사항
사람을 거르는 말은 expand가 아니라 conditions다: "보험 도메인 QA", "Go 개발자", "물류 프로젝트 해 본 사람", "경력 10년 이상"은 expand [].
찾은 사람들의 그 관계를 묻거나 보여 달라고 하면 expand. 분포·점검 질문에서 세어 볼 대상도 expand.

career (총 경력 연수 조건, 년): {{"min": 이상, "max": 미만}} 또는 null. 숫자를 말하면 그대로, 수준을 말하면 아래 기준.
  신입·주니어·초급 → {{"min": null, "max": 7}} / 중견·미들·중급 → {{"min": 7, "max": 15}} / 시니어·고급·베테랑 → {{"min": 15, "max": null}}
  "N년 이상"·"N년차 이상" → min N · "N년 미만·이하" → max N(이하는 N+1) · "N년차 (안팎·정도)" → min N-2, max N+3.
  경력 말이 없으면 null. 직급 이름(PM·PL·팀장급)은 경력이 아니다.
projectStatus (프로젝트 진행 상태 조건): 이미 끝난 프로젝트만 보면 "ended", 지금 진행 중인 프로젝트만 보면 "ongoing", 상태를 따지지 않으면 null.
  앞으로의 일정(언제 끝나면 투입 등)은 상태 조건이 아니다 (null). 부정("안 끝난")은 뜻대로 바꾼다.

형식: {{"branch": "...", "intent": "...", "conditions": [{{"field": "...", "text": "...", "alias": "...", "keywords": [], "preferred": false}}], "expand": [...], "projectStatus": null, "career": null, "sameProject": null}}
employeeName도 conditions에 field로 적는다.

예시 (이름은 지어낸 것):
질문: 가나물산 스마트 물류센터 WMS 고도화 2차 끝나고 QA 담당으로 들어간 팀원들 기술 보여줘
답: {{"branch": "QUERY", "intent": "project_review", "conditions": [{{"field": "projectIds", "text": "가나물산 스마트 물류센터 WMS 고도화 2차", "alias": ""}}, {{"field": "roleIds", "text": "QA 담당", "alias": ""}}], "expand": ["skill"], "projectStatus": "ended"}}
질문: 3월부터 들어갈 수 있는 제3보험 쪽 엣지 플랫폼 엔지니어 중 노드js 되는 사람 5명
답: {{"branch": "QUERY", "intent": "available_staff", "conditions": [{{"field": "domainIds", "text": "제3보험", "alias": ""}}, {{"field": "roleIds", "text": "엣지 플랫폼 엔지니어", "alias": ""}}, {{"field": "skillIds", "text": "노드js", "alias": "Node.js"}}], "expand": [], "projectStatus": null}}
질문: 물류 정산 시스템을 처음부터 구축해 본 Go 개발자
답: {{"branch": "QUERY", "intent": "employee_search", "conditions": [{{"field": "projectIds", "text": "물류 정산 시스템을 처음부터 구축", "alias": "", "keywords": ["물류", "정산"]}}, {{"field": "skillIds", "text": "Go", "alias": "Go"}}, {{"field": "jobIds", "text": "개발자", "alias": ""}}], "expand": [], "projectStatus": null}}
질문: 라마전자 프로젝트 해 본 데이터 엔지니어들은 주로 어떤 업종 일을 했고 무슨 역할이었어?
답: {{"branch": "QUERY", "intent": "employee_search", "conditions": [{{"field": "clientIds", "text": "라마전자", "alias": ""}}, {{"field": "roleIds", "text": "데이터 엔지니어", "alias": ""}}], "expand": ["domain", "role"], "projectStatus": null}}"""
# 이어지는 질문에만 PARSE 끝에 붙인다 (첫 질문의 프롬프트·답은 그대로)
FOLLOWUP = """
이어지는 질문이다. 답에 세 칸을 더한다.
replaceFields: 이전 조건을 버리고 이번 값으로 바꾸라는 칸 목록. "기술만 Java로 바꿔서" → ["skillIds"], "류유민으로 바꿔서" → ["employeeName"].
  조건을 더하거나 좁히는 질문("그중 Python도 쓰는 사람")은 []. 새 이름이 나왔다는 것만으로 바꾸지 않는다.
  바꾸는 칸의 새 값도 conditions에 적는다. "같은 사람", "그 사람"처럼 앞 대상을 가리키는 말은 이름이 아니다 (적지 않는다).
comparisonBasis (성장 비교만): 이번 질문이 비교 기준을 정하면 보유기술은 "memberSkill", 스킬셋은 "skillset". 말하지 않으면 null.
  기술 이름 없이 "그 사람 기술로 비교"도 "memberSkill" (스킬셋으로 대신하지 않는다).
sameTarget: 이번 질문이 사람 이름 없이 앞 대화의 대상을 가리키면 true ("같은 사람", "그분", "이 사람" 등 표기와 관계없이 문맥으로).
  다른 사람 이름이 나오면 false이고, 그 이름을 conditions의 employeeName에 적는다.
형식에 더할 칸: "replaceFields": [], "comparisonBasis": null, "sameTarget": false"""
# "N명" 숫자 표현이 있는 질문에만 붙인다 (없는 질문의 프롬프트 유지). 뜻(보여 줄 인원인지)은 LLM이 정한다.
LIMIT = """
질문 속 "N명"이 결과로 보여 줄 사람 수(추천·검색 인원)이면 limit에 그 수를 적는다. 참여 인원·팀 규모 등 다른 뜻이면 null.
형식에 더할 칸: "limit": null"""
# 사번 모양(V015) 표기가 있는 질문에만 붙인다 (없는 질문의 프롬프트 유지). 사번인지 제품명인지는 LLM이 정한다.
# local: 목업 구성원 이름이 사번이라 붙임. ponytail: 실제 이름이 적재되면 삭제
EMPLOYEE_HINT = """
질문 속 "V"와 숫자로 된 표기(V015 등)가 구성원 사번이면 사람 이름처럼 employeeName에 적는다. 이때 대상 사람이 정해진 것이다 (branch는 CLARIFY_TARGET이 아님).
제품·모델 이름(V100 GPU 등)이면 사람이 아니다 (해당하는 조건 칸에 적거나 적지 않는다)."""
# 월 표현이 있는 질문에만 붙인다 (월 없는 질문의 프롬프트 유지).
TIMES = """
질문의 월 표현마다 역할을 정해 times에 적는다. text는 연도 말을 포함한 질문 속 월 표현 그대로 복사한다.
- availability: 그 달에 새 일을 맡을 수 있어야 하는 투입·가용 시점.
- period: 그 달에 수행·참여한 경력의 시기.
날짜가 지났는지가 아니라 문맥으로 판단한다. 월이 여러 개면 각각 적는다.
형식에 더할 칸: "times": [{"text": "<질문 속 월 표현 그대로>", "role": "availability" 또는 "period"}]"""
PICK = """너는 회사 인력 검색 챗봇이다. 질문 속 조건 표기마다 후보 표준 항목 중 맞는 것을 고른다. JSON 객체 하나로 답한다.
- 후보 목록에 있는 ID만 쓴다.
- 표기와 같은 것이 있으면 status "same", 그것만 (줄임말·한글/영문 표기·오타·같은 뜻의 다른 말 포함).
  여러 후보를 함께 가리키는 일반 표현이면 모두 ("금융" → 제1금융, 제2금융). 어느 것인지 정할 수 없으면 그럴듯한 것 모두.
- 같은 것은 없지만 표기가 요구하는 경험을 직접 보여 주는 후보가 있으면 status "related", 그것 모두 ("결제 시스템 설계" → 결제·정산 시스템 프로젝트들).
  이름 글자만 겹치고 그 경험과 관계없는 후보는 고르지 않는다. 애매하면 고르지 않는다.
- 둘 다 없으면 status "none", ids 빈 목록.
- 역할은 앞뒤 꾸밈말(업무 영역·단계 등)을 빼고 핵심 역할이 후보와 같으면 그 역할. 도메인·고객사는 같은 뜻의 다른 말이면 그것 (파이낸스 → 금융).
- 프로젝트는 질문 속 이름이 표준 이름보다 짧아도(연도·차수·고객사 생략, 줄임말) 같은 사업이면 그 프로젝트.
형식: {"links": [{"i": 0, "status": "same|related|none", "ids": ["..."]}]}"""

DEFAULT_LIMIT = 20
DEFAULT_ASKED_AT = "2026-11-25"    # askedAt 없이 build_query를 부를 때(평가·테스트)의 기준일. /chat은 askedAt 필수
MAX_QUESTION = 500                 # 이보다 긴 질문은 INVALID_INPUT
MIN_QUESTION = 2                   # 이보다 짧은 질문도 INVALID_INPUT (흐름도: 빈 입력·너무 짧은 입력)
MAX_CLARIFY = 2                    # 되묻기 최대 횟수, 넘으면 TOO_MANY_CLARIFY
CLARIFY = {"purpose": ("어떤 목적으로 찾으세요?",
                       [{"label": "신규 프로젝트 투입", "intent": "available_staff"},
                        {"label": "단기 지원", "intent": "short_term_support"},
                        {"label": "비슷한 경험", "intent": "similar_experience"}]),
           "target": ("어떤 사람이나 프로젝트를 말씀하시는 건가요?", []),
           "time": ("언제 투입할 사람을 찾으세요?", [])}
INTENT_LABEL = {"available_staff": "투입 가능한 사람 찾기", "short_term_support": "단기 지원 보낼 팀원 찾기",
                "project_review": "끝난 프로젝트의 기술·역할 점검", "growth_check": "성장·경력 정체 확인",
                "skill_distribution": "인력의 기술 구성 보기", "similar_experience": "비슷한 경험이 있는 사람 찾기",
                "employee_search": "조건에 맞는 사람 찾기"}
OTHER = {"label": "기타 (직접 입력)", "other": True}   # 되묻기 보기 마지막에 항상

HEADCOUNT = re.compile(r"\d+\s*명")
MONTH = re.compile(r"다음\s*달|담달|이번\s*달|(?:(?:\d{4}\s*년|내년|작년|올해)\s*(?:에\s*)?)?\d{1,2}\s*월")
PERIOD = re.compile(r"작년|올해|최근\s*\d+\s*년")
ENDED = re.compile(r"끝난|끝나|끝났|종료|마친|완료된")
# 이어지는 질문에서 목적을 바꾸는 말: LLM이 다른 목적을 골랐고 질문에 그 목적의 말이 있을 때만 바꾼다 (없으면 앞 목적)
INTENT_WORDS = {"similar_experience": r"비슷", "skill_distribution": r"분포|구성|인원\s*수|몇\s*명",
                "project_review": ENDED.pattern, "growth_check": r"평균|연차\s*대비|정체",
                "available_staff": r"투입", "short_term_support": r"단기|지원\s*보낼"}


# ---------------------------------------------------------------------------
# 기간
# ---------------------------------------------------------------------------

def _ym(y: int, m: int) -> str:
    return f"{y:04d}-{m:02d}"


def resolve_month(text: str | None, asked_at: str, past: bool = False) -> dict | None:
    """'다음 달' / '이번 달' / '2027년 5월' / '내년·올해·작년 5월' / '5월' → {from, to} (한 달). 못 풀거나 없는 달(13월)이면 None.
    past: 지난 일(수행 시기)이면 연도 없는 '5월'을 가장 최근의 5월로. 아니면(투입 시점) 다가오는 5월"""
    if not text:
        return None
    y, m = int(asked_at[:4]), int(asked_at[5:7])
    t = re.sub(r"\s|(?<=년)에", "", text)
    if "다음달" in t or "담달" in t:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return {"from": _ym(y, m), "to": _ym(y, m)}
    if "이번달" in t:
        return {"from": _ym(y, m), "to": _ym(y, m)}
    full = re.search(r"(\d{4})년(\d{1,2})월", t)
    mo = re.search(r"(\d{1,2})월", t)
    if not mo or not 1 <= int(mo[1]) <= 12:
        return None
    want = int(mo[1])
    if full:
        year = int(full[1])
    elif "작년" in t or "올해" in t or "내년" in t:
        year = y - 1 if "작년" in t else y + 1 if "내년" in t else y
    elif past:
        year = y if want <= m else y - 1
    else:
        year = y + 1 if want < m else y                        # 이미 지난 달이면 내년
    return {"from": _ym(year, want), "to": _ym(year, want)}


def resolve_period(text: str | None, asked_at: str) -> dict | None:
    """'작년' / '올해' / '2022년' / '최근 N년' → {from, to}. 못 풀면 None."""
    if not text:
        return None
    y = int(asked_at[:4])
    t = text.replace(" ", "")
    if "작년" in t:
        return {"from": f"{y - 1}-01", "to": f"{y - 1}-12"}
    if "올해" in t:
        return {"from": f"{y}-01", "to": asked_at[:7]}
    recent = re.search(r"최근(\d+)년", t)
    if recent:
        return {"from": f"{y - int(recent[1])}-{asked_at[5:7]}", "to": asked_at[:7]}
    year = re.search(r"(\d{4})년", t)
    if year:
        return {"from": f"{year[1]}-01", "to": f"{year[1]}-12"}
    return resolve_month(text, asked_at)


def time_filters(q: str, asked: str, times: list[dict]) -> dict:
    """월마다 투입·수행을 나눈다. 수행 시기는 앞서 받은 투입 시점을 지우지 않는다."""
    months = list(MONTH.finditer(q))
    out = {}
    for period in PERIOD.finditer(q):
        if not any(m.start() <= period.start() < m.end() for m in months):
            if span := resolve_period(period[0], asked):
                out["period"] = span
    for month in months:
        role = next((t["role"] for t in times if make_key(t["text"]) == make_key(month[0])), "availability")
        if span := resolve_month(month[0], asked, past=role == "period"):
            out[role] = span
    return out


# ---------------------------------------------------------------------------
# 표준 항목 연결
# ---------------------------------------------------------------------------

@functools.lru_cache(maxsize=None)
def member_skill_ids() -> dict[str, list[str]]:
    """프로젝트 기술(S…) → 같은 이름의 보유기술(MS…). 이름 끝 Framework는 떼고 비교 (Spring Framework ↔ Spring).
    같은 이름이 두 분류에 있으면(Java·Oracle 등) 대표 ID 하나: 정규화가 분류 없는 입력을 대표 ID로 저장한다
    (normalize/candidates.py MEMBER_SKILL). 둘 다 넣으면 BE 검색이 AND라 대표 ID만 가진 사람이 빠진다."""
    def key(n):
        return re.sub(r"frameworks?$", "", make_key(n))
    by_key: dict[str, list[str]] = {}
    for m in _standard()["member_skill"]:
        by_key.setdefault(key(m["name"]), []).append(m["id"])
    return {s["id"]: [min(by_key[key(s["name"])])] for s in _standard()["skill"] if key(s["name"]) in by_key}


def _affix(a: str, b: str) -> int:
    """a와 b의 앞부분이 같은 글자 수"""
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return n


def generic_ids(kind: str, text: str, question: str = "") -> list[str]:
    """일반 표현: 표기가 표준 이름 여러 개에 들어 있고, 어느 하나와 같지는 않으면 그 모두 (금융 → 제1금융·제2금융).
    질문에서 표기 앞뒤 글자가 그중 일부 이름과 더 맞으면 그것만 ("1금융권" → 제1금융, "제조 대외" → 제조 대외)."""
    if kind not in GENERIC_TYPES:
        return []
    k = make_key(text)
    items = _standard()[TYPE_SECTION[kind]]
    if not k or any(make_key(x["name"]) == k for x in items):
        return []
    hits = [x for x in items if k in make_key(x["name"])]
    if len(hits) < 2:
        return []
    qk = make_key(question)
    pos = qk.find(k)
    if pos >= 0:
        left, right = qk[:pos][::-1], qk[pos + len(k):]
        def fit(x):
            pre, _, post = make_key(x["name"]).partition(k)
            return _affix(pre[::-1], left) + _affix(post, right)
        best = max(fit(x) for x in hits)
        if best:
            hits = [x for x in hits if fit(x) == best]
    return [x["id"] for x in hits]


def _mention(i: int, field: str, text: str, question: str) -> dict:
    kind = FIELD_TYPE[field]
    return mention(kind, "q", field, i, ITEM.get(kind, base_item)(text), {"question": question})


def _base(req: dict) -> dict:
    """이어서 처리할 이전 조건: pending(되물은 뒤 답) → 마지막 assistant 턴의 query → 없음."""
    if req.get("pending"):
        p = req["pending"]
        return {"intent": p.get("intent"), "filters": p.get("filters") or {}, "target": p.get("target") or {},
                "limit": p.get("limit"), "resolved": p.get("resolved") or [], "comparisonBasis": p.get("comparisonBasis")}
    for turn in reversed(req.get("history") or []):
        if turn.get("role") == "assistant" and turn.get("query"):
            q = turn["query"]
            return {"intent": q.get("intent"), "filters": q.get("filters") or {}, "target": q.get("target") or {},
                    "limit": q.get("limit"), "resolved": q.get("resolved") or [], "comparisonBasis": q.get("comparisonBasis")}
    return {"intent": None, "filters": {}, "target": {}}


def _user_message(req: dict, base: dict) -> str:
    lines = [f"질문 시각: {req.get('askedAt')}"] + ([f"질문한 사람: {req['role']}"] if req.get("role") else [])
    turns = [f"- {t['role']}: {t['text']}" for t in (req.get("history") or [])][-6:]
    if turns:
        lines += ["이전 대화:"] + turns
    if req.get("pending"):
        lines.append(f"직전에 되물은 것: {req['pending'].get('clarify')} (이번 질문은 그 답)")
    if base["intent"] or base["filters"] or base["target"]:
        lines.append(f"이전 intent: {base['intent']}, 이전 조건 칸: {sorted(base['filters']) + sorted(base['target'])}")
    lines.append(f"질문: {req['question']}")
    return "\n".join(lines)


def _in_project(q: str, client: str, project: str) -> bool:
    """고객사 표기가 프로젝트 이름의 일부인지: 이름 안, 바로 앞("[가나] 물류 구축", "가나 물류 구축"), 뒤 괄호("물류 구축(가나)")."""
    c, p = re.escape(client), re.escape(project)
    return (make_key(client) in make_key(project) or bool(re.search(c + r"[\]\)\s]*" + p, q))
            or bool(re.search(p + r"\s*[\(\[]\s*" + c, q)))


# ---------------------------------------------------------------------------
# 질문 해석 (LLM 1) + 조건 연결 (규칙 → LLM 2)
# ---------------------------------------------------------------------------

def parse(req: dict, base: dict) -> dict:
    """질문 → {branch, intent, conditions: [{field, text, alias, marked}]}. 질문에 없는 표기·일반어는 버린다. LLMError는 호출하는 쪽이."""
    q = req["question"]
    system = PARSE + FOLLOWUP if base["intent"] or base["filters"] or base["target"] else PARSE
    if MONTH.search(q):
        system += TIMES
    if HEADCOUNT.search(q):
        system += LIMIT
    if EMPLOYEE_ID.search(q):
        system += EMPLOYEE_HINT
    a = llm_json(system, _user_message(req, base), model=PARSE_MODEL, timeout=PARSE_TIMEOUT, retries=PARSE_RETRIES)
    conds = []
    for c in a.get("conditions") or []:
        if not (isinstance(c, dict) and isinstance(c.get("text"), str) and c.get("field") in (*LINK_FIELDS, "employeeName")):
            continue
        t, field, marked = c["text"].strip(), c["field"], False
        for w, f in MARKERS.items():
            if t and re.search(re.escape(t) + r"\s*(도메인\s*)?" + w, q):
                field, marked = f, True
        if t and make_key(t) in make_key(q) and t not in STOP:
            kws = [k.strip() for k in c.get("keywords") or [] if isinstance(k, str) and k.strip() and make_key(k) in make_key(q)]   # 질문에 있는 낱말만
            conds.append({"field": field, "text": t, "alias": str(c.get("alias") or "").strip(), "marked": marked, "keywords": kws,
                          **({"preferred": True} if c.get("preferred") is True else {})})
    for c in conds:                                            # 핵심 낱말에서 다른 조건 이름은 뺌 ("Java기반 결제…" → Java 는 기술 조건)
        others = {make_key(o["text"]) for o in conds if o is not c}
        c["keywords"] = [k for k in c.get("keywords", []) if make_key(k) not in others]
    branch = a.get("branch") if a.get("branch") in BRANCH else "QUERY"
    intent = a.get("intent") if a.get("intent") in INTENTS else "employee_search"
    expand = [e for e in dict.fromkeys(a.get("expand") or []) if e in EXPAND]   # 펼칠 정보 (LLM). 모르는 값은 버림
    status = a.get("projectStatus") if a.get("projectStatus") in ("ended", "ongoing") else None
    def num(v):
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0 else None   # 서버 칸이 정수
    car = a.get("career") if isinstance(a.get("career"), dict) else {}
    career = {"min": num(car.get("min")), "max": num(car.get("max"))}
    raw_times = a.get("times") if isinstance(a.get("times"), list) else []
    times = []
    for month in MONTH.finditer(q):
        if not resolve_month(month[0], req["askedAt"]):
            continue
        role = next((t.get("role") for t in raw_times if isinstance(t, dict) and isinstance(t.get("text"), str)
                     and make_key(t["text"]) == make_key(month[0])), None)
        times.append({"text": month[0], "role": role if role in ("availability", "period") else "availability"})
    if a.get("sameTarget") is True:
        conds = [c for c in conds if c["field"] != "employeeName"]
    return {"branch": branch, "intent": intent, "conditions": conds, "times": times, "sameTarget": a.get("sameTarget") is True,
            "expand": expand, "projectStatus": status,
            "career": career if career["min"] is not None or career["max"] is not None else None,
            "sameProject": a.get("sameProject") if isinstance(a.get("sameProject"), bool) else None,
            "comparisonBasis": a.get("comparisonBasis") if a.get("comparisonBasis") in ("memberSkill", "skillset") else None,
            "limit": num(a.get("limit")) or None,
            "replaceFields": [f for f in a.get("replaceFields") or [] if isinstance(f, str) and f in (*LINK_FIELDS, "employeeName")]}


EXPAND = ("skill", "role", "domain", "client", "project")


EMPLOYEE_ID = re.compile(r"\bV\d{3,}\b")


def own_ids(text: str) -> tuple[str | None, list[str]]:
    """자격증·팀: 다른 표에서 못 찾은 표기가 그 표의 이름과 정확히 같으면 확정 ("정보처리기사 자격증" → CE021, "AI Lab1팀" → T086)"""
    name = re.sub(r"\s*(자격증|자격)$", "", text) or text
    for f in OWN_FIELDS:
        if ids := index(FIELD_TYPE[f]).exact.get(key_of(FIELD_TYPE[f], name)):
            return f, sorted(ids)
    return None, []


def rule_ids(field: str, text: str, question: str, only: bool = False) -> tuple[str | None, list[str]]:
    """규칙 확정 → (칸, ID들). LLM이 고른 종류 → 헷갈리기 쉬운 종류 → 프로젝트를 뺀 나머지 표 순 (only: 그 표만)."""
    # 보유기술의 정확한 이름은 다른 기술·스킬셋의 뜻 후보보다 먼저 확정한다.
    if field == "skillIds" and not index("SKILL").exact.get(key_of("SKILL", text)):
        if ids := index("MEMBER_SKILL").exact.get(key_of("MEMBER_SKILL", text)):
            return "memberSkillIds", [min(ids)]
    for f in [field] if only else dict.fromkeys(NEAR[field] + list(CROSS_FIELDS[:-1])):
        ids = generic_ids(FIELD_TYPE[f], text, question)
        if not ids and f == "jobIds" and text in BARE_JOB:
            ids = [j["id"] for j in _standard().get("job") or [] if j.get("name") == BARE_JOB[text]][:1]
        if not ids:
            d = resolve(_mention(0, f, text, question))["decision"]
            ids = [d] if d and d != "EXCLUDED" else []
        if ids:
            return f, ids
    return None, []


def _row(text: str, field: str, ids: list[str], status: str, suggestions: list[tuple[str, str]] = ()) -> dict:
    """suggestions: [(표준 ID, 칸)] 못 정한 조건의 후보 (칸이 조건과 다를 수 있음)"""
    return {"text": text, "field": field, "standardIds": list(ids) if status == "linked" else [], "status": status,
            "confidence": 1.0 if status == "linked" else None,
            "suggestions": [{"standardId": i, "field": f, "name": record(FIELD_TYPE[f], i)["name"], "probability": None}
                            for i, f in suggestions],
            "hrReason": None}


def pick_ids(question: str, todo: list[tuple[dict, dict]]) -> dict:
    """규칙으로 못 끝낸 표기들 → LLM이 후보 중 고름 {번호: {status, ids}}. todo: [(조건, {후보 ID: 칸})]"""
    lines = [f"질문: {question}"]
    for i, (c, cands) in enumerate(todo):
        lines.append(f"\n[{i}] 표기 「{c['text']}」 (종류 추정 {c['field']})")
        lines += [f"  {cid} ({f}) {record(FIELD_TYPE[f], cid)['name']}" for cid, f in cands.items()]
    a = llm_json(PICK, "\n".join(lines), model=PICK_MODEL, timeout=PARSE_TIMEOUT, retries=PARSE_RETRIES)
    return {x.get("i"): x for x in a.get("links") or [] if isinstance(x, dict)}


def link_conditions(question: str, conds: list[dict]) -> tuple[list[dict], str | None]:
    """조건 표기 → (resolved, 사람 이름). status: linked(확정) / unresolved(못 찾음·애매함, 후보가 있으면 되묻기)."""
    q, out, todo, person = question, [], [], None
    for c in conds:
        if c["field"] == "employeeName":
            person = person or (c["text"] if EMPLOYEE_ID.fullmatch(c["text"]) else person_name(c["text"], q))   # local: 사번
            continue
        text = re.sub(r"\s*프로젝트$", "", c["text"]) or c["text"]
        if c["field"] == "projectIds" and text != c["text"]:          # "고객사 도메인 프로젝트" → 모든 낱말이 고객사·도메인이면 나눔
            split = [next(((f, ids, w) for f in ("clientIds", "domainIds") if (ids := rule_ids(f, w, q, only=True)[1])), None)
                     for w in text.split()]
            if all(split):
                out += [_row(w, f, ids, "linked") for f, ids, w in split]
                continue
        if c["field"] != "projectIds":
            text = c["text"]
        own = c["marked"] or c["field"] in OWN_FIELDS                 # 자격증·팀은 그 표에서만
        f, ids = rule_ids(c["field"], text, q, only=own)
        if not ids and not c["marked"]:
            f, ids = own_ids(text)                                     # 못 찾은 표기 → 자격증·팀 이름과 정확히 같은지
        if ids:
            out.append(_row(c["text"], f, ids, "linked"))
            continue
        cands, sim = {}, {}                                            # 후보 ID → 칸 (종류를 잘못 골라도 찾게 모든 표에서), 글자 점수
        for f in [c["field"]] if own else CROSS_FIELDS:
            # 핵심 낱말(LLM①)로 먼저, 그다음 문구·영문 표기·띄어쓴 낱말 ("결제시스템" → keywords 결제)
            for t in dict.fromkeys(filter(None, (*c.get("keywords", []), text, c["alias"], *text.split()))):
                found = index(FIELD_TYPE[f]).search(_mention(0, f, t, q)["key"])
                full = f == c["field"] and len(index(FIELD_TYPE[f]).keys) <= FULL_LIST_MAX and not any(sim for _, sim in found)
                for cid, score in found if full else found[:PICK_TOP]:
                    cands.setdefault(cid, f)
                    sim[cid] = max(sim.get(cid, 0), score)
        c = {**c, "jev": {}, "sim": sim}
        if len(index(FIELD_TYPE[c["field"]]).keys) > FULL_LIST_MAX:   # 표가 커서 다 못 주면 Jev 가 뜻으로 찾은 후보도 ("고객센터 챗봇" → 고객 상담 AI)
            c["jev"] = jev_candidates(FIELD_TYPE[c["field"]], text)
            for cid in c["jev"]:
                cands.setdefault(cid, c["field"])
        todo.append((c, cands))
    if todo:
        try:
            links = pick_ids(q, todo)
        except LLMError:
            links = {}                                                 # 고르기 실패 → 못 찾음 (되묻기)
        for i, (c, cands) in enumerate(todo):
            x = links.get(i) or {}
            ids = [j for j in x.get("ids") or [] if j in cands]
            if (not ids or x.get("status") not in ("same", "related")) and (jev := [j for j, p in c["jev"].items() if p >= JEV_RELATED]):
                ids, x = jev, {"status": "related"}                    # LLM②가 못 골라도 Jev 가 확신하면 관련 ("택배 배송 추적" → 물류 시스템)
            if not ids or x.get("status") not in ("same", "related"):
                sugg = [] if x.get("status") == "none" else suggest(c, cands)   # LLM②가 "없음"이면 후보조차 없음
                out.append(_row(c["text"], c["field"], [], "unresolved", sugg))
                continue
            for f in dict.fromkeys(cands[j] for j in ids):             # 여러 표에 걸치면 표마다 한 줄 (같은 text)
                out.append({**_row(c["text"], f, [j for j in ids if cands[j] == f], "linked"), "vague": x["status"] == "related" or len(ids) > 1,
                            "related": x["status"] == "related"})   # related = 뜻만 비슷 (같은 것 여러 개와 구분)   # 여러 ID = 한 묶음 요구 (이름은 표기 그대로)
    return out, person


def suggest(c: dict, cands: dict) -> list[tuple[str, str]]:
    """못 정한 조건의 후보 보기 CANDIDATE_TOP개: Jev 뜻 확률 높은 순 → 글자 점수 높은 순. 점수 0(글자 안 겹침)은 뺀다"""
    jev = sorted((j for j, p in c["jev"].items() if j in cands), key=lambda j: -c["jev"][j])
    chars = sorted((j for j in cands if c["sim"].get(j, 0) > 0), key=lambda j: -c["sim"][j])
    return [(j, cands[j]) for j in list(dict.fromkeys(jev + chars))[:CANDIDATE_TOP]]


JEV_CHUNK = 250        # Jev 질문 하나의 보기 수 (Jev 상한 255 - 없음 보기). 요청 크기 한도 때문에 질문 하나 = 요청 하나, 동시에 보냄
JEV_MIN, JEV_TOP = 0.15, 10   # 뜻 후보: 확률 0.15 이상 중 상위 10개 이름 → LLM② 후보에 더함
JEV_RELATED = 0.5             # LLM②가 못 골라도 Jev 2단계 관련 확률이 이 이상이면 관련으로 연결. ponytail: 6개 예문으로 정한 값, 정답셋 생기면 다시 잼


def jev_candidates(kind: str, text: str) -> dict[str, float]:
    """관련 표준을 250개씩 동시에 묻는다. 대체 모델도 호출에 실패하면 빈 후보를 쓴다. 코드 오류는 전파한다."""
    from concurrent.futures import ThreadPoolExecutor
    by_name: dict[str, list[str]] = {}
    for r in _standard()[TYPE_SECTION[kind]]:
        if "id" in r and isinstance(n := r.get("name"), str) and n:
            by_name.setdefault(n, []).append(r["id"])
    names = list(by_name)

    def ask(k: int) -> list[tuple[float, str]]:
        opts = {f"o{i}": n for i, n in enumerate(names[k:k + JEV_CHUNK])}
        q = {"q": {"type": "choice", "criteria": {**opts, "NONE": "이 목록에는 관련 항목 없음"},
                   "instructions": f"「{text}」(으)로 볼 수 있는 항목을 고른다. 이름에 같은 낱말이 없어도 뜻·하는 일이 같으면 관련 있다. 없으면 NONE."}}
        try:
            a = judge.call(f"찾는 것: {text}", q, retries=0)["answers"]["q"]
        except judge.JevError:
            return []
        return [(p, opts[o]) for o, p in (a.get("probabilities") or {}).items() if o in opts and p >= JEV_MIN]

    with ThreadPoolExecutor(12) as ex:
        hits = sorted((h for part in ex.map(ask, range(0, len(names), JEV_CHUNK)) for h in part), reverse=True)[:JEV_TOP]
    # 2단계: 추린 후보마다 따로 예/아니오 (1단계는 보기 하나를 고르는 거라 관련 항목이 여럿이면 확률이 나뉨)
    top = [n for _, n in hits]
    qs = {f"q{i}": {"type": "choice", "criteria": {"관련": f"「{text}」(으)로 볼 수 있다", "무관": f"「{text}」(으)로 볼 수 없다"},
                    "instructions": f"항목 「{n}」은 「{text}」(으)로 볼 수 있는가? 이름 낱말이 달라도 뜻·하는 일이 같으면 관련."} for i, n in enumerate(top)}
    try:
        ans = judge.call(f"찾는 것: {text}", qs, retries=0)["answers"] if qs else {}
    except judge.JevError:
        ans = {}
    p_rel = {n: _relevance(p, ans.get(f"q{i}")) for i, (p, n) in enumerate(hits)}
    return {i: round(p_rel[n], 3) for n in top for i in by_name[n]}   # 표준 ID → Jev 관련 확률


def _relevance(first: float, answer: dict | None) -> float:
    """Jev 2단계 답 → 관련 확률. 답이 없으면(호출 실패) 1단계 점수, 있으면 '관련' 확률 (없으면 1 - '무관', 둘 다 없으면 0)"""
    if not answer:
        return first
    probs = answer.get("probabilities") or {}
    return probs.get("관련", 1.0 - probs["무관"] if "무관" in probs else 0.0)


def words(q: str) -> list[tuple[str, int, int]]:
    """낱말과 질문 속 위치 [(낱말, 시작, 끝)]. 앞뒤 쉼표·마침표는 뗀다 (이름 속 쉼표·마침표는 묶을 때 질문에서 그대로 가져온다)."""
    out = []
    for m in re.finditer(r"[^\s?!]+", q):
        s, e = m.start(), m.end()
        while s < e and q[s] in ",.":
            s += 1
        while e > s and q[e - 1] in ",":
            e -= 1
        if s < e:
            out.append((q[s:e], s, e))
    return out


NAME_JOSA = ("에게", "한테", "께서", "이랑", "이나")
NAME_JOSA1 = "이가의은는도을를와과랑만"


def person_name(span: str, question: str) -> str | None:
    """사람 이름 조각 → 이름. 조각의 첫 낱말(지시어 그·이·저 제외)을 질문 속 원래 낱말로 되살리고 조사를 한 번만 뗀다
    ("박우도의" → 박우도, 조사를 두 번 떼면 끝 글자 '도'까지 잘림). 한글 2~4자가 아니면 이름이 아니다 (AA로, Kartae).
    ponytail: 3글자 낱말은 조사를 떼지 않는다 (한국 이름 대부분이 3글자). 2글자 이름 + 조사 한 글자("유경은")는 3글자로 본다"""
    first = next((t for t in span.split() if t not in ("그", "이", "저")), "")
    word = next((w for w, _, _ in words(question) if first and w.startswith(first)), first)
    j = next((j for j in NAME_JOSA if word.endswith(j) and len(word) - len(j) >= 2), None)
    if j:
        word = word[:-len(j)]
    elif len(word) >= 4 and word[-1] in NAME_JOSA1:
        word = word[:-1]
    return word if re.fullmatch(r"[가-힣]{2,4}", word) else None


TECH_FIELDS = {"skillIds", "memberSkillIds", "personSkills"}
COMPARE_FIELDS = TECH_FIELDS | {"skillsetIds"}


def clear_filters(filters: dict, fields) -> set[str]:
    """교체할 조건과 그 조건에서 파생된 OR·보유기술 조건을 함께 지운다."""
    removed = set(fields)
    if removed & TECH_FIELDS:
        removed |= TECH_FIELDS
    for key in removed:
        filters.pop(key, None)
    if "anyOf" in filters:
        groups = [g for g in filters["anyOf"] if not set(g) & removed]
        if groups:
            filters["anyOf"] = groups
        else:
            filters.pop("anyOf")
    return removed


def build_query(req: dict, parsed: dict | None = None) -> dict:
    """요청 {question, askedAt, history, pending} → query {type, intent, filters, target, resolved, limit}.
    parsed: 이미 받은 질문 해석 (respond가 분기와 함께 받음). 없으면 여기서 묻는다."""
    q, asked = req["question"], req.get("askedAt") or DEFAULT_ASKED_AT
    base = _base(req)
    parsed = parsed or parse(req, base)
    conds = [c for c in parsed["conditions"] if not (parsed.get("sameTarget") is True and c["field"] == "employeeName")]
    resolved, name = link_conditions(q, conds)
    if parsed.get("sameTarget") is True:
        name = None
    preferred = {c["text"] for c in parsed["conditions"] if c.get("preferred")}
    for r in resolved:
        if r["text"] in preferred:
            r["preferred"] = True

    projects = [r["text"] for r in resolved if r["field"] == "projectIds" and r["status"] == "linked"]
    filters = json.loads(json.dumps(base["filters"]))
    target = dict(base["target"])
    replacing = set(parsed.get("replaceFields") or [])
    # 비교에서 새 기준을 지정하면 이전 기술·스킬셋 중 먼저 잡힌 것으로 돌아가지 않는다.
    if base["intent"] and parsed["intent"] == "growth_check" and (parsed.get("comparisonBasis") or any(r["field"] in COMPARE_FIELDS for r in resolved)):
        replacing |= COMPARE_FIELDS
    removed = clear_filters(filters, replacing)
    if "employeeName" in removed and parsed.get("sameTarget") is not True:
        target.pop("employeeName", None)
    for r in resolved:
        if r["status"] != "linked" or r.get("preferred"):
            continue
        if r["field"] == "clientIds" and any(_in_project(q, r["text"], p) for p in projects):
            r.update(status="excluded", standardIds=[], hrReason="IN_PROJECT_NAME")   # 프로젝트 이름 속 고객사는 조건 아님
            continue
        if r["field"] == "skillIds" and len(r["standardIds"]) > 1:   # 기술 여러 개 = 그중 하나 (로컬 서버 personSkills)
            filters.setdefault("personSkills", []).append(r["standardIds"])
            continue
        if r["field"] == "projectIds" and parsed["intent"] == "similar_experience" and not r.get("related"):   # 같은 것이면 여러 개(차수 등)여도 첫 번째가 기준
            target["similarToProjectId"] = r["standardIds"][0]                        # 비슷한 경험의 기준 프로젝트
            continue
        bucket = filters.setdefault(r["field"], [])
        bucket += [i for i in r["standardIds"] if i not in bucket]
    if filters.get("skillIds"):
        ms = [m for s in filters["skillIds"] for m in member_skill_ids().get(s, [])]
        if ms:
            filters["memberSkillIds"] = list(dict.fromkeys([*filters.get("memberSkillIds", []), *ms]))

    if parsed.get("sameProject") is True:
        filters["sameProject"] = True
    elif parsed.get("sameProject") is False:
        filters.pop("sameProject", None)                       # 같은 프로젝트 조건 해제

    filters.update(time_filters(q, asked, parsed.get("times") or []))
    if parsed.get("projectStatus"):                           # 프로젝트 상태: 질문 해석(LLM). 이어지는 질문은 앞 조건을 그대로 둠
        filters["projectStatus"] = parsed["projectStatus"]
    if c := parsed.get("career"):                              # 경력 (LLM①: 숫자·수준 → 년 범위). 이어지는 질문은 앞 조건을 그대로 둠
        filters.pop("minCareerYears", None); filters.pop("maxCareerYears", None)
        if c.get("min") is not None:
            filters["minCareerYears"] = c["min"]
        if c.get("max") is not None:
            filters["maxCareerYears"] = c["max"]
        filters["careerScope"] = "total"
    if name:
        target["employeeName"] = name
        resolved.append({"text": name, "field": "employeeName", "standardIds": [], "status": "name"})


    if base["intent"]:                                         # 이어지는 질문은 앞 목적, 목적을 바꾸는 말이 있으면 바꿈
        # ponytail: LLM 칸(intentChanged)이나 LLM 목적 그대로로 바꿔 보면 val이 한 문항 떨어진다 (#213, 2026-12-11). 그때까지 낱말 확인 유지
        p = parsed["intent"]
        intent = p if p != base["intent"] and re.search(INTENT_WORDS.get(p, r"$^"), q) else base["intent"]
    else:
        intent = parsed["intent"]                              # 목적은 질문 해석(LLM) 그대로
    current = {(r["field"], r["text"]) for r in resolved}       # 이전 턴의 연결 조건은 이어받고, 지운 칸·이번에 다시 나온 것은 뺀다
    kept = [r for r in base.get("resolved") or [] if r.get("status") == "linked" and r.get("field") not in removed
            and (r["field"], r["text"]) not in current]
    resolved = [{**r, "carried": True} for r in json.loads(json.dumps(kept))] + resolved   # carried: 이전 턴에서 이어받음
    basis = parsed.get("comparisonBasis")                      # 비교 기준: 말한 것 → 이번 조건의 종류 → 이전 기준
    if not basis:
        current_fields = {field for field, _ in current}
        if current_fields & TECH_FIELDS:
            basis = "memberSkill"
        elif "skillsetIds" in current_fields:
            basis = "skillset"
        else:
            basis = base.get("comparisonBasis")
    return {"type": "query", "intent": intent, "filters": filters, "target": target, "resolved": resolved,
            "limit": parsed.get("limit") or base.get("limit") or DEFAULT_LIMIT, "expand": parsed.get("expand", []),
            **({"comparisonBasis": basis} if intent == "growth_check" and basis else {})}


def respond(req: dict) -> dict:
    """요청 {question, askedAt, history, pending, option} → query / clarify / notice.
    option: 직전 되묻기에서 사용자가 고른 보기 (그대로). 기타가 아니면 다시 해석하지 않고 바로 반영한다."""
    if req.get("pending") and isinstance(req.get("option"), dict) and not req["option"].get("other"):
        return choose(req)
    q = (req.get("question") or "").strip()
    if len(q) < MIN_QUESTION or len(q) > MAX_QUESTION:
        return {"type": "notice", "reason": "INVALID_INPUT"}
    req = {**req, "question": q}
    try:
        parsed = parse(req, _base(req))
    except LLMError:
        return {"type": "notice", "reason": "TEMPORARY_ERROR"}
    b = parsed["branch"]
    if b == "OUT_OF_SCOPE":
        return {"type": "notice", "reason": "OUT_OF_SCOPE"}
    query = build_query(req, parsed)
    named = any(query["filters"].get(k) for k in ("clientIds", "projectIds")) or query["target"]
    if b == "QUERY" or (b == "CLARIFY_TARGET" and named):
        out = linked_or_ask(req, query)    # 고객사·프로젝트·사람을 확정했으면 대상을 아는 것 (BRANCH 정의)
        if out is query and (about := missing(query)):
            return clarify(req, query, about, keep_intent=True)
        return out
    return clarify(req, query, "purpose" if b == "CLARIFY_PURPOSE" else "target")


def choose(req: dict) -> dict:
    """고른 보기를 pending에 더해 바로 검색 조건으로 (Jev·LLM 호출 없음). 필수 칸이 아직 비었으면 다시 되묻는다."""
    p, o = req["pending"], req["option"]
    if set(o) <= {"label"} and not any(not r.get("carried") for r in p.get("resolved") or []):          # "빼고 찾기"를 골랐는데 연결된 조건이 하나도 없음 → 전원 검색 대신
        return {"type": "notice", "reason": "NOT_FOUND"}
    query = {"type": "query", "intent": o.get("intent") or p.get("intent") or "employee_search",
             "filters": json.loads(json.dumps(p.get("filters") or {})), "target": dict(p.get("target") or {}),
             "resolved": list(p.get("resolved") or []), "limit": p.get("limit") or DEFAULT_LIMIT,
             **({"comparisonBasis": p["comparisonBasis"]} if p.get("comparisonBasis") else {})}
    f, sid = o.get("field"), o.get("standardId")
    if f in FIELD_TYPE and sid:
        preferred = any(r.get("preferred") and any(x.get("standardId") == sid for x in r.get("suggestions") or [])
                        for r in query["resolved"])
        if not preferred:
            bucket = query["filters"].setdefault(f, [])
            bucket += [sid] if sid not in bucket else []
            if f == "skillIds" and (ms := member_skill_ids().get(sid)):
                query["filters"]["memberSkillIds"] = list(dict.fromkeys(query["filters"].get("memberSkillIds", []) + ms))
        query["resolved"].append({"text": o.get("label"), "field": f, "standardIds": [sid], "status": "linked",
                                  "confidence": None, "suggestions": [], "hrReason": None,
                                  **({"preferred": True} if preferred else {})})
    if o.get("availability"):
        query["filters"]["availability"] = o["availability"]
    if o.get("employeeName"):
        query["target"]["employeeName"] = o["employeeName"]
    if about := missing(query):
        return clarify(req, query, about, keep_intent=True)
    return query


def options_for(req: dict, query: dict, about: str) -> list[dict]:
    """되묻기 보기 (기타 제외). 목적: 정해 둔 목적 + 질문 조건 이름 / 시점: 이번 달부터 3개월 / 대상: 이전 대화의 사람·프로젝트."""
    if about == "purpose":
        top = [o["intent"] for o in CLARIFY["purpose"][1]]
        cond = ", ".join(dict.fromkeys(r["text"] for r in query["resolved"] if r["status"] in ("linked", "name")))
        return [{"label": f"{cond}: {INTENT_LABEL[i]}" if cond else INTENT_LABEL[i], "intent": i} for i in top]
    if about == "time":
        y, m = int(req["askedAt"][:4]), int(req["askedAt"][5:7])
        out = []
        for k, name in enumerate(("이번 달", "다음 달", "다다음 달")):
            yy, mm = y + (m - 1 + k) // 12, (m - 1 + k) % 12 + 1
            out.append({"label": f"{yy}년 {mm}월 ({name})", "availability": {"from": _ym(yy, mm), "to": _ym(yy, mm)}})
        return out
    if about == "target":
        names = {x["id"]: x["name"] for x in _standard()["project"]}
        out = []
        for turn in reversed(req.get("history") or []):          # 최근 대화부터
            t, f = (turn.get("query") or {}).get("target") or {}, (turn.get("query") or {}).get("filters") or {}
            if t.get("employeeName"):
                out.append({"label": t["employeeName"], "employeeName": t["employeeName"]})
            if query["intent"] != "growth_check":                  # 성장 점검은 사람만
                out += [{"label": names[p], "field": "projectIds", "standardId": p} for p in f.get("projectIds", []) if p in names]
        return list({o["label"]: o for o in out}.values())[:CANDIDATE_TOP]
    return []


def missing(query: dict) -> str | None:
    """목적별 필수 칸이 비었으면 되물을 것 (target / time). 해석이 틀려 빈 칸으로 검색하는 대신 되묻는다."""
    f, t, intent = query["filters"], query["target"], query["intent"]
    if intent == "growth_check" and not t.get("employeeName"):
        return "target"
    if intent == "available_staff" and not f.get("availability"):
        return "time"
    return None   # 비슷한 경험(기준 없음)은 넣지 않음: dev·dev2에서 0건, val에서는 정답이 검색인 질문을 되물음


def linked_or_ask(req: dict, query: dict) -> dict:
    """⑤-5 연결 확인 (플로우차트 v7). 못 찾은 조건(unresolved)마다:
        후보가 있는데 하나로 못 정함 → 후보 보기 되묻기 (후보 3개 + 빼고 찾기 + 기타=직접 입력). 고르면 choose 가 반영
        후보조차 없음 → 그 조건만 빼고 계속 (resolved 에 unresolved 로 남아 화면에 '확인하지 못한 조건')
    이번 질문 조건이 하나도 연결 안 되고 못 찾은 것만 있음 → NOT_FOUND"""
    rs = [r for r in query["resolved"] if not r.get("carried")]          # 이번 질문 조건만 (이어받은 조건으로 NOT_FOUND를 끄지 않음)
    linked = {r["text"] for r in rs if r["status"] in ("linked", "name")}
    missed = [r for r in rs if r["status"] == "unresolved" and r["text"] not in linked]
    have = {i for v in query["filters"].values() if isinstance(v, list) for i in v if isinstance(i, str)}
    for r in missed:
        new = [x for x in r["suggestions"] if x["standardId"] not in have]      # 이미 조건에 있는 후보는 묻지 않음
        if new:
            opts = [{"label": x["name"], "field": x.get("field", r["field"]), "standardId": x["standardId"]} for x in new]
            return clarify(req, query, "candidate", f"「{r['text']}」{josa(r['text'])} 어떤 것을 말씀하시는 건가요?",
                           opts + [{"label": f"「{r['text']}」 빼고 찾기"}], keep_intent=True)
    if missed and not linked:
        return {"type": "notice", "reason": "NOT_FOUND"}
    return query


def clarify(req: dict, query: dict, about: str, question: str | None = None, options: list | None = None,
            keep_intent: bool = False) -> dict:
    """되묻기 (최대 MAX_CLARIFY번). 지금까지 알아낸 조건은 pending에 담아 BE가 다음 요청에 그대로 실어 보낸다.
    후보 선택(candidate)은 목적을 이미 알아서 intent를 남긴다. 보기 = 최대 3개 + 기타.
    BE는 고른 보기 객체를 다음 요청의 option으로 그대로 보낸다 (기타면 사용자가 쓴 문장을 question으로)."""
    count = ((req.get("pending") or {}).get("clarifyCount") or 0) + 1
    if count > MAX_CLARIFY:
        return {"type": "notice", "reason": "TOO_MANY_CLARIFY"}
    opts = options_for(req, query, about) if options is None else options
    return {"type": "clarify", "about": about, "question": question or clarify_question(req, about),
            "options": opts + [OTHER], "resolved": query["resolved"],
            "pending": {"intent": query["intent"] if keep_intent or about == "candidate" else None, "filters": query["filters"],
                        "target": query["target"], "limit": query.get("limit"), "clarify": about, "clarifyCount": count,
                        **({"comparisonBasis": query["comparisonBasis"]} if query.get("comparisonBasis") else {}),
                        "resolved": [r for r in query["resolved"] if r["status"] == "linked"]}}


CLARIFY_ASK = {"purpose": "무엇을 하려고 찾는지 (신규 프로젝트 투입, 단기 지원, 비슷한 경험 등)",
               "target": "어떤 사람이나 프로젝트를 가리키는지",
               "time": "언제(몇 월) 투입할 사람을 찾는지"}


def clarify_question(req: dict, about: str) -> str:
    """흐름도 '추가 질문: LLM이 쓴 질문'. 실패하거나 답이 이상하면 정해 둔 문구 (되묻기는 호출 실패로 끝내지 않는다)."""
    system = ("너는 회사 인력·프로젝트 검색 챗봇이다. 사용자 질문만으로는 " + CLARIFY_ASK[about] + " 알 수 없어 되묻는다. "
              "존댓말 한 문장으로 짧게 묻는다. 질문에 없는 사람·회사·조건을 지어내지 않고, 보기를 나열하지 않는다. "
              '답은 JSON 객체 하나: {"question": "되물을 문장"}')
    try:
        q = llm_json(system, _user_message(req, _base(req)), retries=0, timeout=5).get("question")
    except LLMError:
        q = None
    return q.strip() if isinstance(q, str) and 0 < len(q.strip()) <= 100 else CLARIFY[about][0]


def josa(word: str) -> str:
    """은/는: 마지막 글자 받침 (한글 아니면 '은(는)')"""
    c = word[-1:]
    return ("은" if (ord(c) - 0xAC00) % 28 else "는") if "가" <= c <= "힣" else "은(는)"
