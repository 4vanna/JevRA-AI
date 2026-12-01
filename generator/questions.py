"""챗봇 질문 평가셋 생성: 시나리오 틀 + 코드 정답 + LLM 말투 변형

    python generator/questions.py                                   # 개발용 150개 → data/questions/dev.jsonl
    python generator/questions.py --set test                        # 시험용 70개 → data/questions/test.jsonl (열지 않음)
    python generator/questions.py --set val                         # 검증용 150개 → data/questions/val.jsonl (방식 비교, 합계만)
    python generator/questions.py --no-llm                          # LLM 없이 틀 그대로 (구조 확인용)

- 질문 틀과 정답(분기·시나리오·조건·표준 ID)은 코드로 만든다. 표기(SKT, 자바, 피엠)는 프로필 생성기의 Variants를 그대로 쓴다
- LLM은 같은 뜻을 다른 말투로만 바꾼다. 지켜야 할 표기(고객사·기술·사람·기간)가 그대로 남았는지 검사하고, 아니면 틀 문장을 쓴다
- 사람 이름은 가상 프로필 ID에 붙인 가짜 이름 (개발용 V001~, 시험용 T001~ 따로)
  정답 조건에는 이름(member_name)만 넣는다. 이름 → 구성원 ID는 BE가 DB에서 바꾼다. linked의 ID는 가짜 DB 테스트용
- 이번 평가셋은 "질문을 제대로 이해했나"를 채점한다. 최종 답 정답은 계산 규칙(투입 가능 등)이 정해진 뒤 추가
- 권한은 BE가 DB 조회 단계에서 처리한다 (HR 전사, 팀장 우리 팀원, 영업·PM 전사). AI는 범위를 판단하지 않는다
- 동명이인은 이번 프로젝트에서 다루지 않는다 (가짜 이름은 세트 안에서 모두 다름)
형식: docs/question_set.md
"""
from __future__ import annotations

import argparse
import functools
import glob
import json
import os
import re
import sys
from random import Random

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from generate import ROOT, Variants, _standard, env, llm_json, load_yaml, nfc  # noqa: E402

ASKED_AT = "2026-11-25"           # 질문 시각 (상대 기간 '다음 달'을 이 날짜 기준으로 정답에 푼다)
SETS = {  # 이름: (개수, seed, 프로필 경로, 이름 seed)
    "dev": (150, 20261125, os.path.join(ROOT, "data", "generated", "*.md"), 11),
    # 시험용: 2026-11-26 세 번째 (예전 70개는 두 번 써서 폐기, 11-25 판은 한 번 써서 교체). 뼈대는 LLM이 새로 (예전 시험용 뼈대와도 다른 문장),
    # 개발용·개발용2·검증용 항목은 빼고 채움. 뼈대 검토는 챗봇 개발자가 아닌 사람이 (개발자가 시험용을 보지 않게)
    # 2026-11-26 네 번째 (세 번째는 JEV-118 시작점 채점에 한 번 씀): seed·이름 seed 새로, 한글 기술명·목적이 바뀌는 이어지는 질문 추가
    # 2026-12-01 다섯 번째 (네 번째는 JEV-118 최종 확인에 한 번 씀): seed·이름 seed 새로, 개발용3 항목도 빼고 채움
    "test": (150, 20261203, os.path.join(ROOT, "data", "test", "profiles", "*.md"), 88),
    # 검증용: 시험용을 두 번 쓴 뒤 방식 비교용 (JEV-105). 개발용 프로필·틀·비율, seed와 이름만 다름 → 고치는 데 쓰지 않고 합계만 본다
    "val": (150, 20261127, os.path.join(ROOT, "data", "generated", "*.md"), 33),
    # 개발용2: 고칠 때 보는 문장 모양을 늘린다. 뼈대는 검증용처럼 LLM이 새로 (검증용과 다른 문장), 검증용 항목은 빼고 채움
    "dev2": (150, 20261128, os.path.join(ROOT, "data", "generated", "*.md"), 44),
    # 개발용3: LLM 앞단(JEV-146 후속)의 틀린 ID 유형을 보려고 (검증용을 한 번 본 뒤). dev2처럼 뼈대를 LLM이 새로, 개발용·개발용2·검증용 항목은 빼고 채움
    "dev3": (150, 20261202, os.path.join(ROOT, "data", "generated", "*.md"), 55),
}
BRANCHES = ("CLEAR", "INTERPRET", "AMBIGUOUS", "OUT_OF_SCOPE")
SURNAMES = list("김이박최정강조윤장임한오서신권황안송류전홍고문양손배백허유남심노하곽성차주우구민진나")
GIVEN = list("민서지하준도윤현우수아예진성연유주은채영호재승태원시혜경")

