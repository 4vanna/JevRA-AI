"""실험: LLM 없이 질의 해석 — Jev와 규칙만 (JEV-105 최종판, 커밋 fadd75f의 src/chatbot/query.py)
운영은 src/chatbot/query.py (LLM 방식). 겹치는 부분(기간, 표준 항목 연결 _judge, 이전 조건 합치기)은 거기서 가져온다.

    python eval/questions.py --method jev     # respond를 이 파일 것으로 바꿔 채점

    첫 Jev 요청     분기·intent·조각 선택을 한 번에. 범위 밖이면 여기서 notice
    조각 선택(Jev)   질문을 1~4단어 조각으로 잘라 선택지로, 종류(기술·고객사·도메인·일·사람 이름)마다 해당 조각 고르기.
                    고른 게 있으면 그 조각을 빼고 한 번 더 (두 번째 조건)
    조각 정리(규칙)  조사·일반어 떼기, 역할·직무·스킬셋은 표시 단어로, 표준 역할 이름 사전, "○○ 스킬셋·직무" 앞 구간, 프로젝트 구간
    표준 항목 연결    query._judge. 실패하면 Jev가 함께 고른 종류, 헷갈리기 쉬운 종류 순으로 다시
    규칙            기간, 끝난 프로젝트, N년 차 이상, N명

2026-11-25 결과 — 개발용 150: 88.7% (LLM 방식 88.0%) / 시험용 70 (1회): 80.0%, 틀린 ID 2 (LLM 방식 84.3%, 0)
시험용은 다시 쓰지 않는다. 개발용으로만 고친다.
"""
from __future__ import annotations

import collections
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "chatbot"))
from query import (BRANCH, CLARIFY, DEFAULT_LIMIT, INTENTS, MAX_CLARIFY, MAX_QUESTION, _base, _in_project,  # noqa: E402
                   _judge, _mention, _user_message, member_skill_ids, resolve_month, resolve_period)
from candidates import index, resolve  # noqa: E402
from judge import JevError  # noqa: E402
from judge import call as jev_call  # noqa: E402
from preprocess import _standard, make_key  # noqa: E402

# 조각 선택: 종류마다 Jev에 묻는 설명. work(일)로 고른 조각은 규칙으로 역할·직무·스킬셋 중 하나 (kinds_for)
GUIDE = {"skillIds": "기술·언어·프레임워크·도구·제품 이름",
         "clientIds": "고객사·회사·기관 이름 (프로젝트 이름 안에 들어 있는 회사 이름은 제외)",
         "domainIds": "산업·도메인 이름 (통신, 금융, 제조, 공공, 미디어 …)",
         "work": "사람이 맡는 일이나 전문 분야의 이름: 프로젝트 역할(PM, PL, DBA, 백엔드 개발자, ○○ 담당, ○○ 엔지니어, ○○ 아키텍트), "
                 "'○○ 직무'의 ○○, '○○ 스킬셋'의 ○○, 직군('개발자', '아키텍트')",
         "employeeName": "특정 사람(구성원)의 이름"}
PICK_MIN = 0.4                     # 조각 선택 확신 기준 (고른 조각은 연결 Jev가 다시 검사. 개발용: 0.3이면 틀린 ID가 생김)
CONFIDENT = 0.9                    # Jev가 고르지 않은 종류로 연결하거나, 사람 이름 조각을 다른 항목으로 볼 때의 확신 기준
BARE_JOB = ("개발자", "아키텍트")    # 꾸밈말 없이 직군만 쓴 말은 직무
MARKERS = {"스킬셋": "skillsetIds", "직무": "jobIds"}
# 연결 실패·대상 아님일 때 다시 시도할 종류 (헷갈리기 쉬운 순서)
RETRY = {"jobIds": ["roleIds"], "roleIds": [], "skillsetIds": ["roleIds"],
         "skillIds": ["clientIds", "skillsetIds"], "clientIds": ["skillIds"], "domainIds": ["clientIds", "skillsetIds"],
         "projectIds": ["clientIds", "domainIds"]}
LONG = 8                           # 프로젝트 이름 구간은 8단어까지
PROJECT_MIN = 0.5                  # 프로젝트 후보 구간: 1순위 표준 프로젝트와 글자 유사도 (확정은 연결 Jev, 프로젝트 기준 0.7)
PROJECT_TOP = 3                    # 후보 표준 프로젝트 수 (유사도 높은 순)
PROJECT_PICK = 0.8                 # 프로젝트 선택 확신 기준 (정규화 자동 확정 기준과 같음)
JOSA = ("으로는", "에서는", "에서", "으로", "이랑", "까지", "부터", "에게", "중에",
        "로", "을", "를", "은", "는", "이", "가", "의", "에", "와", "과", "랑", "도", "만", "쪽", "중")
