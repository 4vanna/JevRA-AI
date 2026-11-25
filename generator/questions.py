"""챗봇 질문 평가셋 생성: 시나리오 틀 + 코드 정답 + LLM 말투 변형

    python generator/questions.py                                   # 개발용 150개 → data/questions/dev.jsonl
    python generator/questions.py --set test                        # 시험용 70개 → data/questions/test.jsonl (열지 않음)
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
    "test": (70, 20261126, os.path.join(ROOT, "data", "test", "profiles", "*.md"), 22),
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
       "test": {"scenario": 48, "generic": 4, "pending": 5, "follow": 5, "ambiguous": 4, "out": 4}}      # 시나리오 8개 × 6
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
# 채팅에 어울리지 않는 프로젝트 표기 (사업 코드, 꼬리말, 단어 반복, 연도 앞붙이기로 연도가 두 번)
CHAT_SKIP_RULES = {"PJ-CODE", "PJ-SUFFIX", "PJ-DUP-WORD", "PJ-YEAR-PREFIX"}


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
    def __init__(self, rng: Random, names: dict[str, str]):
        self.rng = rng
        self.std = _standard()
        rules = load_yaml("generator", "variant_rules.yml")
        seeds = load_yaml("generator", "variant_seeds.yml")
        self.v = Variants(rng, self.std, rules, seeds)
        self.names = names
        self.pool = {
            "client": [c for c in self.std["client"] if c["id"] != "C80"],
            "project": [p for p in self.std["project"] if not p.get("is_internal")],
            "skill": self.std["skill"], "role": self.std["role"], "domain": self.std["domain"],
            "job": self.std["job"], "skillset": self.std["skillset"],
        }

    def entity(self, slot: str) -> tuple[str, dict]:
        """표준 항목 하나 + 그 표기 (원문 표기 그대로이거나 변형). 정답이 ID가 아닌 변형은 쓰지 않는다."""
        sec = SLOT_SECTION[slot]
        rec = self.rng.choice(self.pool[sec])
        forms = [f for f in self.v.forms_for(sec, rec, (1, 4))
                 if f.gold == rec["id"] and not CHAT_SKIP_RULES & set(f.rules) and len(re.findall(r"\d+년", f.text)) <= 1]
        form = self.rng.choice(forms) if forms else None
        text = nfc(form.text if form else rec["name"])
        return text, {"text": text, "type": sec, "ids": [rec["id"]], "rules": list(form.rules) if form else []}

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


def scenario_q(f: Filler, tpl) -> dict:
    intent, role, branch, text, flags = tpl
    q, linked, cond = f.fill(text)
    flags = dict(flags)
    if flags.pop("period", None) == "next":
        cond["period"] = next_month()
    cond.update(flags)
    tags = ["multi"] if _n_cond(cond) >= 3 else []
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
    f = Filler(rng, names)
    mix = MIX[set_name]
    qs = []
    per = mix["scenario"] // len(INTENTS)                    # 시나리오마다 같은 개수, 그 안에서 틀을 돌린다
    for intent in INTENTS:
        tpls = [t for t in T if t[0] == intent]
        qs += [scenario_q(f, tpls[i % len(tpls)]) for i in range(per)]
    for i in range(mix["generic"]):
        qs.append(generic_q(f, GENERIC_T[i % len(GENERIC_T)]))
    for i in range(mix["pending"]):
        qs.append(pending_q(f, PENDING[i % len(PENDING)]))
    for i in range(mix["ambiguous"]):
        qs.append(ambiguous_q(f, AMBIGUOUS[i % len(AMBIGUOUS)]))
    for i in range(mix["out"]):                              # 쉬운 것과 경계를 번갈아
        border = i % 2 == 1
        pool = OUT_BORDER if border else OUT_OF_SCOPE
        qs.append(out_q(f, pool[(i // 2) % len(pool)], border))
    for i in range(mix["follow"]):
        qs.append(follow_q(f, FOLLOW_BASE[i % len(FOLLOW_BASE)], FOLLOW[i % len(FOLLOW)]))
    rng.shuffle(qs)
    prefix = "QD" if set_name == "dev" else "QT"
    for n, q in enumerate(qs, 1):
        q["id"] = f"{prefix}{n:03d}"
    return qs, names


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


def paraphrase(qs: list[dict], use_llm: bool) -> None:
    """LLM 말투 변형. 지킬 표기가 빠지거나 너무 길어지면 틀 문장 그대로."""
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
            if isinstance(new, str) and all(k in new for k in q["_keep"]) and len(new) <= 2.5 * len(q["template"]) + 20:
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
    args = ap.parse_args()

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
