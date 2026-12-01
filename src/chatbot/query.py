"""챗봇 질문 → 응답 (query / clarify / notice). 판단(분기·목적·표준 ID 연결)은 Jev와 규칙, 글 다루기(조건 표기 추출·되묻는 문장)는 LLM

    입력 검사         빈 입력·2자 미만·500자 초과 → INVALID_INPUT
    첫 Jev 요청       분기(검색 / 목적 되묻기 / 대상 되묻기 / 범위 밖)·intent·낱말 라벨을 한 번에. 범위 밖이면 notice
    조건 표기(LLM)    질문 속 조건 이름을 글자 그대로 뽑는다 (llm_parse, CHATBOT_PARSE_MODEL 기본 gpt-4o). 표준 ID는 만들지 않음
                     못 뽑았거나 연결에 실패한 표기가 있으면 그 질문만 아래 Jev 낱말 라벨로 다시
    낱말 라벨(Jev)    낱말마다 "어느 종류(기술·고객사·도메인·일·사람 이름) 이름의 첫 낱말 / 이어지는 낱말 / 해당 없음".
                     이어지는 같은 종류 낱말을 묶어 조각으로 (경계는 Jev가 정함, 같은 종류가 여럿이어도 한 번에)
    조각 정리(규칙)   조사·일반어 떼기, 역할·직무·스킬셋은 표시 단어로, 표준 역할 이름 사전, "○○ 스킬셋·직무" 앞 구간
    프로젝트(Jev)     글자가 비슷한 표준 프로젝트 상위 3개를 보기로 "질문이 가리키는 프로젝트는?"
    표준 항목 연결    표기 → 표준 ID. 정규화와 같은 규칙·후보 검색·Jev 판정 (src/normalize). 실패하면 헷갈리기 쉬운 종류로 다시
                     도메인처럼 여러 표준 이름에 걸치는 일반 표현은 모두로 푼다 ("금융" → 제1금융·제2금융)
                     기술은 같은 이름의 보유기술 ID(MS…)도 채운다
    연결 확인         후보가 있는데 확정 못 함 → 후보 중 선택 되묻기 / 하나도 연결 안 됨 → NOT_FOUND
    규칙              기간("다음 달", "5월"은 askedAt 기준), 끝난 프로젝트, N년 차 이상, N명
    되묻기            분기가 목적·대상 모호면 LLM이 되물을 문장을 씀 (실패하면 정해 둔 문구). 보기는 정해 둔 것
    이어지는 질문      history의 마지막 assistant query, 또는 pending 조건에 새 조건을 더한다
    사람              이름(employeeName)만 넘긴다. 이름 → 구성원 ID와 권한은 BE

요청·응답 형식: docs/chatbot_query.md
"""
from __future__ import annotations

import collections
import functools
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "preprocess"), os.path.join(HERE, "..", "normalize")]
import decide  # noqa: E402
from candidates import index, resolve  # noqa: E402
from judge import JevError, judge_row  # noqa: E402
from judge import call as jev_call  # noqa: E402
from llm import LLMError, llm_json  # noqa: E402
import llm_parse  # noqa: E402
from preprocess import _mention as mention, _standard, base_item, make_key, preprocess_client, preprocess_project, preprocess_role, preprocess_skill  # noqa: E402

# 조건 칸 → 정규화 유형 (표준 항목 연결에 쓰는 판정 기준·후보 목록)
FIELD_TYPE = {"skillIds": "SKILL", "roleIds": "ROLE", "domainIds": "DOMAIN", "clientIds": "CLIENT", "projectIds": "PROJECT",
              "certificationIds": "CERT_NAME", "jobIds": "JOB", "skillsetIds": "SKILLSET", "jobGradeIds": "JOB_GRADE",
              "teamIds": "TEAM"}
TYPE_SECTION = {"SKILL": "skill", "ROLE": "role", "DOMAIN": "domain", "CLIENT": "client", "PROJECT": "project",
                "CERT_NAME": "certification", "JOB": "job", "SKILLSET": "skillset", "JOB_GRADE": "job_grade", "TEAM": "team"}
ITEM = {"SKILL": preprocess_skill, "CLIENT": preprocess_client, "PROJECT": preprocess_project, "ROLE": preprocess_role}
GENERIC_TYPES = ("DOMAIN",)       # 여러 표준 이름에 걸치는 일반 표현을 모두로 푸는 유형 (금융 → 제1금융·제2금융)