INNER_JOSA = ("에서", "으로", "에", "로", "을", "를", "은", "는")
STOP = {"가진", "있는", "있고", "있어", "할", "해본", "써본", "가능한", "가능하고", "가능", "쓸", "줄", "아는", "잘하는", "경험",
        "사람", "사람들", "팀원", "팀원들", "인력", "기준", "참여한", "중", "중에서", "그중", "그중에", "그중에서",
        "이상", "이하", "미만", "차"}   # 수량 낱말 ("3년 차 이상")
YEAR = re.compile(r"^\d{2,4}년$")
MONTH = re.compile(r"다음\s*달|담달|이번\s*달|(?:\d{4}\s*년\s*|내년\s*)?\d{1,2}\s*월")
PERIOD = re.compile(r"작년|올해|최근\s*\d+\s*년")
ENDED = re.compile(r"끝난|끝나|끝났|종료|마친|완료된")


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
# 조각 선택 (Jev) + 정리 (규칙)
# ---------------------------------------------------------------------------

def strip_josa(s: str) -> str:
    for _ in range(2):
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


def ask(state: str, sp: list[str], exclude: dict, first: bool = False) -> dict:
    """Jev 1회: 종류마다 해당 조각 고르기 (선택지 = 조각 + NONE). first면 분기·intent도 같이 묻는다."""
    qs = {"branch": {"type": "choice", "criteria": BRANCH, "instructions":
                     "사용자 질문을 인력·프로젝트 검색 챗봇이 어떻게 처리할지 고른다. 이전 대화와 되물은 내용이 있으면 함께 본다."},
          "intent": {"type": "choice", "criteria": INTENTS, "instructions":
                     "검색 목적 하나를 고른다 (위에서부터 먼저 맞는 것). 이전 대화를 이어 가는 질문이면 이어지는 목적을 고른다."}} if first else {}
    for f, guide in GUIDE.items():
        opts = {f"c{i}": s for i, s in enumerate(sp) if not any(s in e or e in s for e in exclude.get(f, []))}
        opts["NONE"] = "해당하는 조각이 없다"
        qs[f] = {"type": "choice", "criteria": opts, "instructions":
                 f"이번 질문에서 {guide}에 해당하는 조각을 고른다. 이름 전체가 들어 있으면서 조사·동사·다른 단어가 가장 적게 붙은 조각을 고른다. "
                 "줄임말·한글 표기·영문 표기·오타도 이름으로 본다. 없으면 NONE. 이전 대화에서 이미 말한 조건은 빼고 이번 질문에 새로 나온 것만."}
    return jev_call(state, qs, kind="조각선택")["answers"]


def pick(state: str, sp: list[str], first: dict) -> dict[str, list[tuple[str, float]]]:
    """종류 → [(조각, 확신)]. 첫 답에 이어, 고른 조각(과 겹치는 조각)을 빼고 다시: 두 번째, (work가 둘이면) 세 번째."""
    picked = collections.defaultdict(list)

    def take(ans, kinds):
        for f in kinds:
            v = ans[f]
            if v["choice"] != "NONE" and v["confidence"] >= PICK_MIN:
                picked[f].append((sp[int(v["choice"][1:])], v["confidence"]))

    take(first, GUIDE)
    for rnd in range(2):
        if not picked or (rnd and len(picked.get("work", [])) < 2):
            break
        again = ask(state, sp, {f: [s for s, _ in v] for f, v in picked.items()})
        take(again, ["work"] if rnd else list(picked))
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
    skillset = followed("스킬셋") or make_key(span) in index("SKILLSET").exact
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
         "instructions": "질문이 이름으로 가리키는 프로젝트를 고른다. 질문 속 이름이 표준 이름보다 짧아도(연도·차수·고객사·꼬리말 생략, 줄임말) "
                         "같은 사업이면 그 프로젝트다. 질문에 프로젝트 이름이 없으면 NONE."}
    a = jev_call(question, {"project": q}, kind="프로젝트")["answers"]["project"]
    if a["choice"] not in best or a["confidence"] < PROJECT_PICK:
        return None
    return {"text": best[a["choice"]][1], "field": "projectIds", "standardIds": [a["choice"]], "status": "linked",
            "confidence": a["confidence"], "suggestions": [], "hrReason": None}


def full_name(name: str, question: str) -> str:
    """이름 끝 글자가 조사와 같아 잘린 경우("민호도" → "민호") 되살린다: 2글자 이름 바로 뒤에 한 글자만 더 붙은 3글자 한글 낱말이면 3글자.
    ponytail: 한국 이름 대부분이 3글자라는 가정. 이름만 부르고 조사 한 글자가 붙은 말("민호는")은 3글자로 잘못 본다"""
    m = re.search(r"(?<![가-힣])" + re.escape(name) + r"[가-힣]*", question)
    word = m[0] if m else name
    return word if len(name) == 2 and len(word) == 3 else name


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