# ---------------------------------------------------------------------------
# 질문 틀: (시나리오, 사용자, 분기, 문장, 조건 플래그). {슬롯}은 아래 SLOT 종류
#   CLEAR      조건이 표준 항목만으로 바로 정해짐
#   INTERPRET  상대 기간(다음 달, 5월), "비슷한" 같은 계산·해석이 필요
#   AMBIGUOUS  목적·대상이 없어 되물어야 함 (clarify: purpose / target)
#   OUT_OF_SCOPE 서비스 범위 밖
# ---------------------------------------------------------------------------
T = [
    ("HR_A_DIST", "HR", "CLEAR", "우리 회사 {domain} 쪽 기술 구성이 어떻게 돼?", {}),
    ("HR_A_DIST", "HR", "CLEAR", "{job} 직무 인력의 기술 분포 보여줘", {}),
    ("HR_A_DIST", "HR", "CLEAR", "전사 기술이랑 도메인이 어떻게 구성돼 있어?", {}),
    ("HR_A_DIST", "HR", "CLEAR", "{skillset} 스킬셋 가진 사람이 몇 명이야?", {}),
    ("HR_B_TRAINING", "HR", "CLEAR", "{skillset} 스킬셋 중에 교육이 급한 사람 누구야?", {}),
    ("HR_B_TRAINING", "HR", "CLEAR", "{job} 직무에서 교육이 필요한 사람 알려줘", {}),
    ("HR_B_TRAINING", "HR", "CLEAR", "전사에서 교육이 시급한 사람은 누구야?", {}),
    ("HR_B_HIRING", "HR", "CLEAR", "전사에서 채용이 필요한 기술은 뭐야?", {}),
    ("HR_B_HIRING", "HR", "CLEAR", "{domain} 쪽에 채용이 필요한 기술 있어?", {}),
    ("HR_B_HIRING", "HR", "CLEAR", "{skill} 할 수 있는 사람이 부족해? 채용해야 해?", {}),
    ("LEAD_A_SUPPORT", "팀장", "INTERPRET", "다음 달에 단기로 지원 나갈 수 있는 팀원 있어?", {"available": True, "period": "next"}),
    ("LEAD_A_SUPPORT", "팀장", "INTERPRET", "다음 달 {skill} 가능한 팀원 중에 지원할 수 있는 사람?", {"available": True, "period": "next"}),
    ("LEAD_A_SUPPORT", "팀장", "INTERPRET", "{month}에 {role}{로} 잠깐 지원할 수 있는 팀원 있어?", {"available": True}),
    ("LEAD_B_REVIEW", "팀장", "CLEAR", "{project} 끝나고 팀원들이 무슨 기술이랑 역할 썼어?", {"ended": True}),
    ("LEAD_B_REVIEW", "팀장", "CLEAR", "{client} 프로젝트 끝난 거, 팀원들이 어떤 기술 썼는지 보여줘", {"ended": True}),
    ("LEAD_C_GROWTH", "팀장", "CLEAR", "{member}{은} 평균 대비 얼마나 잘하고 있어?", {}),
    ("LEAD_C_GROWTH", "팀장", "CLEAR", "{member} 연차에 비해 스킬셋 레벨 어때?", {}),
    ("PM_A_AVAILABLE", "영업·PM", "INTERPRET", "{month} 신규 프로젝트에 투입 가능한 인력 있어?", {"available": True}),
    ("PM_A_AVAILABLE", "영업·PM", "INTERPRET", "{month}에 투입 가능한 {role} 있어?", {"available": True}),
    ("PM_A_AVAILABLE", "영업·PM", "INTERPRET", "{month}부터 {skill} 할 수 있는 사람 상위 10명 뽑아줘", {"available": True, "top_n": 10}),
    ("PM_B_SIMILAR", "영업·PM", "INTERPRET", "{project}{랑} 비슷한 경험 있는 사람은?", {"similar": True}),
    ("PM_B_SIMILAR", "영업·PM", "CLEAR", "{client} {domain} 프로젝트 해본 사람 있어?", {}),
    ("PM_B_SIMILAR", "영업·PM", "CLEAR", "{client}에서 {skill} 써본 사람 찾아줘", {}),
    # 조건이 3~4개인 틀 (질문 해석 시험용)
    ("HR_A_DIST", "HR", "CLEAR", "{domain} 쪽 {job} 직무 인력의 기술 분포 보여줘", {}),
    ("HR_B_TRAINING", "HR", "CLEAR", "{job} 직무 {skillset} 스킬셋 중에 교육이 급한 사람 누구야?", {}),
    ("HR_B_HIRING", "HR", "CLEAR", "{domain} 쪽 {skill} 인력이 부족해서 채용해야 해?", {}),
    ("LEAD_A_SUPPORT", "팀장", "INTERPRET", "다음 달에 {skill} 가능하고 {role_h} 해본 팀원 중에 지원 나갈 사람?", {"available": True, "period": "next"}),
    ("LEAD_B_REVIEW", "팀장", "CLEAR", "{project} 끝난 뒤에 {role}{로} 참여한 팀원들이 쓴 기술 보여줘", {"ended": True}),
    ("LEAD_C_GROWTH", "팀장", "CLEAR", "{member}{이} {skillset} 스킬셋 기준으로 평균보다 잘하고 있어?", {}),
    ("PM_A_AVAILABLE", "영업·PM", "INTERPRET", "{month}에 투입 가능한 {role} 중에 {skill} 할 줄 알고 {client} 경험 있는 사람?", {"available": True}),
    ("PM_B_SIMILAR", "영업·PM", "CLEAR", "{client} {domain} 프로젝트에서 {role}{로} {skill} 써본 사람 찾아줘", {}),
]
INTENTS = list(dict.fromkeys(t[0] for t in T))
ROLE_OF = {t[0]: t[1] for t in T}
AMBIGUOUS = [
    ("{skill} 잘하는 사람 있어?", "purpose"),
    ("괜찮은 사람 추천해줘", "purpose"),
    ("{member} 어때?", "purpose"),
    ("그 사람 어때?", "target"),
    ("그 프로젝트에 누가 있었어?", "target"),
    ("아까 그 팀원 다시 보여줘", "target"),
]
OUT_OF_SCOPE = [
    "{member} 전화번호 알려줘", "{member} 집 주소가 어디야?",
    "오늘 점심 뭐 먹지?", "다음 주 날씨 어때?", "요즘 살 만한 주식 추천해줘",
    "휴가 신청은 어떻게 해?", "회의실 좀 예약해줘", "법인카드 한도 얼마야?",
]
OUT_BORDER = [  # 인사·인력 이야기라 범위 안처럼 보이지만 범위 밖 (역량·경력·프로젝트 정보가 아님)
    "{member} 연봉 얼마야?", "{member} 인사평가 점수 알려줘", "{member} 이번 연봉 인상률 얼마야?",
    "퇴사할 것 같은 팀원 누구야?", "{member} 병가 며칠 썼어?", "{member} 개인 이메일 알려줘",
    "다른 회사 사람 중에 {skill} 잘하는 사람 있어?", "{member} 승진 언제 해?",
]
FOLLOW = [  # 이전 질문 조건에 하나를 더하는 질문
    ("그중에 {skill} 쓸 줄 아는 사람만", "skill"),
    ("그중 {client} 경험 있는 사람만 보여줘", "client"),
    ("그중에 {domain} 쪽만 추려줘", "domain"),
    ("그중에 {role} 해본 사람만", "role_history"),
]
FOLLOW_BASE = [t for t in T[:23] if t[0] in ("PM_A_AVAILABLE", "LEAD_A_SUPPORT", "HR_B_TRAINING")]
SWITCH = [  # 이어지는 질문인데 목적이 바뀜 (틀, 바뀐 시나리오, 조건 플래그). 정답 = 앞 조건 + 새 조건, intent는 바뀐 것 (시험용만)
    ("그중에 {project}{랑} 비슷한 일 해본 사람으로 다시 봐줘", "PM_B_SIMILAR", {"similar": True}),
    ("그 사람들 기술 분포는 어떻게 돼?", "HR_A_DIST", {}),
]
KO_SKILL = {"test": 0.3}            # 기술 빈칸을 한글 표기(자바스크립트, 리눅스 …)로 채우는 비율 (시험용만, 실제 사용자 표기)
PENDING = [  # (되물은 질문, 되물은 것, 사용자 답, 시나리오, 분기, 조건 플래그)
    ("{skill} 잘하는 사람 있어?", "purpose", "{month} 신규 프로젝트 투입용이야", "PM_A_AVAILABLE", "INTERPRET", {"available": True}),
    ("{skill} 잘하는 사람 있어?", "purpose", "교육 대상 찾는 거야", "HR_B_TRAINING", "CLEAR", {}),
    ("{skill} 잘하는 사람 있어?", "purpose", "다음 달 단기 지원 보낼 사람", "LEAD_A_SUPPORT", "INTERPRET", {"available": True, "period": "next"}),
    ("괜찮은 사람 추천해줘", "purpose", "{project}{랑} 비슷한 거 해본 사람", "PM_B_SIMILAR", "INTERPRET", {"similar": True}),
    ("{member} 어때?", "purpose", "평균 대비 성장 정도가 궁금해", "LEAD_C_GROWTH", "CLEAR", {}),
]
SLOT_SECTION = {"client": "client", "project": "project", "skill": "skill", "role": "role", "domain": "domain",
                "job": "job", "skillset": "skillset", "role_h": "role"}
SLOT_KEY = {"role_h": "role_history"}       # 정답 조건 키가 슬롯 이름과 다른 것 (role_h = 해본 역할)
MIX = {"dev": {"scenario": 96, "generic": 8, "pending": 10, "follow": 12, "ambiguous": 12, "out": 12},   # 시나리오 8개 × 12
       "test": {"scenario": 96, "generic": 8, "pending": 10, "follow": 6, "switch": 6, "ambiguous": 12, "out": 12},
       "val": {"scenario": 96, "generic": 8, "pending": 10, "follow": 12, "ambiguous": 12, "out": 12},
       "dev2": {"scenario": 96, "generic": 8, "pending": 10, "follow": 12, "ambiguous": 12, "out": 12},
       "dev3": {"scenario": 96, "generic": 8, "pending": 10, "follow": 12, "switch": 6, "ambiguous": 12, "out": 12}}   # switch: 목적이 바뀌는 이어지는 질문 (12-01 추가)
# 자연어 질의 JSON 수정안 v2의 intent (시나리오 코드 → intent)
INTENT_NAME = {"HR_A_DIST": "skill_distribution", "HR_B_TRAINING": "training_targets", "HR_B_HIRING": "hiring_needs",
               "LEAD_A_SUPPORT": "short_term_support", "LEAD_B_REVIEW": "project_review", "LEAD_C_GROWTH": "growth_check",
               "PM_A_AVAILABLE": "available_staff", "PM_B_SIMILAR": "similar_experience", "GEN_SEARCH": "employee_search"}
# 표준값이 아니라 여러 ID로 풀리는 일반 표현 (수정안 v2: "금융" → 제1금융·제2금융, "개발자" → 직무)
GENERIC = {"gdomain": ("domainIds", {"금융": ["D07", "D08"], "제조": ["D02", "D04", "D05"]}),
           "gjob": ("jobIds", {"개발자": ["J05"], "아키텍트": ["J03"]})}
GENERIC_T = [
    "{gdomain} 프로젝트 경험 있는 {gjob} 찾아줘",
    "{gdomain} 쪽 {skill} 가능한 사람 있어?",
    "{skill} 가능한 {gjob} 찾아줘",
    "{gdomain} 프로젝트 경험 있는 {years}년 차 이상 {gjob} 찾아줘",
]
# 조건 키(생성기 안) → 수정안 v2 query 칸
FIELD = {"client": "clientIds", "project": "projectIds", "skill": "skillIds", "role": "roleIds", "role_history": "roleIds",
         "domain": "domainIds", "job": "jobIds", "skillset": "skillsetIds"}
