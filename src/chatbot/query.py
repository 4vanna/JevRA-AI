"""챗봇 질문 → 응답 (query / clarify / notice)

    분기(Jev)        검색 / 목적 되묻기 / 대상 되묻기 / 범위 밖. 범위 밖이면 LLM 없이 notice로 끝
                     (Jev가 작은 목록을 항목마다 y/n으로 고르는 방식도 비교했지만 완전 일치 53%로 LLM보다 낮아 분기만 Jev)
    질문 해석(LLM)   질문에서 intent와 조건 후보를 원문 표기 그대로 뽑는다 (표준 ID는 만들지 않음)
    표준 항목 연결    표기 → 표준 ID. 정규화와 같은 규칙·후보 검색·Jev 판정 (src/normalize)
                     확정 못 한 고객사는 챗봇 전용 Jev 질문으로 한 번 더 (보기 = 고객사·도메인 전체, 줄인 이름·영문 표기도 같은 것으로)
                     도메인처럼 여러 표준 이름에 걸치는 일반 표현은 모두로 푼다 ("금융" → 제1금융·제2금융)
                     기술은 같은 이름의 보유기술 ID(MS…)도 채운다
    기간             "다음 달", "5월"은 askedAt 기준으로 푼다. 투입 가능(availability) / 수행(period) 구분
    이어지는 질문     history의 마지막 assistant query, 또는 pending 조건에 새 조건을 더한다
    사람             이름(employeeName)만 넘긴다. 이름 → 구성원 ID와 권한은 BE

요청·응답 형식: docs/chatbot_query.md
"""
from __future__ import annotations

import functools
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "preprocess"), os.path.join(HERE, "..", "normalize")]
import decide  # noqa: E402
from candidates import index  # noqa: E402
from judge import JevError, describe, judge_row  # noqa: E402
from judge import call as jev_call  # noqa: E402
from llm import LLMError, llm_json  # noqa: E402
from preprocess import _mention as mention, _standard, base_item, make_key, preprocess_client, preprocess_project, preprocess_role, preprocess_skill  # noqa: E402

# 조건 칸 → 정규화 유형 (표준 항목 연결에 쓰는 판정 기준·후보 목록)
FIELD_TYPE = {"skillIds": "SKILL", "roleIds": "ROLE", "domainIds": "DOMAIN", "clientIds": "CLIENT", "projectIds": "PROJECT",
              "certificationIds": "CERT_NAME", "jobIds": "JOB", "skillsetIds": "SKILLSET", "jobGradeIds": "JOB_GRADE",
              "teamIds": "TEAM"}
TYPE_SECTION = {"SKILL": "skill", "ROLE": "role", "DOMAIN": "domain", "CLIENT": "client", "PROJECT": "project",
                "CERT_NAME": "certification", "JOB": "job", "SKILLSET": "skillset", "JOB_GRADE": "job_grade", "TEAM": "team"}