def modified(word: str, question: str) -> str | None:
    """직군 낱말("개발자", "아키텍트") 바로 앞에 꾸밈말이 붙었으면 둘을 합친 말 ("시스템 아키텍트") → 역할.
    정답 기준: 꾸밈말 없이 직군만 쓴 말만 직무. 꾸밈말 = 조사·일반어·연도·수량 낱말이 아닌 앞 낱말 (clean으로 바뀌지 않는 낱말).
    합친 말이 표준 역할로 확정되지 않으면 조건에서 빠진다 (직무로 잘못 거르는 것보다 낫다)."""
    toks = _tokens(question)
    for i, t in enumerate(toks):
        if i and strip_josa(t) == word and clean(toks[i - 1]) == toks[i - 1]:
            return f"{toks[i - 1]} {word}"
    return None


def conditions(question: str, picked: dict) -> tuple[list[dict], str | None]:
    """고른 조각 → (resolved, 사람 이름)."""
    by_span = collections.defaultdict(list)                    # 정리한 조각 → [(종류, 확신)]
    for f, v in picked.items():
        for s, c in v:
            if (s := clean(s)):
                by_span[(s in BARE_JOB and modified(s, question)) or s].append((f, c))
    names = [s for s, p in by_span.items() if max(p, key=lambda x: x[1])[0] == "employeeName"]
    items = [(s, k) for s, p in by_span.items() if (k := kinds_for(s, p, question))]
    have = {s for s, _ in items}
    for s in dict.fromkeys(filter(None, map(clean, spans(question)))):   # 표준 역할 이름 그대로 (Jev가 놓친 역할)
        if s not in have and index("ROLE").exact.get(make_key(s)):
            items.append((s, [("roleIds", True)]))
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
    return [x for x in resolved if x] + ([proj] if proj else []) + marked, full_name(names[0], question) if names else None


def build_query(req: dict, first: dict | None = None) -> dict:
    """요청 {question, askedAt, history, pending} → query {type, intent, filters, target, resolved, limit}.
    first: 이미 받은 첫 Jev 답 (respond가 분기와 함께 받음). 없으면 여기서 묻는다."""
    q, asked = req["question"], req.get("askedAt") or "2026-11-25"
    base = _base(req)
    state, sp = _user_message(req, base), spans(q)
    first = first or ask(state, sp, {}, first=True)
    resolved, name = conditions(q, pick(state, sp, first))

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
    if (years := num(r"(\d+)\s*년\s*차?\s*이상")):
        filters["minCareerYears"], filters["careerScope"] = years, "total"
    if name:
        target["employeeName"] = name
        resolved.append({"text": name, "field": "employeeName", "standardIds": [], "status": "name"})

    intent = first["intent"]["choice"]
    intent = intent if intent in INTENTS else base["intent"] or "employee_search"
    if intent == "employee_search" and (filters.get("clientIds") or target.get("similarToProjectId")):
        intent = "similar_experience"                          # 고객사·프로젝트 경험으로 찾기
    elif intent == "employee_search" and month:
        intent = "available_staff"                             # 투입 시점이 있으면 투입 가능 인력
    return {"type": "query", "intent": intent, "filters": filters, "target": target, "resolved": resolved,
            "limit": num(r"(\d+)\s*명") or DEFAULT_LIMIT}


def respond(req: dict) -> dict:
    """요청 {question, askedAt, history, pending} → query / clarify / notice."""
    q = (req.get("question") or "").strip()
    if not q or len(q) > MAX_QUESTION:
        return {"type": "notice", "reason": "INVALID_INPUT"}
    req = {**req, "question": q}
    try:
        first = ask(_user_message(req, _base(req)), spans(q), {}, first=True)
        b = first["branch"]["choice"]
        if b == "OUT_OF_SCOPE":
            return {"type": "notice", "reason": "OUT_OF_SCOPE"}
        query = build_query(req, first)
    except JevError:
        return {"type": "notice", "reason": "TEMPORARY_ERROR"}
    if b == "QUERY":
        return query
    count = ((req.get("pending") or {}).get("clarifyCount") or 0) + 1
    if count > MAX_CLARIFY:
        return {"type": "notice", "reason": "TOO_MANY_CLARIFY"}
    about = "purpose" if b == "CLARIFY_PURPOSE" else "target"
    question, options = CLARIFY[about]
    return {"type": "clarify", "about": about, "question": question, "options": options, "resolved": query["resolved"],
            "pending": {"intent": None, "filters": query["filters"], "target": query["target"],
                        "clarify": about, "clarifyCount": count}}