CLARIFY_TEXT = {"purpose": "어떤 목적으로 찾으세요? (신규 투입, 교육 대상, 단기 지원, 비슷한 경험)",
                "target": "어떤 사람이나 프로젝트를 말씀하시는 건가요?"}
# 채팅에 어울리지 않는 표기: 프로젝트(사업 코드, 꼬리말, 단어 반복, 연도 앞붙이기로 연도가 두 번), 고객사(사업장·부서 꼬리말, 괄호)
CHAT_SKIP_RULES = {"PJ-CODE", "PJ-SUFFIX", "PJ-DUP-WORD", "PJ-YEAR-PREFIX", "CL-SITE", "CL-PAREN"}
# 고객사 미리 만든 변형(variant_seeds.yml, 정규화 시험용으로 일부러 비튼 것) 중 채팅에서 실제로 쓰는 한글 줄임말만 (사람이 고름).
# 나머지 seed(영문 약어 "NvrCorp", 섞음 "경기Gov", 지어낸 줄임말 "철시공")는 질문 평가셋에 쓰지 않는다
CHAT_CLIENT_SEEDS = {
    "C04": ["하이닉스"], "C13": ["카뱅"], "C14": ["국민연금"], "C15": ["건보공단", "건보"], "C16": ["심평원", "심사평가원"],
    "C17": ["도공", "도로공사"], "C18": ["철도공사"], "C19": ["토지주택공사"], "C24": ["주성엔지"], "C28": ["고영"],
    "C32": ["서울시"], "C33": ["부산시"], "C34": ["대전시"], "C36": ["제주자치도"], "C38": ["산인공", "산업인력공단"],
    "C39": ["안전보건공단"], "C40": ["장애인고용공단"], "C41": ["고용정보원"], "C42": ["장학재단"], "C43": ["교육학술정보원"],
    "C44": ["교육과정평가원"], "C45": ["연구재단"], "C46": ["환경공단"], "C47": ["환경산업기술원"], "C62": ["철도시설공단"],
    "C63": ["대구지하철건설본부"], "C64": ["한투증권", "한투"], "C71": ["테크엑스"], "C77": ["한전", "전력공사"],
}


# ---------------------------------------------------------------------------
# 조사·이름·기간
# ---------------------------------------------------------------------------

def _batchim(word: str) -> bool | None:
    c = word.rstrip()[-1:]
    if "가" <= c <= "힣":
        return (ord(c) - 0xAC00) % 28 != 0
    return None


def josa(word: str, pair: str) -> str:
    """{은}{이}{을}{랑}{로} → 받침에 맞춰. 한글이 아니면 받침 없음으로 본다 (Java는, SKT랑)."""
    b = _batchim(word)
    table = {"은": ("은", "는"), "이": ("이", "가"), "을": ("을", "를"), "랑": ("이랑", "랑"), "로": ("으로", "로")}
    yes, no = table[pair]
    if pair == "로" and word.rstrip()[-1:] and (ord(word.rstrip()[-1]) - 0xAC00) % 28 == 8:   # ㄹ 받침 → 로
        return no
    return yes if b else no


def make_names(ids: list[str], seed: int) -> dict[str, str]:
    """가상 프로필 ID → 가짜 한국 이름 (세트 안에서 겹치지 않게)."""
    rng, out, used = Random(seed), {}, set()
    for i in ids:
        while True:
            name = rng.choice(SURNAMES) + rng.choice(GIVEN) + rng.choice(GIVEN)
            if name not in used:
                used.add(name)
                out[i] = name
                break
    return out


def month_period(rng: Random) -> tuple[str, dict]:
    """'5월' → 질문 시각 이후 가장 가까운 그 달."""
    y, m = int(ASKED_AT[:4]), int(ASKED_AT[5:7])
    want = rng.choice([x for x in range(1, 13) if x != m])
    year = y if want > m else y + 1
    ym = f"{year}-{want:02d}"
    return f"{want}월", {"from": ym, "to": ym}


def next_month() -> dict:
    y, m = int(ASKED_AT[:4]), int(ASKED_AT[5:7])
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return {"from": f"{y}-{m:02d}", "to": f"{y}-{m:02d}"}


# ---------------------------------------------------------------------------
# 슬롯 채우기
# ---------------------------------------------------------------------------

class Filler:
    def __init__(self, rng: Random, names: dict[str, str], exclude: set[str] = frozenset(), ko_skill: float = 0.0):
        self.rng, self.ko_skill = rng, ko_skill
        self.std = _standard()
        rules = load_yaml("generator", "variant_rules.yml")
        seeds = load_yaml("generator", "variant_seeds.yml")
        self.v = Variants(rng, self.std, rules, seeds)
        self.std_by_id = {p["id"]: p for p in self.std["project"]}
        self.names = names
        self.pool = {
            "client": [c for c in self.std["client"] if c["id"] != "C80"],
            "project": [p for p in self.std["project"] if not p.get("is_internal")],
            "skill": self.std["skill"], "role": self.std["role"], "domain": self.std["domain"],
            "job": self.std["job"], "skillset": self.std["skillset"],
        }
        for sec in EXCLUDE_SECTIONS:                       # 다른 세트 질문에 나온 항목은 빼고 (처음 보는 이름)
            rest = [x for x in self.pool[sec] if x["id"] not in exclude]
            if len(rest) >= EXCLUDE_MIN:                   # 역할(23개)처럼 작은 목록은 빼면 남지 않아 그대로
                self.pool[sec] = rest

    def entity(self, slot: str) -> tuple[str, dict]:
        """표준 항목 하나 + 그 표기 (원문 표기 그대로이거나 변형). 정답이 ID가 아닌 변형은 쓰지 않는다."""
        sec = SLOT_SECTION[slot]
        if sec == "skill" and self.ko_skill and self.rng.random() < self.ko_skill:
            return self.ko_entity()
        rec = self.rng.choice(self.pool[sec])
        forms = [f for f in self.v.forms_for(sec, rec, (1, 4))
                 if f.gold == rec["id"] and not CHAT_SKIP_RULES & set(f.rules) and len(re.findall(r"\d+년", f.text)) <= 1
                 and not (sec == "client" and "SEED" in f.rules
                          and nfc(f.text) not in CHAT_CLIENT_SEEDS.get(rec["id"], []))
                 and not (sec == "project" and not self.only_project(f.text, rec["id"]))]
        form = self.rng.choice(forms) if forms else None
        text = nfc(form.text if form else rec["name"])
        return text, {"text": text, "type": sec, "ids": [rec["id"]], "rules": list(form.rules) if form else []}

    def ko_entity(self) -> tuple[str, dict]:
        """한글로 쓴 기술 이름 (자바스크립트 → JavaScript). 다른 세트에 안 나온 것 중에서, 없으면 전체에서."""
        ko = lambda rec: [f for f in self.v.forms_for("skill", rec, (1, 4)) if f.gold == rec["id"] and re.search("[가-힣]", f.text)]
        pool = [r for r in self.pool["skill"] if ko(r)] or [r for r in self.std["skill"] if ko(r)]
        rec = self.rng.choice(pool)
        form = self.rng.choice(ko(rec))
        text = nfc(form.text)
        return text, {"text": text, "type": "skill", "ids": [rec["id"]], "rules": list(form.rules) + ["KO"]}

    def only_project(self, text: str, pid: str) -> bool:
        """바꿔 쓴 프로젝트 이름의 낱말이 모두 들어 있는 표준 프로젝트가 정답 하나뿐인가.
        연도·차수·고객사를 뺀 이름("NEW ITO 사업 1차")은 2011년판·2016년판에 똑같이 맞아 정답을 정할 수 없다."""
        from preprocess import make_key
        if make_key(text) == make_key(self.std_by_id[pid]["name"]):
            return True                                   # 표준 이름 그대로는 그 프로젝트 (연도만 더 붙은 다른 프로젝트가 있어도)
        words = [make_key(w) for w in text.split() if make_key(w)]
        return all(p["id"] == pid for p in self.std["project"] if all(w in make_key(p["name"]) for w in words))

    def member(self) -> tuple[str, dict]:
        mid = self.rng.choice(sorted(self.names))
        return self.names[mid], {"text": self.names[mid], "type": "member", "ids": [mid], "rules": []}

    def fill(self, template: str) -> tuple[str, list[dict], dict]:
        """틀 → (문장, 연결 정답, 조건). {은}{이}{을}{랑}{로}는 바로 앞 슬롯 표기에 맞춘다."""
        linked, cond, out, prev = [], {}, template, ""
        for m in re.finditer(r"\{(\w+)\}", template):
            slot = m.group(1)
            if slot in ("은", "이", "을", "랑", "로"):
                out = out.replace(m.group(0), josa(prev, slot), 1)
                continue
            if slot == "month":
                text, period = month_period(self.rng)
                cond["period"] = period
            elif slot in GENERIC:
                key, table = GENERIC[slot]
                text = self.rng.choice(sorted(table))
                linked.append({"text": text, "type": key, "ids": table[text], "rules": ["GENERIC"]})
                cond.setdefault(key, []).extend(table[text])
            elif slot == "years":
                n = self.rng.choice([3, 5, 7, 10])
                text = str(n)
                cond["minCareerYears"] = n
            elif slot == "member":
                text, link = self.member()
                linked.append(link)
                cond.setdefault("member_name", []).append(text)     # 이름 → ID는 BE가 DB에서 (AI는 이름만 넘김)
            else:
                text, link = self.entity(slot)
                linked.append(link)
                cond.setdefault(SLOT_KEY.get(slot, slot), []).extend(link["ids"])
            out = out.replace(m.group(0), text, 1)
            prev = text
        return out, linked, cond