ITEM = {"SKILL": preprocess_skill, "CLIENT": preprocess_client, "PROJECT": preprocess_project, "ROLE": preprocess_role}
GENERIC_TYPES = ("DOMAIN",)       # 여러 표준 이름에 걸치는 일반 표현을 모두로 푸는 유형 (금융 → 제1금융·제2금융)
INTENTS = {   # 위에서부터 먼저 맞는 것 하나
    "available_staff": "특정 시점(월)에 신규 프로젝트에 투입 가능한 인력. 시점이 있고 팀원 단기 지원이 아니면 이것",
    "short_term_support": "팀장이 자기 팀원 중 단기로 지원 보낼 수 있는 사람",
    "project_review": "끝난(종료된) 프로젝트에서 팀원들이 쓴 기술·역할 점검",
    "growth_check": "특정 사람이 평균이나 연차 대비 얼마나 잘하는지, 경력 정체 여부",
    "training_targets": "교육이 필요하거나 시급한 사람",
    "skill_distribution": "전사나 특정 도메인·직무·스킬셋 인력의 기술 구성·분포, 인원 수 (집계)",
    "similar_experience": "특정 프로젝트와 비슷한 경험, 또는 특정 고객사(회사)의 프로젝트를 해본 경험이 있는 사람",
    "employee_search": "그 밖에 기술·역할·도메인·직무·경력 조건에 맞는 사람 찾기 (고객사 경험 조건 없음)",
}
DEFAULT_LIMIT = 20
MAX_QUESTION = 500                 # 이보다 긴 질문은 INVALID_INPUT
MIN_QUESTION = 2                   # 이보다 짧은 질문도 INVALID_INPUT (흐름도: 빈 입력·너무 짧은 입력)
MAX_CLARIFY = 2                    # 되묻기 최대 횟수, 넘으면 TOO_MANY_CLARIFY
BRANCH = {
    "QUERY": "검색 조건을 만들 수 있다: 무엇을 하려는지가 드러난다 — 조건에 맞는 사람 찾기, 투입 가능 인력, 단기 지원, 교육 필요, "
             "전사·조직의 기술 구성이나 인원 집계, 끝난 프로젝트 점검, 특정 사람의 역량이 평균·연차 대비 어떤지(성장 확인), 비슷한 경험. "
             "이전 대화를 이어 조건을 더하는 질문, 되물은 것에 답한 질문도 여기",
    "CLARIFY_PURPOSE": "무엇을 하려는지가 드러나지 않는다: 조건이나 사람 이름만 말하고 무엇을 알고 싶은지 없는 막연한 요청",
    "CLARIFY_TARGET": "'그 사람', '그 프로젝트', '아까 그'처럼 가리키기만 하고 이름이 없는데, 이전 대화에서도 무엇인지 알 수 없다. "
                      "사람·프로젝트·고객사 이름이 질문에 나오면 대상을 아는 것이다",
    "OUT_OF_SCOPE": "구성원의 역량·경력·프로젝트 경험 검색이 아니다: 채용이 필요한 기술·인력이 부족한 기술(채용 판단은 이번 서비스 범위 밖), "
                    "급여·연봉, 인사평가 점수·등급, 승진 시기, 퇴사, 근태·휴가, "
                    "연락처·주소 같은 개인정보, 회사 밖 사람, 사내 업무 절차, 잡담",
}
CLARIFY = {"purpose": ("어떤 목적으로 찾으세요?",
                       [{"label": "신규 프로젝트 투입", "intent": "available_staff"},
                        {"label": "교육 대상", "intent": "training_targets"},
                        {"label": "단기 지원", "intent": "short_term_support"},
                        {"label": "비슷한 경험", "intent": "similar_experience"}]),
           "target": ("어떤 사람이나 프로젝트를 말씀하시는 건가요?", [])}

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
""" + "\n".join(f"- {k}: {v}" for k, v in INTENTS.items()) + """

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


# 연결 못 한 표기는 다른 칸으로 한 번 더 (LLM이 칸을 헷갈린 경우: "X 프로젝트"가 고객사, 스킬셋을 기술로, 버전 붙은 기술을 프로젝트로)
FALLBACK = {"projectIds": ["clientIds", "domainIds", "skillIds"], "clientIds": ["projectIds"], "skillIds": ["skillsetIds", "roleIds"],
            "roleIds": ["skillIds", "jobIds"], "jobIds": ["roleIds", "skillsetIds"], "skillsetIds": ["roleIds", "skillIds"]}
FALLBACK_MIN = 0.9      # 다른 칸으로 연결할 때는 더 높은 확신만 (칸을 바꾼 연결은 틀리기 쉬움)
CLIENT_PICK = 0.8       # 챗봇 고객사·역할 선택 확신 기준 (정규화 자동 확정 기준과 같음)


def _mention(i: int, field: str, text: str, question: str) -> dict:
    kind = FIELD_TYPE[field]
    return mention(kind, "q", field, i, ITEM.get(kind, base_item)(text), {"question": question})


def _judge(question: str, items: list[tuple[str, str]]) -> list[dict]:
    """(칸, 표기) 목록 → resolved 목록 (같은 순서). text는 질문 속 표기 그대로."""
    out, mentions = [None] * len(items), []
    for i, (field, raw) in enumerate(items):
        text = re.sub(r"\s*프로젝트$", "", raw) or raw if field == "projectIds" else raw   # 표준 프로젝트 이름은 "프로젝트"로 안 끝남
        ids = generic_ids(FIELD_TYPE[field], text, question)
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