# ---------------------------------------------------------------------------
# Jev가 보는 글 (보기·질문 문장). 고친 뒤에는 eval/compare.py로 세 세트를 함께 본다
# 답 형식 (판단마다): {"choice": 고른 보기, "confidence": 0~1, "probabilities": {보기: 확률}}
#
# Jev 1  첫 요청 (ask, 질문마다 1번): 어떻게 처리할지, 목적, 조건 이름 찾기
#   - 판단 2개 + 낱말 수만큼
#   - branch   BRANCH 4개: QUERY / CLARIFY_PURPOSE / CLARIFY_TARGET / OUT_OF_SCOPE
#   - intent   INTENTS 7개: available_staff / short_term_support / project_review / growth_check /
#                           skill_distribution / similar_experience / employee_search
#   - t0 ~ tN  LABELS 11개: O(이름 아님) / B(이름 첫 낱말)·I(이어지는 낱말) × skillIds·clientIds·domainIds·work·employeeName
#              예) "자바 개발자 찾아줘" → B-skillIds, B-work, O
#
# Jev 2  프로젝트 고르기 (project_link, 표준 프로젝트와 글자가 비슷한 구간이 있을 때만): 질문이 가리키는 프로젝트
#   - 판단 1개
#   - project  비슷한 표준 프로젝트 ID 3개 (P0001 …) / NONE
#
# Jev 3  표준 항목 연결 (_judge → 정규화 judge_row, 규칙으로 못 끝낸 표기만): 표기 → 표준 ID
#   - 1차: 표기마다 판단 1개 (기술은 2개)
#       기술 외   후보 표준 ID (R… · C… · D… · P… …) / EXCLUDED / HR_REVIEW:NEW / HR_REVIEW:UNDECIDABLE
#       기술      SKILL / NOT_SKILL,  기술 종류 15개
#   - 2차 (기술만): 고른 종류의 기술 ID (S…) / EXCLUDED / HR_REVIEW:NEW / HR_REVIEW:UNDECIDABLE
#   - 보기·기준: src/normalize/judge.py, config/standard.yml
# ---------------------------------------------------------------------------
INTENTS = {   # 위에서부터 먼저 맞는 것 하나
    "available_staff": "특정 시점(월)에 신규 프로젝트에 투입 가능한 인력. 시점이 있고 팀원 단기 지원이 아니면 이것",
    "short_term_support": "팀장이 자기 팀원 중 단기로 지원 보낼 수 있는 사람",
    "project_review": "끝난(종료된) 프로젝트에서 팀원들이 쓴 기술·역할 점검",
    "growth_check": "특정 사람이 평균이나 연차 대비 얼마나 잘하는지, 경력 정체 여부",
    "skill_distribution": "전사나 특정 도메인·직무·스킬셋 인력의 기술 구성·분포, 인원 수 (집계)",
    "similar_experience": "특정 프로젝트와 비슷한 경험, 또는 특정 고객사(회사)의 프로젝트를 해본 경험이 있는 사람",
    "employee_search": "그 밖에 기술·역할·도메인·직무·경력 조건에 맞는 사람 찾기 (고객사 경험 조건 없음)",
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
GUIDE = {"skillIds": "기술·언어·프레임워크·도구·제품 이름",
         "clientIds": "고객사·회사·기관 이름 (프로젝트 이름 안에 들어 있는 회사 이름은 제외)",
         "domainIds": "산업·도메인 이름 (통신, 금융, 제조, 공공, 미디어 …)",
         "work": "사람이 맡는 일이나 전문 분야의 이름: 프로젝트 역할(PM, PL, DBA, 백엔드 개발자, ○○ 담당, ○○ 엔지니어, ○○ 아키텍트), "
                 "'○○ 직무'의 ○○, '○○ 스킬셋'의 ○○, 직군('개발자', '아키텍트')",
         "employeeName": "특정 사람(구성원)의 이름"}
KIND_NAME = {"skillIds": "기술", "clientIds": "고객사", "domainIds": "도메인", "work": "일(역할·직무·스킬셋)",
             "employeeName": "사람 이름"}
LABELS = {"O": "어느 이름에도 속하지 않는다: 동사·형용사, 기간·인원수, 지시어(그·이·저·그중·여기), "
               "이름 없이 쓴 일반어(기술·역할·인력·사람·팀원·프로젝트·경험·직무·스킬셋·쪽·분야·관련)",
          **{f"{t}-{k}": (f"{n}의 첫 낱말 ({GUIDE[k]})" if t == "B" else f"바로 앞 낱말에 이어지는 같은 {n}의 낱말")
             for k, n in KIND_NAME.items() for t in "BI"}}
ASK_BRANCH = "사용자 질문을 인력·프로젝트 검색 챗봇이 어떻게 처리할지 고른다. 이전 대화와 되물은 내용이 있으면 함께 본다."
ASK_INTENT = "검색 목적 하나를 고른다 (위에서부터 먼저 맞는 것). 이전 대화를 이어 가는 질문이면 이어지는 목적을 고른다."
ASK_WORD = ("이번 질문의 {n}번째 낱말 「{word}」 (바로 앞 낱말: 「{prev}」)이 어떤 이름의 일부인지 고른다. "   # 낱말마다 하나
            "조사가 붙어 있어도 이름이면 이름으로 본다. 줄임말·한글 표기·영문 표기·오타도 이름으로 본다. "
            "사람 이름에 붙은 '이·의·가'는 사람 이름. 이전 대화에서 이미 말한 조건은 O.")
ASK_PROJECT = ("질문이 이름으로 가리키는 프로젝트를 고른다. 질문 속 이름이 표준 이름보다 짧아도(연도·차수·고객사·꼬리말 생략, 줄임말) "
               "같은 사업이면 그 프로젝트다. 질문에 프로젝트 이름이 없으면 NONE.")   # 보기: 비슷한 표준 프로젝트 상위 3개 + NONE

DEFAULT_LIMIT = 20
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

CANDIDATE_TOP = 3                  # 후보 중 선택 보기 수
OPTION_MIN = 0.1                   # 목적 보기: Jev 목적 확률이 이 이상인 것 (상위 CANDIDATE_TOP개)

# ---------------------------------------------------------------------------
# 판단 기준 (확률·규칙)
# ---------------------------------------------------------------------------
IN_NAME = 0.4                      # '해당 없음'(O)이 아닐 확률이 이 이상이면 이름의 낱말 (낯선 이름은 O 확신이 0.5 안팎)
KIND_MIN = 0.2                     # 이름 조각의 종류 후보: 그 종류 확률(B+I, 이름일 확률 대비 평균)이 이 이상이면 모두 연결해 본다
CONFIDENT = 0.9                    # Jev가 고르지 않은 종류로 연결하거나, 사람 이름 조각을 다른 항목으로 볼 때의 확신 기준
BARE_JOB = {"개발자": "J05", "아키텍트": "J03"}   # 꾸밈말 없이 직군만 쓴 말은 직무 (명세 규칙, 판정 없이 바로 확정)
MARKERS = {"스킬셋": "skillsetIds", "직무": "jobIds"}
TAIL_WORDS = (*MARKERS, "도메인", "고객사", "분야")   # 이름 조각 끝에 붙어도 이름이 아닌 말 ("금융 도메인" → 금융)
# 연결 실패·대상 아님일 때 다시 시도할 종류 (헷갈리기 쉬운 순서)
RETRY = {"jobIds": ["roleIds"], "roleIds": [], "skillsetIds": ["roleIds"],
         "skillIds": ["clientIds", "skillsetIds"], "clientIds": ["skillIds"], "domainIds": ["clientIds", "skillsetIds"],
         "projectIds": ["clientIds", "domainIds"]}
LONG = 8                           # 프로젝트 이름 구간은 8단어까지
PROJECT_MIN = 0.5                  # 프로젝트 후보 구간: 1순위 표준 프로젝트와 글자 유사도 (확정은 연결 Jev, 프로젝트 기준 0.7)
PROJECT_TOP = 3                    # 후보 표준 프로젝트 수 (유사도 높은 순)
INTENT_CHANGE = 0.8                # 이어지는 질문에서 앞 목적과 다른 목적으로 바꾸는 Jev 확신 기준 (개발용: 다르게 고른 5건 모두 0.43~0.59, 모두 오답)
PROJECT_PICK = 0.5                # 프로젝트 선택 확신 기준. 보기가 글자 비슷한 3개 + NONE뿐이라 연결 기준(0.8)보다 낮게 (개발용: 0.5~0.8 2건 모두 맞음)
JOSA = ("으로는", "에서는", "에서", "으로", "이랑", "까지", "부터", "에게", "중에",
        "로", "을", "를", "은", "는", "이", "가", "의", "에", "와", "과", "랑", "도", "만", "쪽", "중")
INNER_JOSA = ("에서", "으로", "에", "로", "을", "를", "은", "는")
STOP = {"가진", "있는", "있고", "있어", "할", "해본", "써본", "가능한", "가능하고", "가능", "쓸", "줄", "아는", "잘하는", "경험",
        "사람", "사람들", "팀원", "팀원들", "인력", "기준", "참여한", "중", "중에서", "그중", "그중에", "그중에서",
        "이상", "이하", "미만", "차"}   # 수량 낱말 ("3년 차 이상")
YEAR = re.compile(r"^\d{2,4}년$")
COUNT = re.compile(r"^\d+\s*(년차?|명|개월|월)")    # 수량 낱말 ("15년차", "3명"): 직군의 꾸밈말이 아니다
MONTH = re.compile(r"다음\s*달|담달|이번\s*달|(?:\d{4}\s*년\s*|내년\s*)?\d{1,2}\s*월")
PERIOD = re.compile(r"작년|올해|최근\s*\d+\s*년")
ENDED = re.compile(r"끝난|끝나|끝났|종료|마친|완료된")



# ---------------------------------------------------------------------------
# 기간
# ---------------------------------------------------------------------------

def _ym(y: int, m: int) -> str:
    return f"{y:04d}-{m:02d}"


def resolve_month(text: str | None, asked_at: str) -> dict | None:
    """'다음 달' / '이번 달' / '2027년 5월' / '내년 5월' / '5월' → {from, to} (한 달). 못 풀면 None."""
    if not text:
        return None
    y, m = int(asked_at[:4]), int(asked_at[5:7])
    t = text.replace(" ", "")
    if "다음달" in t or "담달" in t:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return {"from": _ym(y, m), "to": _ym(y, m)}
    if "이번달" in t:
        return {"from": _ym(y, m), "to": _ym(y, m)}
    full = re.search(r"(\d{4})년(\d{1,2})월", t)
    if full:
        return {"from": _ym(int(full[1]), int(full[2])), "to": _ym(int(full[1]), int(full[2]))}
    mo = re.search(r"(\d{1,2})월", t)
    if mo and 1 <= int(mo[1]) <= 12:
        want = int(mo[1])
        year = y + 1 if "내년" in t or want < m else y          # 이미 지난 달이면 내년
        return {"from": _ym(year, want), "to": _ym(year, want)}
    return None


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


# ---------------------------------------------------------------------------
# 표준 항목 연결
# ---------------------------------------------------------------------------

@functools.lru_cache(maxsize=None)
def member_skill_ids() -> dict[str, list[str]]:
    """프로젝트 기술(S…) → 같은 이름의 보유기술(MS…). 이름 끝 Framework는 떼고 비교 (Spring Framework ↔ Spring)."""
    key = lambda n: re.sub(r"frameworks?$", "", make_key(n))
    by_key: dict[str, list[str]] = {}
    for m in _standard()["member_skill"]:
        by_key.setdefault(key(m["name"]), []).append(m["id"])
    return {s["id"]: by_key[key(s["name"])] for s in _standard()["skill"] if key(s["name"]) in by_key}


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


def _judge(question: str, items: list[tuple[str, str]]) -> list[dict]:
    """(칸, 표기) 목록 → resolved 목록 (같은 순서). text는 질문 속 표기 그대로."""
    out, mentions = [None] * len(items), []
    for i, (field, raw) in enumerate(items):
        text = re.sub(r"\s*프로젝트$", "", raw) or raw if field == "projectIds" else raw   # 표준 프로젝트 이름은 "프로젝트"로 안 끝남
        ids = generic_ids(FIELD_TYPE[field], text, question)
        if not ids and field == "jobIds" and text in BARE_JOB:
            ids = [BARE_JOB[text]]                 # 꾸밈말 없는 직군: 표준 이름(Software Development)과 달라 판정이 확정 못 함
        if not ids and field == "projectIds":      # 정규화는 고객사 칸까지 맞아야 규칙 확정, 질문에는 그 칸이 없음
            hit = index("PROJECT").exact.get(_mention(i, field, text, question)["key"], ())
            ids = sorted(hit) if len(hit) == 1 else []
        if ids:
            out[i] = {"text": raw, "field": field, "standardIds": ids, "status": "linked", "confidence": 1.0,
                      "suggestions": [], "hrReason": None}
        else:
            mentions.append(_mention(i, field, text, question))
    if mentions:
        results, _ = judge_row(mentions, None, use_alias=False, reuse=False)
        by_id = {m["mention_id"]: m for m in mentions}
        for r in results:
            m = by_id[r["mention_id"]]
            o = decide.output(m, r, None)
            status = {"AUTO": "linked", "EXCLUDED": "excluded"}.get(o["status"], "unresolved")
            out[m["fragment_index"]] = {"text": items[m["fragment_index"]][1], "field": m["source_field"],
                                        "standardIds": [o["standard_id"]] if status == "linked" else [],
                                        "status": status, "confidence": o["confidence"],
                                        "suggestions": [{"standardId": x["standard_id"], "name": x["name"], "probability": x["probability"]}
                                                        for x in o["suggestions"]], "hrReason": o["hr_reason"]}
    return out


def _base(req: dict) -> dict:
    """이어서 처리할 이전 조건: pending(되물은 뒤 답) → 마지막 assistant 턴의 query → 없음."""
    if req.get("pending"):
        p = req["pending"]
        return {"intent": p.get("intent"), "filters": p.get("filters") or {}, "target": p.get("target") or {}, "limit": p.get("limit")}
    for turn in reversed(req.get("history") or []):
        if turn.get("role") == "assistant" and turn.get("query"):
            q = turn["query"]
            return {"intent": q.get("intent"), "filters": q.get("filters") or {}, "target": q.get("target") or {}}
    return {"intent": None, "filters": {}, "target": {}}


def _user_message(req: dict, base: dict) -> str:
    lines = [f"질문 시각: {req.get('askedAt')}"]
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


def link(question: str, items: list[tuple[str, list[tuple[str, bool]]]]) -> list[dict]:
    """(조각, [(종류, Jev도 고름)]) → resolved [{text, field, standardIds, status, confidence, suggestions, hrReason}].
    종류를 차례로 연결해 처음 성공한 것으로. Jev가 고르지 않은 종류는 확신 CONFIDENT 이상만.
    status: linked(자동 확정) / unresolved(표준에 없음·확신 부족 → 조건에 넣지 않음) / excluded(대상 아님)."""
    out = [None] * len(items)
    for k in range(4):
        todo = [i for i, (_, kinds) in enumerate(items)
                if len(kinds) > k and (out[i] is None or out[i]["status"] in ("unresolved", "excluded"))]
        if not todo:
            break
        for i, x in zip(todo, _judge(question, [(items[i][1][k][0], items[i][0]) for i in todo])):
            picked = items[i][1][k][1]
            if out[i] is None or (x["status"] == "linked" and (picked or x["confidence"] >= CONFIDENT)):
                out[i] = x
    return out


# ---------------------------------------------------------------------------
# 낱말 라벨 (Jev) + 정리 (규칙)
# ---------------------------------------------------------------------------

def strip_josa(s: str, times: int = 2) -> str:
    for _ in range(times):
        for j in JOSA:
            if s.endswith(j) and len(s) > len(j) + 1:
                s = s[: -len(j)].rstrip()
                break
    return s


def _tokens(q: str) -> list[str]:
    return [t.strip(",.") for t in re.split(r"[\s?!]+", q) if t.strip(",.")]


def spans(q: str, longest: int = 4) -> list[str]:
    """1~longest단어 조각 (조사를 뗀 형태도). 쉼표는 이름 안에도 있어 자르지 않는다."""
    toks, out = _tokens(q), []
    for n in range(1, longest + 1):
        for i in range(len(toks) - n + 1):
            s = " ".join(toks[i:i + n])
            out += [s, strip_josa(s)]
    return list(dict.fromkeys(x for x in out if x))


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


def ask(state: str, ws: list[tuple[str, int, int]]) -> dict:
    """첫 Jev 요청 1회: 분기·intent와 낱말마다 라벨(어느 종류 이름의 첫 낱말 B / 이어지는 낱말 I / 해당 없음 O)."""
    qs = {"branch": {"type": "choice", "criteria": BRANCH, "instructions": ASK_BRANCH},
          "intent": {"type": "choice", "criteria": INTENTS, "instructions": ASK_INTENT}}
    for i, (w, _, _) in enumerate(ws):
        qs[f"t{i}"] = {"type": "choice", "criteria": LABELS,
                       "instructions": ASK_WORD.format(n=i + 1, word=w, prev=ws[i - 1][0] if i else "(없음)")}
    return jev_call(state, qs, kind="조각선택")["answers"]


def pick(q: str, ws: list[tuple[str, int, int]], answers: dict) -> dict[str, list[tuple[str, float]]]:
    """낱말 라벨 → 종류 → [(조각, 종류 확률)]. 이어지는(I) 같은 종류 낱말을 한 조각으로 묶는다.
    보기별 확률로 판단: O가 아닐 확률이 IN_NAME 이상이면 이름 낱말, 종류 확률이 KIND_MIN 이상인 종류는 모두 후보 (연결에서 차례로 시도)."""
    picked, cur = collections.defaultdict(list), None          # cur = [주 종류, 시작, 끝, {종류: 확률 합}, 낱말 수]

    def close():
        if not cur:
            return
        toks = strip_josa(q[cur[1]:cur[2]].rstrip(".")).split()
        while toks and strip_josa(toks[-1]).startswith(TAIL_WORDS):       # 표시어(직무·스킬셋)·종류 이름(도메인 등)은 이름이 아니다
            toks = toks[:-1]
        for k, v in cur[3].items():
            if toks and v / cur[4] >= KIND_MIN:
                picked[k].append((" ".join(toks), v / cur[4]))

    for i, (_, s, e) in enumerate(ws):
        a = answers.get(f"t{i}") or {}
        pr = a.get("probabilities") or {a.get("choice", "O"): 1.0}
        name_p = 1 - pr.get("O", 0)
        if name_p < IN_NAME:
            close()
            cur = None
            continue
        kinds = {k: (pr.get(f"B-{k}", 0) + pr.get(f"I-{k}", 0)) / name_p for k in KIND_NAME}
        top = max(kinds, key=kinds.get)
        if cur and cur[0] == top and pr.get(f"I-{top}", 0) >= pr.get(f"B-{top}", 0):
            cur[2], cur[4] = e, cur[4] + 1
            for k in kinds:
                cur[3][k] += kinds[k]
        else:
            close()
            cur = [top, s, e, kinds, 1]
    close()
    return picked


def clean(span: str) -> str | None:
    """고른 조각 정리: 끝 조사와 끝에 붙은 일반어("경험", "중에서")를 떼고,
    이름 중간에 일반어·연도 낱말이 있거나 중간 단어에 조사가 붙었으면(구 경계를 넘음) 버린다."""
    toks = strip_josa(span).split()
    while toks and (toks[-1] in STOP or YEAR.match(toks[-1])):
        toks = strip_josa(" ".join(toks[:-1])).split()
    while toks and (toks[0] in STOP or YEAR.match(toks[0])):
        toks = toks[1:]
    if not toks or any(t in STOP or YEAR.match(t) for t in toks) or any(t.endswith(INNER_JOSA) and len(t) > 2 for t in toks[:-1]):
        return None
    return " ".join(toks)


def kinds_for(span: str, picks: list[tuple[str, float]], question: str) -> list[tuple[str, bool]]:
    """조각의 후보 종류 순서 [(종류, Jev도 고름)]: Jev 확신 순, 그다음 헷갈리기 쉬운 종류.
    work: 뒤에 '직무'·직군만 쓴 말 → 직무, 뒤에 '스킬셋'·스킬셋 이름 그대로 → 스킬셋, 그 밖 → 역할.
    사람 이름은 넣지 않는다 (연결이 안 되면 이름으로, conditions에서)."""
    followed = lambda w: re.search(re.escape(span) + r"\s*" + w, question)
    k = make_key(span)
    skillset = followed("스킬셋") or (k in index("SKILLSET").exact and k not in index("ROLE").exact)   # 둘 다인 이름(PMO)은 표시가 있을 때만
    kinds = []
    for f, _ in sorted(picks, key=lambda x: -x[1]):
        if f == "employeeName":
            continue
        if f == "work":
            f = "jobIds" if followed("직무") or span in BARE_JOB else "skillsetIds" if skillset else "roleIds"
        elif f == "skillsetIds" and not skillset:
            f = "skillIds"                                     # 스킬셋은 명시적일 때만
        if f not in [k for k, _ in kinds]:
            kinds.append((f, True))
    for f in RETRY.get(kinds[0][0], []) if kinds else []:
        if f not in [k for k, _ in kinds] and f not in ("jobIds", "skillsetIds"):   # 직무·스킬셋은 표시가 있을 때만
            kinds.append((f, False))
    return kinds[:4]


def project_link(question: str) -> dict | None:
    """3~8단어 구간과 글자가 비슷한 표준 프로젝트 상위 PROJECT_TOP개를 선택지로 Jev에 "질문이 가리키는 프로젝트는?" (+ NONE).
    연결 Jev(정규화용)는 이름이 조금만 달라도 NEW(새 프로젝트)로 봐서 쓰지 않는다: 챗봇 질문은 있는 프로젝트를 줄여 부르는 경우가 대부분."""
    best = {}                                                  # 표준 프로젝트 → (글자 유사도, 구간)
    for s in spans(question, LONG):
        if len(s.split()) >= 3:
            for pid, sim in (resolve(_mention(0, "projectIds", s, question)).get("candidates") or [])[:1]:
                if sim >= PROJECT_MIN and sim > best.get(pid, (0,))[0]:
                    best[pid] = (sim, s)
    top = sorted(best, key=lambda p: -best[p][0])[:PROJECT_TOP]
    if not top:
        return None
    names = {x["id"]: x["name"] for x in _standard()["project"]}
    q = {"type": "choice", "criteria": {**{p: names[p] for p in top}, "NONE": "질문에 이 중 어느 프로젝트도 나오지 않는다"},
         "instructions": ASK_PROJECT}
    a = jev_call(question, {"project": q}, kind="프로젝트")["answers"]["project"]
    if a["choice"] not in best or a["confidence"] < PROJECT_PICK:
        return None
    return {"text": best[a["choice"]][1], "field": "projectIds", "standardIds": [a["choice"]], "status": "linked",
            "confidence": a["confidence"], "suggestions": [], "hrReason": None}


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


def marker_links(question: str) -> list[dict]:
    """표시 단어("스킬셋", "직무") 바로 앞 1~4단어를 그 종류로 연결해, 연결되는 것 중 가장 긴 조각 하나씩."""
    out, toks = [], _tokens(question)
    for i, t in enumerate(toks):
        field = next((f for w, f in MARKERS.items() if t.startswith(w)), None)
        if not field:
            continue
        cands = [" ".join(toks[j:i]) for j in range(max(0, i - 4), i)]          # 긴 것부터
        cands = [strip_josa(c) if j == 0 else c for j, c in enumerate(cands)]
        for x in _judge(question, [(field, c) for c in cands]):
            if x["status"] == "linked":
                out.append(x)
                break
    return out


def modified(word: str, question: str, others: set[str] = frozenset()) -> str | None:
    """직군 낱말("개발자", "아키텍트") 바로 앞에 꾸밈말이 붙었으면 둘을 합친 말 ("시스템 아키텍트") → 역할.
    정답 기준: 꾸밈말 없이 직군만 쓴 말만 직무. 꾸밈말 = 조사·일반어·연도·수량 낱말이 아닌 앞 낱말 (clean으로 바뀌지 않는 낱말).
    합친 말이 표준 역할로 확정되지 않으면 조건에서 빠진다 (직무로 잘못 거르는 것보다 낫다).
    others: Jev가 다른 종류(기술·고객사·도메인)로 고른 조각. 그건 꾸밈말이 아니라 따로 조건 ("자바 개발자" = 자바 + 개발자)."""
    toks = _tokens(question)
    for i, t in enumerate(toks):
        if i and strip_josa(t) == word and clean(toks[i - 1]) == toks[i - 1] and toks[i - 1] not in others \
                and not COUNT.match(toks[i - 1]):
            return f"{toks[i - 1]} {word}"
    return None


def conditions(question: str, picked: dict) -> tuple[list[dict], str | None]:
    """고른 조각 → (resolved, 사람 이름)."""
    by_span = collections.defaultdict(list)                    # 정리한 조각 → [(종류, 확신)]
    others = {x for f, v in picked.items() if f not in ("work", "employeeName") for s, _ in v if (x := clean(s))}
    for f, v in picked.items():
        for s, c in v:
            if not (s := s if f == "projectIds" else clean(s)):     # 프로젝트 이름(LLM)은 연도·차수까지 이름이라 자르지 않음
                continue
            by_span[(s in BARE_JOB and modified(s, question, others)) or s].append((f, c))
    names = [s for s, p in by_span.items() if max(p, key=lambda x: x[1])[0] == "employeeName"]
    items = [(s, k) for s, p in by_span.items() if (k := kinds_for(s, p, question))]
    have = {s for s, _ in items}
    for sp in spans(question):                                 # 표준 역할·고객사 이름 그대로 (Jev가 놓친 것)
        for s in dict.fromkeys(filter(None, (strip_josa(sp, 1), clean(sp)))):   # 조사 한 번만 뗀 것도 ("경기도에서" → 경기도)
            for field, kind in (("roleIds", "ROLE"), ("clientIds", "CLIENT")):
                if s not in have and index(kind).exact.get(make_key(s)):
                    items.append((s, [(field, True)]))
                    have.add(s)
    items = [(s, k) for s, k in items                          # 다른 조각 안에 든 짧은 조각은 뺀다 ("데이터 엔지니어" 안의 "엔지니어")
             if not any(s != t and re.search(r"(^|\s)" + re.escape(s) + r"($|\s)", t) for t, _ in items)]
    marked = marker_links(question)                            # "○○ 스킬셋", "○○ 직무"
    items = [(s, k) for s, k in items if not any(s in m["text"] for m in marked)]
    proj = project_link(question)
    if proj:                                                   # 연결된 프로젝트 구간과 겹치는 조각은 뺀다
        start, n = question.find(proj["text"]), len(proj["text"])
        overlaps = lambda x: (i := question.find(x)) >= 0 and i < start + n and start < i + len(x)
        items = [(s, k) for s, k in items if not overlaps(s)]
    resolved = link(question, items) if items else []
    for i, (s, _) in enumerate(items):                         # 사람 이름 조각은 다른 항목으로 확실히 연결될 때만 그쪽
        if s in names:
            if resolved[i]["status"] == "linked" and resolved[i]["confidence"] >= CONFIDENT:
                names.remove(s)
            else:
                resolved[i] = None
    return [x for x in resolved if x] + ([proj] if proj else []) + marked, person_name(names[0], question) if names else None


def resolve_conditions(req: dict, base: dict, ws: list, first: dict) -> tuple[list[dict], str | None]:
    """조건 조각 → (resolved, 사람 이름). LLM이 조건 표기를 질문 글자 그대로 뽑고(llm_parse), 표준 ID 연결은 Jev.
    안전장치: LLM이 아무것도 못 뽑았거나, 뽑은 표기 중 하나라도 연결에 실패하거나, LLM 호출이 실패하면
    그 질문만 첫 Jev 요청의 낱말 라벨로 다시 한다 (낱말 라벨은 첫 요청에 이미 있어 Jev 요청이 늘지 않는다)."""
    q = req["question"]
    try:
        resolved, name = conditions(q, llm_parse.picks(q, _user_message(req, base)))
        if (resolved or name) and all(r["status"] != "unresolved" for r in resolved):
            return resolved, name
    except LLMError:
        pass
    return conditions(q, pick(q, ws, first))


def build_query(req: dict, first: dict | None = None) -> dict:
    """요청 {question, askedAt, history, pending} → query {type, intent, filters, target, resolved, limit}.
    first: 이미 받은 첫 Jev 답 (respond가 분기와 함께 받음). 없으면 여기서 묻는다."""
    q, asked = req["question"], req.get("askedAt") or "2026-11-25"
    base = _base(req)
    ws = words(q)
    first = first or ask(_user_message(req, base), ws)
    resolved, name = resolve_conditions(req, base, ws, first)

    projects = [r["text"] for r in resolved if r["field"] == "projectIds" and r["status"] == "linked"]
    filters = json.loads(json.dumps(base["filters"]))
    target = dict(base["target"])
    for r in resolved:
        if r["status"] != "linked":
            continue
        if r["field"] == "clientIds" and any(_in_project(q, r["text"], p) for p in projects):
            r.update(status="excluded", standardIds=[], hrReason="IN_PROJECT_NAME")   # 프로젝트 이름 속 고객사는 조건 아님
            continue
        if r["field"] == "projectIds" and "비슷" in q:
            target["similarToProjectId"] = r["standardIds"][0]                        # 비슷한 경험의 기준 프로젝트
            continue
        bucket = filters.setdefault(r["field"], [])
        bucket += [i for i in r["standardIds"] if i not in bucket]
    if filters.get("skillIds"):
        ms = [m for s in filters["skillIds"] for m in member_skill_ids().get(s, [])]
        if ms:
            filters["memberSkillIds"] = list(dict.fromkeys(ms))

    num = lambda pat: int(m[1]) if (m := re.search(pat, q)) else None
    month, period = MONTH.search(q), PERIOD.search(q)
    if month and (avail := resolve_month(month[0], asked)):
        filters["availability"] = avail
    if period and (span := resolve_period(period[0], asked)):
        filters["period"] = span
    if ENDED.search(q):
        filters["projectStatus"] = "ended"
    if (years := num(r"(\d+)\s*년\s*(?:차|이상)")):            # "15년 이상", "15년차 (이상)" → 15년 이상
        filters["minCareerYears"], filters["careerScope"] = years, "total"
    if name:
        target["employeeName"] = name
        resolved.append({"text": name, "field": "employeeName", "standardIds": [], "status": "name"})

    jev = first["intent"]
    if base["intent"] and (jev["choice"] not in INTENTS or jev.get("confidence", 0) < INTENT_CHANGE):
        intent = base["intent"]                                # 이어지는 질문은 앞 목적 (Jev가 확신 있게 다른 목적을 고를 때만 바꿈)
    else:
        intent = jev["choice"] if jev["choice"] in INTENTS else "employee_search"
        if intent == "employee_search" and (filters.get("clientIds") or target.get("similarToProjectId")):
            intent = "similar_experience"                      # 고객사·프로젝트 경험으로 찾기
        elif intent == "employee_search" and month:
            intent = "available_staff"                         # 투입 시점이 있으면 투입 가능 인력
    return {"type": "query", "intent": intent, "filters": filters, "target": target, "resolved": resolved,
            "limit": num(r"(\d+)\s*명") or base.get("limit") or DEFAULT_LIMIT}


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
        first = ask(_user_message(req, _base(req)), words(q))
        b = first["branch"]["choice"]
        if b == "OUT_OF_SCOPE":
            return {"type": "notice", "reason": "OUT_OF_SCOPE"}
        query = build_query(req, first)
    except JevError:
        return {"type": "notice", "reason": "TEMPORARY_ERROR"}
    named = any(query["filters"].get(k) for k in ("clientIds", "projectIds")) or query["target"]
    if b == "QUERY" or (b == "CLARIFY_TARGET" and named):
        out = linked_or_ask(req, query)    # 고객사·프로젝트·사람을 확정했으면 대상을 아는 것 (BRANCH 정의)
        if out is query and (about := missing(query)):
            return clarify(req, query, about, keep_intent=True)
        return out
    return clarify(req, query, "purpose" if b == "CLARIFY_PURPOSE" else "target", first=first)


def choose(req: dict) -> dict:
    """고른 보기를 pending에 더해 바로 검색 조건으로 (Jev·LLM 호출 없음). 필수 칸이 아직 비었으면 다시 되묻는다."""
    p, o = req["pending"], req["option"]
    query = {"type": "query", "intent": o.get("intent") or p.get("intent") or "employee_search",
             "filters": json.loads(json.dumps(p.get("filters") or {})), "target": dict(p.get("target") or {}),
             "resolved": [], "limit": p.get("limit") or DEFAULT_LIMIT}
    f, sid = o.get("field"), o.get("standardId")
    if f in FIELD_TYPE and sid:
        bucket = query["filters"].setdefault(f, [])
        bucket += [sid] if sid not in bucket else []
        if f == "skillIds" and (ms := member_skill_ids().get(sid)):
            query["filters"]["memberSkillIds"] = list(dict.fromkeys(query["filters"].get("memberSkillIds", []) + ms))
        query["resolved"].append({"text": o.get("label"), "field": f, "standardIds": [sid], "status": "linked",
                                  "confidence": None, "suggestions": [], "hrReason": None})
    if o.get("availability"):
        query["filters"]["availability"] = o["availability"]
    if o.get("employeeName"):
        query["target"]["employeeName"] = o["employeeName"]
    if about := missing(query):
        return clarify(req, query, about, keep_intent=True)
    return query


def options_for(req: dict, query: dict, about: str, first: dict | None) -> list[dict]:
    """되묻기 보기 (기타 제외). 목적: Jev 목적 확률 상위 + 질문 조건 이름 / 시점: 이번 달부터 3개월 / 대상: 이전 대화의 사람·프로젝트."""
    if about == "purpose":
        probs = ((first or {}).get("intent") or {}).get("probabilities") or {}
        top = [i for i, pr in sorted(probs.items(), key=lambda x: -x[1]) if i in INTENT_LABEL and pr >= OPTION_MIN]
        top = list(dict.fromkeys(top + [o["intent"] for o in CLARIFY["purpose"][1]]))[:CANDIDATE_TOP]   # 모자라면 정해 둔 보기로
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
    """흐름도 '표준 항목 연결' 분기. 확정 못 한 표기에 후보가 있으면 후보 중 선택을 되묻고 (clarify candidate),
    이번 질문의 조건이 하나도 연결되지 않았으면 해당 항목 없음 안내 (NOT_FOUND). 일부만 못 찾았으면 나머지로 검색
    (못 찾은 표기는 resolved에 unresolved로 남아 화면에 '확인하지 못한 조건'으로 보인다)."""
    have = {i for r in query["resolved"] if r["status"] == "linked" for i in r["standardIds"]}
    for r in query["resolved"]:                    # 이미 조건에 들어간 항목은 다시 묻지 않는다 ("스킬셋"만 따로 뽑힌 경우 등)
        options = [{"label": x["name"], "field": r["field"], "standardId": x["standardId"]}
                   for x in r["suggestions"] if x["standardId"] not in have][:CANDIDATE_TOP] if r["status"] == "unresolved" else []
        if options:
            return clarify(req, query, "candidate", f'"{r["text"]}"{josa(r["text"])} 어느 것을 말씀하시나요?', options)
    tried = [r for r in query["resolved"] if r["status"] != "name"]
    if tried and not any(r["status"] == "linked" for r in tried):
        return {"type": "notice", "reason": "NOT_FOUND"}
    return query


def clarify(req: dict, query: dict, about: str, question: str | None = None, options: list | None = None,
            keep_intent: bool = False, first: dict | None = None) -> dict:
    """되묻기 (최대 MAX_CLARIFY번). 지금까지 알아낸 조건은 pending에 담아 BE가 다음 요청에 그대로 실어 보낸다.
    후보 선택(candidate)은 목적을 이미 알아서 intent를 남긴다. 보기 = 최대 3개 + 기타.
    BE는 고른 보기 객체를 다음 요청의 option으로 그대로 보낸다 (기타면 사용자가 쓴 문장을 question으로)."""
    count = ((req.get("pending") or {}).get("clarifyCount") or 0) + 1
    if count > MAX_CLARIFY:
        return {"type": "notice", "reason": "TOO_MANY_CLARIFY"}
    opts = options_for(req, query, about, first) if options is None else options
    return {"type": "clarify", "about": about, "question": question or clarify_question(req, about),
            "options": opts + [OTHER], "resolved": query["resolved"],
            "pending": {"intent": query["intent"] if keep_intent or about == "candidate" else None, "filters": query["filters"],
                        "target": query["target"], "limit": query.get("limit"), "clarify": about, "clarifyCount": count}}


CLARIFY_ASK = {"purpose": "무엇을 하려고 찾는지 (신규 프로젝트 투입, 단기 지원, 비슷한 경험 등)",
               "target": "어떤 사람이나 프로젝트를 가리키는지",
               "time": "언제(몇 월) 투입할 사람을 찾는지"}


def clarify_question(req: dict, about: str) -> str:
    """흐름도 '추가 질문: LLM이 쓴 질문'. 실패하거나 답이 이상하면 정해 둔 문구 (되묻기는 호출 실패로 끝내지 않는다)."""
    system = ("너는 회사 인력·프로젝트 검색 챗봇이다. 사용자 질문만으로는 " + CLARIFY_ASK[about] + " 알 수 없어 되묻는다. "
              "존댓말 한 문장으로 짧게 묻는다. 질문에 없는 사람·회사·조건을 지어내지 않고, 보기를 나열하지 않는다. "
              '답은 JSON 객체 하나: {"question": "되물을 문장"}')
    try:
        q = llm_json(system, _user_message(req, _base(req))).get("question")
    except LLMError:
        q = None
    return q.strip() if isinstance(q, str) and 0 < len(q.strip()) <= 100 else CLARIFY[about][0]


def josa(word: str) -> str:
    """은/는: 마지막 글자 받침 (한글 아니면 '은(는)')"""
    c = word[-1:]
    return ("은" if (ord(c) - 0xAC00) % 28 else "는") if "가" <= c <= "힣" else "은(는)"