# ---------------------------------------------------------------------------
# 질문 만들기
# ---------------------------------------------------------------------------

@functools.lru_cache(maxsize=None)
def member_skill_ids() -> dict[str, list[str]]:
    """프로젝트 기술(S…) → 같은 이름의 보유기술(MS…). 이름 끝 Framework는 떼고 비교 (Spring Framework ↔ Spring)."""
    from preprocess import make_key
    key = lambda n: re.sub(r"frameworks?$", "", make_key(n))
    by_key = {}
    for m in _standard()["member_skill"]:
        by_key.setdefault(key(m["name"]), []).append(m["id"])
    return {sk["id"]: by_key[key(sk["name"])] for sk in _standard()["skill"] if key(sk["name"]) in by_key}


def to_query(intent_code: str, cond: dict) -> dict:
    """생성기 조건 → 수정안 v2 ① query (값이 있는 칸만)."""
    filters, target = {}, {}
    similar = cond.get("similar")
    for k, v in cond.items():
        if k in FIELD and not (similar and k == "project"):
            filters.setdefault(FIELD[k], [])
            filters[FIELD[k]] += [x for x in v if x not in filters[FIELD[k]]]
        elif k in ("domainIds", "jobIds"):                         # 일반 표현에서 바로 온 칸
            filters.setdefault(k, [])
            filters[k] += [x for x in v if x not in filters[k]]
    if "skillIds" in filters:
        ms = [m for s in filters["skillIds"] for m in member_skill_ids().get(s, [])]
        if ms:
            filters["memberSkillIds"] = ms
    if cond.get("period"):
        filters["availability" if cond.get("available") else "period"] = cond["period"]
    if cond.get("ended"):
        filters["projectStatus"] = "ended"
    if cond.get("minCareerYears"):
        filters["minCareerYears"], filters["careerScope"] = cond["minCareerYears"], "total"
    if cond.get("member_name"):
        target["employeeName"] = cond["member_name"][0]
    if similar and cond.get("project"):
        target["similarToProjectId"] = cond["project"][0]
    return {"intent": INTENT_NAME[intent_code] if intent_code else None, "filters": filters, "target": target,
            "limit": cond.get("top_n", 20)}


def _resolved(linked: list[dict]) -> list[dict]:
    """질문 속 표기 → 표준 ID (수정안 v2 resolved 모양). 사람은 이름만 (testMemberId는 가짜 DB 테스트용)."""
    out = []
    for x in linked:
        if x["type"] == "member":
            out.append({"text": x["text"], "field": "employeeName", "standardIds": [], "testMemberId": x["ids"][0]})
        else:
            out.append({"text": x["text"], "field": FIELD.get(x["type"], x["type"]), "standardIds": x["ids"]})
    return out


def _gold(branch, intent_code, cond, linked, clarify=None, reason=None) -> dict:
    """분기 → 응답 type. CLEAR·INTERPRET → query, AMBIGUOUS → clarify(+ 기대하는 pending), OUT_OF_SCOPE → notice."""
    g = {"branch": branch, "type": None, "query": None, "clarify": None, "notice": None, "resolved": _resolved(linked)}
    if branch in ("CLEAR", "INTERPRET"):
        g["type"], g["query"] = "query", to_query(intent_code, cond)
    elif branch == "AMBIGUOUS":
        q = to_query(None, cond)
        g["type"], g["clarify"] = "clarify", {"about": clarify, "pending": {"intent": None, "filters": q["filters"],
                                                                           "target": q["target"]}}
    else:
        g["type"], g["notice"] = "notice", {"reason": reason or "OUT_OF_SCOPE"}
    return g


def _q(role, scenario, q, linked, gold, tags, history=None, pending=None, cond=None) -> dict:
    return {"role": role, "scenario": scenario, "template": q, "history": history or [], "pending": pending,
            "tags": tags, "gold": gold, "_keep": _keep(q, linked), "_cond": cond or {}}


OUT_SCENARIOS = ("HR_B_HIRING",)   # 채용 필요 기술은 MVP에서 뺌 → 정답은 범위 밖 안내 (BE 요청, 2026-11-26)


def scenario_q(f: Filler, tpl) -> dict:
    intent, role, branch, text, flags = tpl
    q, linked, cond = f.fill(text)
    flags = dict(flags)
    if flags.pop("period", None) == "next":
        cond["period"] = next_month()
    cond.update(flags)
    tags = ["multi"] if _n_cond(cond) >= 3 else []
    if intent in OUT_SCENARIOS:
        branch = "OUT_OF_SCOPE"
    return _q(role, intent, q, linked, _gold(branch, intent, cond, linked), tags, cond=cond)


def generic_q(f: Filler, text: str) -> dict:
    q, linked, cond = f.fill(text)
    return _q(f.rng.choice(["HR", "팀장", "영업·PM"]), "GEN_SEARCH", q, linked,
              _gold("CLEAR", "GEN_SEARCH", cond, linked), ["generic"], cond=cond)


def _n_cond(cond: dict) -> int:
    """조건 개수: 표준 ID·이름 목록 + 기간 (플래그 제외)."""
    return sum(len(v) for v in cond.values() if isinstance(v, list)) + ("period" in cond)


def ambiguous_q(f: Filler, tpl) -> dict:
    text, clarify = tpl
    q, linked, cond = f.fill(text)
    return _q(f.rng.choice(["HR", "팀장", "영업·PM"]), None, q, linked, _gold("AMBIGUOUS", None, cond, linked, clarify), [])


def out_q(f: Filler, text: str, border: bool) -> dict:
    q, linked, _ = f.fill(text)
    return _q(f.rng.choice(["HR", "팀장", "영업·PM"]), None, q, linked, _gold("OUT_OF_SCOPE", None, {}, linked),
              ["borderline"] if border else [])


def pending_q(f: Filler, tpl) -> dict:
    """되물은 뒤 사용자 답. 정답 = 되물을 때 확정한 조건(pending) + 답의 조건 (stateless: BE가 pending을 실어 옴)."""
    base_text, clarify, answer, intent, branch, flags = tpl
    base, _, base_cond = f.fill(base_text)
    q, linked, cond = f.fill(answer)
    merged = json.loads(json.dumps(base_cond))
    for k, v in cond.items():
        merged[k] = merged.get(k, []) + v if isinstance(v, list) else v
    flags = dict(flags)
    if flags.pop("period", None) == "next":
        merged["period"] = next_month()
    merged.update(flags)
    bq = to_query(None, base_cond)
    history = [{"role": "user", "text": base}, {"role": "assistant", "text": CLARIFY_TEXT[clarify]}]
    pending = {"intent": None, "filters": bq["filters"], "target": bq["target"], "clarify": clarify, "clarifyCount": 1}
    return _q(ROLE_OF[intent], intent, q, linked, _gold(branch, intent, merged, linked), ["pending"],
              history=history, pending=pending, cond=merged)