def role_pick(question: str, texts: list[str]) -> list[tuple[str, str, float] | None]:
    """확정 못 한 역할 표기 → 챗봇 전용 Jev 질문 (보기 = 역할 전체, '없음' 없음). 고객사와 같은 이유:
    정규화 판정은 프로필 역할 칸에 맞춰져, 업무로 풀어 쓴 채팅 표현의 확신을 낮게 준다."""
    crit = {x["id"]: describe("ROLE", x["id"]) for x in _standard()["role"]}
    qs = {f"r{i}": {"type": "choice", "criteria": crit, "instructions":
                    f'사용자 질문 속 표기 "{t}"가 가리키는 프로젝트 역할을 고른다. '
                    "줄임말·영문 표기·별칭·오타, 역할을 업무로 풀어 쓴 말도 같은 것으로 본다."} for i, t in enumerate(texts)}
    ans = jev_call(f"사용자 질문: {question}", qs, kind="챗봇 역할")["answers"]
    return [("roleIds", a["choice"], a["confidence"]) if (a := ans[f"r{i}"])["confidence"] >= CLIENT_PICK else None
            for i in range(len(texts))]


def client_pick(question: str, texts: list[str]) -> list[tuple[str, str, float] | None]:
    """정규화 판정으로 확정 못 한 고객사 표기 → 챗봇 전용 Jev 질문. 보기 = 고객사 전체 + 도메인 전체 ('새 고객사'·'없음' 보기 없음).
    정규화 판정은 처음 보는 이름이 많은 프로필에 맞춰져, 줄이거나 바꿔 부른 이름("쇼박", "부산시")을 새 고객사로 보거나 확신을 낮게 준다.
    '없음' 보기를 두면 Jev가 너무 쉽게 고른다 ("NvrCorp" → 없음 0.86). 없으면 모르는 이름은 확률이 흩어져 CLIENT_PICK에서 걸러진다.
    도메인을 같이 두는 것은 "텔레콤 프로젝트"처럼 '○○ 프로젝트'의 ○○가 업종일 수 있어서. 답: (칸, ID, 확신) 또는 None"""
    crit = {x["id"]: describe(kind, x["id"]) for kind, sec in (("CLIENT", "client"), ("DOMAIN", "domain")) for x in _standard()[sec]}
    qs = {f"c{i}": {"type": "choice", "criteria": crit, "instructions":
                    f'사용자 질문 속 표기 "{t}"가 가리키는 고객사(회사·기관) 또는 산업 도메인을 고른다. '
                    "줄임말·영문 표기·별칭·오타도 같은 것으로 본다."} for i, t in enumerate(texts)}
    ans = jev_call(f"사용자 질문: {question}", qs, kind="챗봇 고객사")["answers"]
    out = []
    for i in range(len(texts)):
        a = ans[f"c{i}"]
        ok = a["confidence"] >= CLIENT_PICK
        out.append(("domainIds" if a["choice"].startswith("D") else "clientIds", a["choice"], a["confidence"]) if ok else None)
    return out


def _client_text(r: dict) -> str | None:
    """고객사로 다시 볼 표기: 확정 못 한 고객사, 또는 '회사 이름 + 프로젝트' 꼴로 프로젝트에 넣었다가 연결 못 한 것 (1~2단어).
    확정 못 한 도메인은 넣지 않는다: 개발용 3건이 맞았지만 검증용에서 틀린 ID가 1건 늘었다 (2026-11-26)."""
    if r["status"] != "unresolved":
        return None
    if r["field"] == "clientIds":
        return r["text"]
    rest = re.sub(r"\s*프로젝트$", "", r["text"])
    return rest if r["field"] == "projectIds" and rest != r["text"] and 1 <= len(rest.split()) <= 2 else None


def _role_text(r: dict) -> str | None:
    return r["text"] if r["status"] == "unresolved" and r["field"] == "roleIds" else None