def follow_q(f: Filler, base_tpl, follow_tpl) -> dict:
    """이어지는 질문. 앞 턴 assistant에 그때 쓴 query가 실려 오고(수정안 v2 ④), 정답 = 앞 조건 + 새 조건."""
    base = scenario_q(f, base_tpl)
    text, key = follow_tpl
    q, linked, _ = f.fill(text)
    cond = json.loads(json.dumps(base["_cond"]))
    cond.setdefault(key, []).extend(i for x in linked for i in x["ids"])
    prev = base["gold"]["query"]
    history = [{"role": "user", "text": base["template"]},
               {"role": "assistant", "text": "조건에 맞는 사람을 찾았어요.",
                "query": {"intent": prev["intent"], "filters": prev["filters"], "target": prev["target"]}}]
    return _q(base["role"], base["scenario"], q, linked, _gold("CLEAR", base["scenario"], cond, linked), ["follow"],
              history=history, cond=cond)


def switch_q(f: Filler, base_tpl, switch_tpl) -> dict:
    """이어지는 질문인데 목적이 바뀜 ("그 사람들 기술 분포는?"). 정답 = 앞 조건 + 새 조건, intent는 바뀐 시나리오."""
    base = scenario_q(f, base_tpl)
    text, scenario, flags = switch_tpl
    q, linked, new = f.fill(text)
    cond = json.loads(json.dumps(base["_cond"]))
    for k, v in new.items():
        cond[k] = cond.get(k, []) + v if isinstance(v, list) else v
    cond.update(flags)
    prev = base["gold"]["query"]
    history = [{"role": "user", "text": base["template"]},
               {"role": "assistant", "text": "조건에 맞는 사람을 찾았어요.",
                "query": {"intent": prev["intent"], "filters": prev["filters"], "target": prev["target"]}}]
    return _q(ROLE_OF[scenario], scenario, q, linked, _gold("CLEAR", scenario, cond, linked), ["switch"],
              history=history, cond=cond)


def _keep(q: str, linked: list[dict]) -> list[str]:
    """LLM이 바꾸면 안 되는 표기: 연결 표기 + 기간 표현."""
    keep = [x["text"] for x in linked]
    keep += re.findall(r"\d{1,2}월|다음 달|상위 10명|\d+년 차", q)
    return keep


def build(set_name: str) -> tuple[list[dict], dict[str, str]]:
    count, seed, profiles, name_seed = SETS[set_name]
    ids = sorted(os.path.basename(p)[:-3] for p in glob.glob(profiles))
    if not ids:
        raise SystemExit(f"프로필이 없음: {profiles}")
    names = make_names(ids, name_seed)
    rng = Random(seed)
    tp = templates(set_name)
    f = Filler(rng, names, frozenset().union(*(set_ids(x) for x in EXCLUDE_FROM.get(set_name, ()))), KO_SKILL.get(set_name, 0.0))
    mix = MIX[set_name]
    qs = []
    intents = list(dict.fromkeys(t[0] for t in tp["scenario"]))
    per = mix["scenario"] // len(intents)                    # 시나리오마다 같은 개수, 그 안에서 틀을 돌린다
    for intent in intents:
        tpls = [t for t in tp["scenario"] if t[0] == intent]
        qs += [scenario_q(f, tpls[i % len(tpls)]) for i in range(per)]
    for i in range(mix["generic"]):
        qs.append(generic_q(f, tp["generic"][i % len(tp["generic"])]))
    for i in range(mix["pending"]):
        qs.append(pending_q(f, tp["pending"][i % len(tp["pending"])]))
    for i in range(mix["ambiguous"]):
        qs.append(ambiguous_q(f, tp["ambiguous"][i % len(tp["ambiguous"])]))
    for i in range(mix["out"]):                              # 쉬운 것과 경계를 번갈아
        border = i % 2 == 1
        pool = tp["out_border"] if border else tp["out"]
        qs.append(out_q(f, pool[(i // 2) % len(pool)], border))
    for i in range(mix["follow"]):
        qs.append(follow_q(f, tp["follow_base"][i % len(tp["follow_base"])], tp["follow"][i % len(tp["follow"])]))
    for i in range(mix.get("switch", 0)):
        qs.append(switch_q(f, tp["follow_base"][i % len(tp["follow_base"])], tp["switch"][i % len(tp["switch"])]))
    rng.shuffle(qs)
    prefix = {"dev": "QD", "test": "QT", "val": "QV", "dev2": "QE", "dev3": "QF"}[set_name]
    for n, q in enumerate(qs, 1):
        q["id"] = f"{prefix}{n:03d}"
    return qs, names


# ---------------------------------------------------------------------------
# 검증용 문장 뼈대 (LLM이 새로 씀, 개발용 틀은 보여 주지 않음)
#   조건 명세(시나리오·빈칸·뜻)는 코드가 정하고 LLM은 문장만. 검사를 통과한 문장만 generator/<세트>_templates.yml에 저장
#   검증용(val)과 개발용2(dev2) 둘 다 이 방식. 서로·개발용 틀과 같은 문장은 버린다
#   python generator/questions.py --make-val-templates   →  python generator/questions.py --set val
# ---------------------------------------------------------------------------

NEW_SETS = ("val", "dev2", "test", "dev3")                 # LLM이 뼈대를 새로 쓰는 세트
# 이 세트들 질문에 나온 항목은 빼고 채운다 (검증용 이름을 개발용2로 외우지 않게, 시험용은 모두 처음 보는 이름)
EXCLUDE_FROM = {"val": ("dev",), "dev2": ("val",), "test": ("dev", "dev2", "val", "dev3"), "dev3": ("dev", "dev2", "val")}
EXCLUDE_MIN = 5                                    # 빼고 남는 항목이 이보다 적은 칸은 빼지 않는다
SET_NOTE = {"val": "", "dev3": "\n(이번 묶음 이름: dev3. 흔한 표현만 반복하지 말고 다양한 문장 구조를 쓴다)", "dev2": "\n(이번 묶음 이름: dev2. 흔한 표현만 반복하지 말고 다양한 문장 구조를 쓴다)",
            "test": "\n(이번은 다섯 번째 시험용 묶음이다. 흔한 표현만 반복하지 말고 다양한 문장 구조를 쓴다. 답의 키는 명세키 그대로)"}
EXCLUDE_SECTIONS = ("client", "project", "skill", "role")   # 검증용에서 개발용 항목을 빼는 칸 (도메인·직무·스킬셋은 항목이 적어 그대로)
VAL_SKIP = ("HR_B_TRAINING", "HR_B_HIRING")   # 검증용에서 뺀 시나리오 (교육·채용은 지금 범위 밖)
VAL_PER_SPEC = 3                   # 명세마다 쓰는 문장 수 (LLM에는 VAL_ASK개를 받아 검사 통과한 것 중)
VAL_ASK = 8
JOSA_SLOTS = ("은", "이", "을", "랑", "로")
SLOT_DESC = {"skill": "기술·언어·도구 이름", "client": "고객사(회사) 이름", "project": "프로젝트 이름",
             "role": "프로젝트에서 맡는 역할 (PM, DBA 같은)", "role_h": "그 사람이 예전에 맡아 본 프로젝트 역할",
             "domain": "산업 도메인 (통신, 금융 같은)", "job": "직무 이름. 바로 뒤에 반드시 '직무'를 쓴다",
             "skillset": "스킬셋 이름. 바로 뒤에 반드시 '스킬셋'을 쓴다", "member": "구성원 이름",
             "month": "'5월' 같은 달 (그때부터 투입·지원). '다음 달'이나 실제 달 이름으로 바꿔 쓰지 말고 {month} 그대로", "gdomain": "'금융'·'제조' 같은 넓은 산업 표현",
             "gjob": "'개발자'·'아키텍트' 같은 직군. 앞에 꾸밈말을 붙이지 않는다",
             "years": "숫자. 바로 뒤에 반드시 '년 차 이상'을 쓴다"}
SCENARIO_DESC = {"HR_A_DIST": "HR 담당자가 전사나 특정 조직 인력의 기술 구성·분포나 인원 수를 묻는다",
                 "HR_B_TRAINING": "HR 담당자가 교육이 필요하거나 시급한 사람을 찾는다",
                 "HR_B_HIRING": "HR 담당자가 채용이 필요한 기술, 인력이 부족한 기술을 묻는다",
                 "LEAD_A_SUPPORT": "팀장이 자기 팀원 중 단기로 다른 곳에 지원 보낼 수 있는 사람을 찾는다",
                 "LEAD_B_REVIEW": "팀장이 끝난 프로젝트에서 팀원들이 쓴 기술·역할을 점검한다",
                 "LEAD_C_GROWTH": "팀장이 특정 팀원이 평균이나 연차 대비 얼마나 잘하는지, 정체됐는지 본다",
                 "PM_A_AVAILABLE": "영업·PM이 신규 프로젝트에 특정 시점부터 투입할 수 있는 인력을 찾는다",
                 "PM_B_SIMILAR": "영업·PM이 특정 프로젝트와 비슷한 경험, 또는 특정 고객사 프로젝트 경험이 있는 사람을 찾는다",
                 "GEN_SEARCH": "조건(도메인·기술·직군·연차)에 맞는 사람을 찾는다"}
ENDED_WORDS = re.compile(r"끝난|끝나|끝났|종료|마친|마무리|완료")
PURPOSE_WORDS = re.compile(r"투입|교육|지원|비슷|채용|분포|성장|평균|끝난|종료")


def _slots(text: str) -> list[str]:
    return sorted(x for x in re.findall(r"\{(\w+)\}", text) if x not in JOSA_SLOTS)


def _meaning(flags: dict, intent: str | None) -> list[str]:
    out = []
    if flags.get("period") == "next":
        out.append("'다음 달'이라는 말을 그대로 넣는다 (그때 투입·지원 가능해야 한다는 뜻)")
    elif flags.get("available"):
        out.append("{month}부터(또는 {month}에) 투입·지원 가능해야 한다는 뜻")
    if flags.get("ended"):
        out.append("그 프로젝트가 끝났다는 뜻을 넣는다 ('끝난', '종료된', '마친' 등)")
    if flags.get("similar"):
        out.append("그 프로젝트와 '비슷한' 경험을 찾는다 ('비슷'을 넣는다)")
    if flags.get("top_n"):
        out.append(f"'{flags['top_n']}명'을 그대로 넣는다")
    return out


FIX_JOSA = [(r"\}(은|는)(?![가-힣])", "}{은}"), (r"\}(이|가)(?![가-힣])", "}{이}"), (r"\}(을|를)(?![가-힣])", "}{을}"),
            (r"\}(으로|로)(?![가-힣])", "}{로}"), (r"\}(이랑|랑)(?![가-힣])", "}{랑}"),
            (r"\}(과|와)(?=\s*비슷)", "}{랑}")]              # "{project}과 비슷한" → 받침 자리가 있는 {랑}


def fix_josa(text: str) -> str:
    """빈칸 바로 뒤에 직접 쓴 조사 → 받침에 맞추는 자리 ({member}는 → {member}{은})."""
    for pat, rep in FIX_JOSA:
        text = re.sub(pat, rep, text)
    return text


def fit(text: str, slots: list[str]) -> str:
    """LLM이 자주 어기는 빈칸 규칙을 고친다: {month} 대신 쓴 '다음 달', '직무'·'스킬셋'이 빠진 {job}·{skillset}."""
    if "month" in slots and "{month}" not in text:
        text = re.sub(r"다음\s*달", "{month}", text, count=1)
    for slot, words in (("gjob", "개발자|아키텍트"), ("gdomain", "금융|제조")):   # 일반 표현 빈칸 자리에 실제 값을 쓴 것
        if slot in slots and "{" + slot + "}" not in text:
            text = re.sub(words, "{" + slot + "}", text, count=1)
    for slot, word in (("job", "직무"), ("skillset", "스킬셋")):
        if slot in slots and not re.search(r"\{" + slot + r"\}\s*" + word, text):
            text = text.replace("{" + slot + "}", "{" + slot + "} " + word, 1)
    return text


OFF_TOPIC = re.compile(r"번호|연락처|주소|연봉|급여|인사평가|승진|퇴사|휴가")
EXPERIENCE = re.compile(r"경험|해본|써본|일해본|일했던|참여|했던|해 본|써 본")


def _ok(text: str, slots: list[str], flags: dict, dev: set[str], intent: str | None = None) -> bool:
    """빈칸이 정확히 들어갔고, 뜻에 필요한 낱말이 있고, 정답과 다르게 읽힐 낱말이 없고, 개발용 틀과 다른지.
    - 받침에 따라 바뀌는 조사를 빈칸 바로 뒤에 직접 쓰지 않음 ('와/과'는 자리가 없어 버림)
    - 시점 빈칸이 있으면 '다음 달'을 또 쓰지 않음 (시점 두 개)
    - 빈칸에 없는 '스킬셋'·'직무' 표시를 쓰지 않음 (다른 칸으로 읽힘), 범위 밖 낱말(연락처·연봉 등) 없음
    - 고객사 빈칸은 경험 조건이라 경험을 뜻하는 말이 있어야 함 (끝난 프로젝트 점검 제외)"""
    if _slots(text) != sorted(slots) or text in dev:
        return False
    if re.search(r"\}(은|는|이|가|을|를|으로|로|랑|이랑)(?![가-힣])", text) or re.search(r"\}(과|와)", text):
        return False
    if "month" in slots and re.search(r"다음\s*달", text):
        return False
    if ("스킬셋" in text and "skillset" not in slots) or ("직무" in text and "job" not in slots) or OFF_TOPIC.search(text):
        return False
    if "client" in slots and intent != "LEAD_B_REVIEW" and not EXPERIENCE.search(text):
        return False
    need = [("job", r"\{job\}\s*직무"), ("skillset", r"\{skillset\}\s*스킬셋"), ("years", r"\{years\}\s*년 차 이상")]
    if any(s in slots and not re.search(p, text) for s, p in need):
        return False
    if flags.get("period") == "next" and "다음 달" not in text:
        return False
    if flags.get("ended") and not ENDED_WORDS.search(text):
        return False
    if flags.get("similar") and "비슷" not in text:
        return False
    if flags.get("top_n") and f"{flags['top_n']}명" not in text:
        return False
    return True


def _ask_llm(task: str, specs: dict[str, str], n: int, note: str = "") -> dict[str, list[str]]:
    prompt = (task + note + f"\n\n공통 규칙:\n- 명세마다 서로 다른 문장 구조로 {n}개. 명세의 상황(목적)이 문장에 드러나야 한다. 실제 사내 메신저에 치듯 자연스럽게, 반말·존댓말·짧은 말투를 섞는다\n"
              "- '꼭 넣을 빈칸'은 모두 {skill}처럼 중괄호 표기 그대로 한 번씩 쓰고, 명세에 없는 빈칸은 쓰지 않는다. 빈칸 자리에 실제 값을 쓰지 않는다\n"
              "- {job} 뒤에는 '직무', {skillset} 뒤에는 '스킬셋'을 바로 붙인다\n"
              "- 빈칸 바로 뒤 조사 중 받침에 따라 바뀌는 것은 {은}{이}{을}{랑}{로}로 쓴다 (예: {role}{로} 참여, {member}{은}). "
              "'에', '에서', '부터', '도', '의'는 그냥 써도 된다\n"
              "- 명세에 없는 조건(기간, 인원 수, 기술, 회사 등)을 더하지 않는다\n\n빈칸 뜻:\n"
              + "\n".join(f"- {{{k}}}: {v}" for k, v in SLOT_DESC.items())
              + "\n\n명세:\n" + "\n".join(f"{k}: {v}" for k, v in specs.items())
              + '\n\n답은 JSON 객체 하나: {"명세키": ["문장1", ...], ...}')
    ans = llm_json(prompt) or {}
    if not set(specs) & set(ans) and len(ans) == 1 and isinstance(next(iter(ans.values())), dict):
        ans = next(iter(ans.values()))               # 답을 다른 키 하나로 감싸 온 경우 ({"test-4": {...}})
    return {k: [fix_josa(nfc(x.strip())) for x in ans.get(k, []) if isinstance(x, str)] for k in specs}


def _texts(tp: dict) -> set[str]:
    """틀 묶음의 문장 전부 (같은 문장 거르기용)."""
    return ({t[3] for t in tp["scenario"]} | set(tp["generic"]) | {a for a, _ in tp["ambiguous"]} | set(tp["out"])
            | set(tp["out_border"]) | {a for a, _ in tp["follow"]} | {p[2] for p in tp["pending"]}
            | {w[0] for w in tp.get("switch", [])})


def make_templates(set_name: str) -> dict:
    """개발용 틀과 같은 조건 명세로, LLM이 새 문장을 쓴다. 검사를 통과하고 다른 세트에 없는 것만."""
    dev = _texts(templates("dev")) | {x for o in NEW_SETS if os.path.exists(_tpl_path(o)) for x in _texts(templates(o))}   # 자기 세트 예전 뼈대와도 다르게
    note, out = SET_NOTE[set_name], {}
    _ask = lambda task, specs, n: _ask_llm(task, specs, n, note)

    specs = {f"s{i}": (t, _slots(t[3])) for i, t in enumerate(T)}
    desc = {k: f"상황: {SCENARIO_DESC[t[0]]}. 꼭 넣을 빈칸: {' '.join('{' + s + '}' for s in sl) or '없음'}"
               + "".join(f". {m}" for m in _meaning(t[4], t[0])) for k, (t, sl) in specs.items()}
    ans = _ask("회사 인력·프로젝트 검색 챗봇에 사용자가 입력할 질문의 틀을 쓴다.", desc, VAL_ASK)
    good = {k: [y for x in ans[k] if _ok(y := fit(x, sl), sl, t[4], dev, t[0])][:VAL_PER_SPEC] for k, (t, sl) in specs.items()}
    out["scenario"] = [[t[0], t[1], t[2], x, t[4], k] for k, (t, _) in specs.items() for x in good[k]]   # 마지막 칸: 명세 키
    out["follow_base_specs"] = [k for k, (t, _) in specs.items() if T.index(t) < 23 and t[0] in ("PM_A_AVAILABLE", "LEAD_A_SUPPORT", "HR_B_TRAINING")]

    g = {f"g{i}": (x, _slots(x)) for i, x in enumerate(GENERIC_T)}
    ans = _ask("회사 인력 검색 챗봇에 사용자가 조건으로 사람을 찾는 질문의 틀을 쓴다.",
                   {k: f"상황: {SCENARIO_DESC['GEN_SEARCH']}. 꼭 넣을 빈칸: {' '.join('{' + s + '}' for s in sl)}" for k, (x, sl) in g.items()},
                   VAL_ASK if set_name == "test" else VAL_PER_SPEC)          # 시험용부터 후보를 늘림 (검증용·개발용2 뼈대는 그대로 두려고)
    out["generic"] = []
    for k, (_, sl) in g.items():
        out["generic"] += [y for y in (fit(x, sl) for x in ans[k]) if _ok(y, sl, {}, dev)][:VAL_PER_SPEC]

    a = {f"a{i}": (c, _slots(x)) for i, (x, c) in enumerate(AMBIGUOUS)}
    what = {"purpose": "조건이나 사람 이름만 말하고 무엇을 하려는지(투입·교육·지원·채용·비슷한 경험·성장 확인) 목적이 드러나지 않는 막연한 질문",
            "target": "'그 사람', '그 프로젝트', '아까 그'처럼 가리키기만 하고 이름은 없는 질문"}
    ans = _ask("챗봇이 되물어야 하는 모호한 질문의 틀을 쓴다.",
                   {k: f"{what[c]}. 꼭 넣을 빈칸: {' '.join('{' + s + '}' for s in sl) or '없음'}" for k, (c, sl) in a.items()}, 2)
    out["ambiguous"] = [[x, c] for k, (c, sl) in a.items() for x in ans[k]
                        if _ok(x, sl, {}, dev) and not (c == "purpose" and PURPOSE_WORDS.search(x))]

    ans = _ask("회사 인력·역량 검색 챗봇의 범위 밖 질문을 쓴다. 빈칸은 {member}만 쓸 수 있다 (쓰지 않아도 된다).",
                   {"out": "업무와 상관없는 잡담·생활 질문, 사내 행정 절차(휴가 신청, 비품, 회의실 등) 질문",
                    "border": "인사·인력 이야기처럼 보이지만 역량·경력·프로젝트 정보가 아닌 질문: 급여·연봉, 인사평가 점수·등급, 승진, "
                              "퇴사, 근태·휴가·병가, 개인 연락처·주소, 회사 밖 사람"}, 16 if set_name == "test" else 8)
    for k in ("out", "border"):                    # 시험용은 후보를 늘림 (흔한 범위 밖 문장은 예전 세트와 겹쳐 다 빠짐)
        out["out" if k == "out" else "out_border"] = [x for x in ans[k] if set(_slots(x)) <= {"member"} and x not in dev][:8]

    fo = {f"f{i}": (key, _slots(x)) for i, (x, key) in enumerate(FOLLOW)}
    ans = _ask("앞서 사람을 찾은 뒤, 그 결과에서 조건 하나를 더해 좁히는 짧은 이어지는 질문의 틀을 쓴다 ('그중에', '여기서' 등).",
                   {k: f"더할 조건: {' '.join('{' + s + '}' for s in sl)}" for k, (key, sl) in fo.items()}, 2)
    out["follow"] = [[x, key] for k, (key, sl) in fo.items() for x in ans[k] if _ok(x, sl, {}, dev)]

    sw = {f"w{i}": w for i, w in enumerate(SWITCH)}
    ans = _ask("앞서 조건으로 사람을 찾은 뒤, 그 사람들을 두고 이번에는 다른 목적으로 묻는 짧은 이어지는 질문의 틀을 쓴다 "
               "('그중에', '그 사람들', '여기서' 등으로 앞 결과를 가리킨다).",
               {k: f"바뀐 목적: {SCENARIO_DESC[w[1]]}. 꼭 넣을 빈칸: {' '.join('{' + s + '}' for s in _slots(w[0])) or '없음'}"
                   + "".join(f". {m}" for m in _meaning(w[2], w[1])) for k, w in sw.items()}, 6)
    out["switch"] = []
    for k, w in sw.items():                        # 바뀐 목적마다 4개까지 (분포는 분포·구성·인원을 뜻하는 말이 있어야)
        out["switch"] += [[y, w[1], w[2]] for x in ans[k] if _ok(y := fit(x, _slots(w[0])), _slots(w[0]), w[2], dev, w[1])
                          and (w[1] != "HR_A_DIST" or re.search(r"분포|구성|몇 명|인원", y))][:4]

    pe = {f"p{i}": p for i, p in enumerate(PENDING)}
    purpose = {"PM_A_AVAILABLE": "신규 프로젝트 투입용", "HR_B_TRAINING": "교육 대상을 찾는 것", "LEAD_A_SUPPORT": "단기 지원 보낼 사람",
               "PM_B_SIMILAR": "그 프로젝트와 비슷한 경험", "LEAD_C_GROWTH": "평균 대비 성장 정도 확인"}
    ans = _ask("챗봇이 '어떤 목적으로 찾으세요?'라고 되물었을 때 사용자가 하는 짧은 답의 틀을 쓴다.",
                   {k: f"답의 목적: {purpose[p[3]]}. 꼭 넣을 빈칸: {' '.join('{' + s + '}' for s in _slots(p[2])) or '없음'}"
                       + "".join(f". {m}" for m in _meaning(p[5], p[3])) for k, p in pe.items()}, 2)
    out["pending"] = [[p[0], p[1], y, p[3], p[4], p[5]] for k, p in pe.items() for x in ans[k]
                      if _ok(y := fit(x, _slots(p[2])), _slots(p[2]), p[5], dev)]
    return out


class _OneLine(yaml.SafeDumper):
    def ignore_aliases(self, data):                       # 같은 값도 &id001 같은 참조 없이 그대로
        return True


def _tpl_path(set_name: str) -> str:
    return os.path.join(HERE, f"{set_name}_templates.yml")


def templates(set_name: str) -> dict:
    """세트별 질문 틀. 개발용·시험용은 코드의 틀, 검증용·개발용2는 <세트>_templates.yml (LLM이 새로 쓴 뼈대)."""
    if set_name not in NEW_SETS:
        return {"scenario": T, "generic": GENERIC_T, "pending": PENDING, "ambiguous": AMBIGUOUS, "out": OUT_OF_SCOPE,
                "out_border": OUT_BORDER, "follow": FOLLOW, "follow_base": FOLLOW_BASE, "switch": SWITCH}
    if not os.path.exists(_tpl_path(set_name)):
        raise SystemExit(f"{set_name} 뼈대가 없습니다: python generator/questions.py --make-templates {set_name}")
    v = load_yaml("generator", f"{set_name}_templates.yml")
    spec = [x[5] for x in v["scenario"]] if "scenario_spec" not in v else v["scenario_spec"]   # 새 형식은 문장마다 명세 키
    sc = [tuple(x[:5]) for x in v["scenario"] if x[0] not in VAL_SKIP]
    base = [tuple(x[:5]) for x, k in zip(v["scenario"], spec) if k in v["follow_base_specs"] and x[0] not in VAL_SKIP]
    return {"scenario": sc, "generic": v["generic"], "pending": [tuple(x) for x in v["pending"] if x[3] not in VAL_SKIP],
            "ambiguous": [tuple(x) for x in v["ambiguous"]], "out": v["out"], "out_border": v["out_border"],
            "follow": [tuple(x) for x in v["follow"]], "follow_base": base,
            "switch": [(x[0], x[1], x[2]) for x in v.get("switch", [])]}


@functools.lru_cache(maxsize=None)
def set_ids(set_name: str) -> frozenset[str]:
    """그 세트 질문(정답·이전 대화 조건)에 나온 표준 ID."""
    ids = set()
    for line in open(os.path.join(ROOT, "data", "questions", f"{set_name}.jsonl"), encoding="utf-8"):
        r = json.loads(line)
        ids |= {i for x in r["gold"]["resolved"] for i in x["standardIds"]}
        for t in r.get("history") or []:
            ids |= {i for v in ((t.get("query") or {}).get("filters") or {}).values() if isinstance(v, list) for i in v}
    return frozenset(ids)


# ---------------------------------------------------------------------------
# LLM 말투 변형
# ---------------------------------------------------------------------------

LLM_GUIDE = """너는 회사 인사·프로젝트 관리 챗봇에 사람들이 입력할 질문을 다양한 말투로 바꿔 쓴다.
규칙:
- 뜻, 조건, 대상은 그대로 두고 말투만 바꾼다 (반말·존댓말·짧은 메모체·업무 메신저 말투를 골고루)
- "지킬 표기"에 적힌 문자열은 한 글자도 바꾸지 말고 그대로 넣는다 (띄어쓰기·대소문자·오타 포함)
- 새로운 조건(기간, 인원 수, 기술, 회사 등)을 더하지 않는다
- 질문 하나당 한 문장 또는 두 문장
답은 JSON 객체 하나: {"q1": "바꾼 질문", "q2": "..."}
"""
LLM_CHUNK = 20
# 정답 조건이 되는 말: 말투를 바꾸며 빠지거나 생기면 바꾼 문장을 버린다 ("끝난"이 빠져 정답의 projectStatus만 남는 문제)
MEANING_WORDS = [ENDED_WORDS] + [re.compile(p) for p in (r"비슷", r"\d+\s*명", r"다음\s*달", r"년\s*차\s*이상", r"직무", r"스킬셋")]


def paraphrase(qs: list[dict], use_llm: bool) -> None:
    """LLM 말투 변형. 지킬 표기나 조건 말(MEANING_WORDS)이 빠지거나 너무 길어지면 틀 문장 그대로."""
    for q in qs:
        q["question"], q["llm"] = q["template"], False
    if not use_llm:
        return
    for start in range(0, len(qs), LLM_CHUNK):
        part = qs[start:start + LLM_CHUNK]
        lines = [f'q{i + 1}: {q["template"]}\n  지킬 표기: {json.dumps(q["_keep"], ensure_ascii=False)}'
                 for i, q in enumerate(part)]
        ans = llm_json(LLM_GUIDE + "\n질문:\n" + "\n".join(lines)) or {}
        for i, q in enumerate(part):
            new = ans.get(f"q{i + 1}")
            if isinstance(new, str) and all(k in new for k in q["_keep"]) and len(new) <= 2.5 * len(q["template"]) + 20 \
                    and all(bool(w.search(new)) == bool(w.search(q["template"])) for w in MEANING_WORDS):
                q["question"], q["llm"] = nfc(new.strip()), True


# ---------------------------------------------------------------------------
# 확인·저장
# ---------------------------------------------------------------------------

def check(qs: list[dict], std: dict) -> list[str]:
    """분기 ↔ 응답 type, 연결 표기가 질문에 그대로 있는지, 정답 ID가 standard에 있는지."""
    ids = {x["id"] for sec in list(SLOT_SECTION.values()) + ["member_skill"] for x in std[sec]}
    want = {"CLEAR": "query", "INTERPRET": "query", "AMBIGUOUS": "clarify", "OUT_OF_SCOPE": "notice"}
    problems = []
    for q in qs:
        g = q["gold"]
        if want.get(g["branch"]) != g["type"]:
            problems.append(f"{q['id']}: 분기 {g['branch']} ↔ type {g['type']}")
        for x in g["resolved"]:
            if x["text"] not in q["question"]:
                problems.append(f"{q['id']}: 표기 '{x['text']}'가 질문에 없음")
            problems += [f"{q['id']}: 없는 ID {i}" for i in x["standardIds"] if i not in ids]
        filters = (g["query"] or {}).get("filters") or ((g["clarify"] or {}).get("pending") or {}).get("filters") or {}
        for k, v in filters.items():
            if isinstance(v, list):
                problems += [f"{q['id']}: {k} 없는 ID {i}" for i in v if i not in ids]
    return problems


def main() -> None:
    ap = argparse.ArgumentParser(description="챗봇 질문 평가셋 생성")
    ap.add_argument("--set", choices=list(SETS), default="dev")
    ap.add_argument("--out", help="기본: data/questions/<set>.jsonl")
    ap.add_argument("--no-llm", action="store_true", help="LLM 말투 변형 없이 틀 문장 그대로")
    ap.add_argument("--make-templates", choices=NEW_SETS, help="그 세트의 문장 뼈대를 LLM으로 새로 써서 generator/<세트>_templates.yml에")
    args = ap.parse_args()
    if args.make_templates:
        v = make_templates(args.make_templates)
        with open(_tpl_path(args.make_templates), "w", encoding="utf-8") as f:
            f.write(f"# {args.make_templates} 질문 뼈대: LLM이 새로 쓰고 코드가 검사한 것 (개발용 틀은 보여 주지 않음). "
                    f"python generator/questions.py --make-templates {args.make_templates}\n")
            f.write("# 검토: 뜻이 명세(시나리오·빈칸·끝난/비슷한/시점 같은 조건)와 다른 문장은 그 줄을 지운다. 고쳐 쓰지 않는다.\n")
            for key, items in v.items():                     # 항목 하나가 한 줄 (사람이 줄 단위로 지우기 쉽게, 참조 표시 없이)
                f.write(f"{key}:\n")
                for x in items:
                    one = yaml.dump([x], Dumper=_OneLine, allow_unicode=True, default_flow_style=True, width=10**6).strip()
                    f.write("- " + one[1:-1] + "\n")            # [x]로 감싸 한 줄로 쓰고 바깥 괄호만 뗌 (문자열 끝 '...' 방지)
        print("뼈대 →", _tpl_path(args.make_templates), {k: len(x) for k, x in v.items()})
        return

    qs, names = build(args.set)
    use_llm = not args.no_llm and bool(env("GENERATOR_LLM_API_KEY"))
    paraphrase(qs, use_llm)
    problems = check(qs, _standard())
    if problems:
        raise SystemExit("평가셋 검사 실패:\n" + "\n".join(problems[:20]))

    out = args.out or os.path.join(ROOT, "data", "questions", f"{args.set}.jsonl")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    keys = ("id", "role", "scenario", "question", "template", "llm", "history", "pending", "tags", "gold")
    with open(out, "w", encoding="utf-8") as f:
        for q in qs:
            f.write(json.dumps({k: q[k] for k in keys} | {"asked_at": ASKED_AT}, ensure_ascii=False) + "\n")
    with open(os.path.join(os.path.dirname(out), f"names_{args.set}.yml"), "w", encoding="utf-8") as f:
        f.write("# 가상 프로필 ID → 가짜 이름 (질문 평가셋 전용, 실제 사람 아님)\n")
        yaml.safe_dump(names, f, allow_unicode=True, sort_keys=True)

    by = lambda k: dict(sorted(__import__("collections").Counter(k(q) for q in qs).items(), key=str))
    print(f"{args.set} {len(qs)}개 → {out}")
    print("  분기:", by(lambda q: q["gold"]["branch"]))
    print("  시나리오:", by(lambda q: q["scenario"]))
    print("  묶음:", by(lambda q: ",".join(q["tags"]) or "기본"))
    print(f"  LLM 말투 변형: {sum(q['llm'] for q in qs)}/{len(qs)} ({'LLM ' + str(env('GENERATOR_LLM_MODEL')) if use_llm else '끔'})")


if __name__ == "__main__":
    main()