def link(question: str, items: list[tuple[str, str]]) -> list[dict]:
    """(조건 칸, 표기) 목록 → resolved [{text, field, standardIds, status, confidence, suggestions, hrReason}].
    status: linked(자동 확정) / unresolved(표준에 없음·확신 부족 → 조건에 넣지 않음) / excluded(대상 아님)."""
    out = _judge(question, items)
    for alt in range(max(map(len, FALLBACK.values()))):     # 다른 칸 후보 순서대로
        todo = [(i, FALLBACK[r["field"]][alt]) for i, r in enumerate(out)
                if r["status"] == "unresolved" and len(FALLBACK.get(r["field"], [])) > alt]
        if not todo:
            break
        again = _judge(question, [(f, re.sub(r"\s*프로젝트$", "", out[i]["text"]) or out[i]["text"]) for i, f in todo])
        for (i, _), r in zip(todo, again):
            if r["status"] == "linked" and r["confidence"] >= FALLBACK_MIN:
                out[i] = {**r, "text": out[i]["text"]}
    for pick, text_of in ((client_pick, _client_text), (role_pick, _role_text)):
        todo = [(i, t) for i, r in enumerate(out) if (t := text_of(r))]
        for (i, _), hit in zip(todo, pick(question, [t for _, t in todo]) if todo else []):
            if hit:
                out[i] = {"text": out[i]["text"], "field": hit[0], "standardIds": [hit[1]], "status": "linked",
                          "confidence": hit[2], "suggestions": [], "hrReason": None}
    return out


# ---------------------------------------------------------------------------
# 질문 해석 + 합치기
# ---------------------------------------------------------------------------

def _base(req: dict) -> dict:
    """이어서 처리할 이전 조건: pending(되물은 뒤 답) → 마지막 assistant 턴의 query → 없음."""
    if req.get("pending"):
        p = req["pending"]
        return {"intent": p.get("intent"), "filters": p.get("filters") or {}, "target": p.get("target") or {}}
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


def parse(req: dict, base: dict) -> dict:
    """LLM 질문 해석 → 검사한 결과. 질문에 없는 표기는 버린다 (지어낸 조건 방지)."""
    ans = llm_json(SYSTEM, _user_message(req, base))
    q = req["question"]
    in_q = lambda v: v.strip() if isinstance(v, str) and v.strip() and make_key(v) in make_key(q) else None
    num = lambda v: int(v) if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()) else None

    conds, names = [], []
    for c in ans.get("conditions") or []:
        text = in_q(c.get("text")) if isinstance(c, dict) else None
        if not text:
            continue
        field = c.get("field")
        if field == "employeeName":                          # 이름을 조건 칸에 넣은 경우
            names.append(text)
            continue
        for word, f in (("스킬셋", "skillsetIds"), ("직무", "jobIds")):   # "금융 스킬셋"은 도메인이 아니라 스킬셋
            if re.search(re.escape(text) + r"\s*" + word, q):
                field = f
        if field in FIELD_TYPE and (field, text) not in conds:
            conds.append((field, text))

    similar = in_q(ans.get("similarProject"))
    if not similar and "비슷" in q:                         # 기준 프로젝트를 조건 칸에 넣은 경우
        similar = next((t for f, t in conds if f == "projectIds"), None)
    return {"intent": ans.get("intent") if ans.get("intent") in INTENTS else None, "conditions": conds,
            "availability": ans.get("availability"), "period": ans.get("period"),
            "employeeName": in_q(ans.get("employeeName")) or (names[0] if names else None), "similarProject": similar,
            "projectStatus": "ended" if ans.get("projectStatus") == "ended" else None,
            "minCareerYears": num(ans.get("minCareerYears")) or _career(q), "limit": num(ans.get("limit"))}


def _career(q: str) -> int | None:
    """LLM이 빠뜨린 "N년 차 이상"·"N년 이상" (경력 하한)"""
    m = re.search(r"(?<!\d)(\d{1,2})\s*년\s*(?:차\s*)?이상", q)
    return int(m[1]) if m else None


def build_query(req: dict) -> dict:
    """④ 요청 {question, askedAt, history, pending} → ① query {type, intent, filters, target, resolved, limit}."""
    asked = req.get("askedAt") or "2026-11-25"
    base = _base(req)
    p = parse(req, base)
    items = [c for c in p["conditions"] if c[1] != p["similarProject"]]        # 기준 프로젝트는 조건이 아니라 target
    items += [("projectIds", p["similarProject"])] if p["similarProject"] else []
    resolved = link(req["question"], items)
    projects = [r["text"] for r in resolved if r["field"] == "projectIds" and r["status"] == "linked"]
    for r in resolved:                                         # 연결된 프로젝트 이름 속 고객사는 조건에서 뺀다
        if r["field"] == "clientIds" and r["status"] == "linked" and any(_in_project(req["question"], r["text"], t) for t in projects):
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
        ms = [m for s in filters["skillIds"] for m in member_skill_ids().get(s, [])]
        if ms:
            filters["memberSkillIds"] = list(dict.fromkeys(ms))
    avail = resolve_month(p["availability"], asked)
    if avail:
        filters["availability"] = avail
    period = resolve_period(p["period"], asked)
    if period:
        filters["period"] = period
    if p["projectStatus"]:
        filters["projectStatus"] = p["projectStatus"]
    if p["minCareerYears"]:
        filters["minCareerYears"], filters["careerScope"] = p["minCareerYears"], "total"
    if p["employeeName"]:
        target["employeeName"] = p["employeeName"]
        resolved.append({"text": p["employeeName"], "field": "employeeName", "standardIds": [], "status": "name"})
    intent = p["intent"] or base["intent"] or "employee_search"
    if intent == "employee_search" and base["intent"]:
        intent = base["intent"]      # "그중에 ○○만": 조건만 더한 질문은 LLM이 '그 밖에'(employee_search)로 답해도 목적은 그대로
    if intent == "employee_search" and (filters.get("clientIds") or target.get("similarToProjectId")):
        intent = "similar_experience"                          # 고객사·프로젝트 경험으로 찾기
    return {"type": "query", "intent": intent,
            "filters": filters, "target": target, "resolved": resolved, "limit": p["limit"] or DEFAULT_LIMIT}


def branch(req: dict, base: dict) -> str:
    """Jev 분기: QUERY / CLARIFY_PURPOSE / CLARIFY_TARGET / OUT_OF_SCOPE"""
    q = {"type": "choice", "criteria": BRANCH,
         "instructions": "사용자 질문을 인력·프로젝트 검색 챗봇이 어떻게 처리할지 고른다. 이전 대화와 되물은 내용이 있으면 함께 본다."}
    return jev_call(_user_message(req, base), {"branch": q}, kind="분기")["answers"]["branch"]["choice"]


def respond(req: dict) -> dict:
    """요청 {question, askedAt, history, pending} → query / clarify / notice."""
    q = (req.get("question") or "").strip()
    if len(q) < MIN_QUESTION or len(q) > MAX_QUESTION:
        return {"type": "notice", "reason": "INVALID_INPUT"}
    req = {**req, "question": q}
    try:
        b = branch(req, _base(req))
        if b == "OUT_OF_SCOPE":
            return {"type": "notice", "reason": "OUT_OF_SCOPE"}
        query = build_query(req)
    except (JevError, LLMError):
        return {"type": "notice", "reason": "TEMPORARY_ERROR"}
    named = any(query["filters"].get(k) for k in ("clientIds", "projectIds")) or query["target"]
    if b == "QUERY" or (b == "CLARIFY_TARGET" and named):
        return linked_or_ask(req, query)   # 고객사·프로젝트·사람을 확정했으면 대상을 아는 것 (BRANCH 정의)
    return clarify(req, query, "purpose" if b == "CLARIFY_PURPOSE" else "target")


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


def clarify(req: dict, query: dict, about: str, question: str | None = None, options: list | None = None) -> dict:
    """되묻기 (최대 MAX_CLARIFY번). 지금까지 알아낸 조건은 pending에 담아 BE가 다음 요청에 그대로 실어 보낸다.
    후보 선택(candidate)은 목적을 이미 알아서 intent를 남긴다. 사용자가 고른 보기의 label을 다음 질문으로 보내면 된다."""
    count = ((req.get("pending") or {}).get("clarifyCount") or 0) + 1
    if count > MAX_CLARIFY:
        return {"type": "notice", "reason": "TOO_MANY_CLARIFY"}
    return {"type": "clarify", "about": about, "question": question or clarify_question(req, about),
            "options": CLARIFY[about][1] if options is None else options, "resolved": query["resolved"],
            "pending": {"intent": query["intent"] if about == "candidate" else None, "filters": query["filters"],
                        "target": query["target"], "clarify": about, "clarifyCount": count}}


CANDIDATE_TOP = 3                  # 후보 중 선택 보기 수
CLARIFY_ASK = {"purpose": "무엇을 하려고 찾는지 (신규 프로젝트 투입, 교육 대상, 단기 지원, 비슷한 경험 등)",
               "target": "어떤 사람이나 프로젝트를 가리키는지"}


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
