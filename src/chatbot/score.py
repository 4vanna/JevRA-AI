"""평가용 조건·후보·프로젝트 근거를 만드는 공통 처리.

현재 evaluate.py와 agent.py가 조건·후보·프로젝트 근거 함수를 사용한다.
옛 Jev 평가의 judge_condition·candidate_text·_hits 등은 회귀 테스트에서 참조해 보존한다.
실제 추천 순위와 축 선택은 evaluate.py가 담당한다.
"""
from __future__ import annotations

import collections
import functools
import time

from src.normalize import judge
from src.normalize.judge import JevError, _by_id
from src.normalize.judge import call as jev_call
from src.preprocess.preprocess import _standard
from src.chatbot.project_period import project_status
from src.chatbot import query

FACT = {"skillIds": "기술", "memberSkillIds": "기술", "clientIds": "고객사", "roleIds": "역할", "domainIds": "도메인", "projectIds": "프로젝트"}
FIT = {"적합": "적합하다", "일부 적합": "일부만 적합하다", "부적합": "적합하지 않다"}
ASK = "「{label}」에 이 후보는 얼마나 적합한가? 후보 근거에 적힌 것만 보고 판단한다.\n후보 근거:\n{evidence}"
TOP = 10            # 추천(카드·관계 그래프 하이라이트) 최대 인원. 나머지는 산점도 회색 점


# ---------------------------------------------------------------------------
# 후보 근거 → 글 (옛 rank.py 에서 옮김: Jev 질문의 instructions 에 들어감)
# ---------------------------------------------------------------------------

MAX_PROJECTS = 8        # 후보 한 명당 글에 쓰는 프로젝트 수 (조건에 맞는 것 먼저, 그다음 최근)
                        # ponytail: 요청 크기 상한용 (30명 × 8개). 근거가 잘려 판정이 흔들리면 늘리기
MAX_LIST = 5            # 조건과 상관없는 기술·보유기술은 이만큼만 이름으로, 나머지는 "외 N개"


def name(sid) -> str:
    return _by_id().get(sid, {}).get("name", str(sid))


@functools.lru_cache(maxsize=None)
def project_links() -> tuple[dict, dict]:
    """프로젝트 ID → 고객사 ID들, 도메인 ID들 (표준 목록). 레코드에 값이 없을 때 쓴다"""
    clients, domains = collections.defaultdict(list), collections.defaultdict(list)
    for x in _standard().get("project_client") or []:
        clients[x["project_id"]].append(x["client_id"])
    for x in _standard().get("project_domain") or []:
        domains[x["project_id"]].append(x["domain_id"])
    return dict(clients), dict(domains)


def project_reference(pid: str, records: list[dict], links=None) -> dict:
    """기준 프로젝트의 칸별 기록을 모은다. 빈 목록도 명시 값, 칸이 전부 없을 때만 표준 목록."""
    clients, domains = links if links is not None else project_links()
    refs = [p for p in records if p.get("projectId") == pid]
    out = {}
    for field, standard in (("clientIds", clients), ("domainIds", domains)):
        values = [p[field] for p in refs if field in p]
        out[field] = sorted({i for ids in values for i in ids}) if values else standard.get(pid, [])
    return out


def _month(asked_at: str) -> str:
    return asked_at[:7]


def evidence(c: dict, query: dict, asked_at: str) -> list[dict]:
    """조건의 수행 시기·끝난 프로젝트에 맞는 프로젝트만. 고객사·도메인은 BE 참여 기록 값 (검색과 같은 값), 없으면 표준 목록."""
    f = query.get("filters") or {}
    period, status, now = f.get("period"), f.get("projectStatus"), _month(asked_at)
    clients, domains = project_links()
    out = []
    for p in c.get("projects") or []:
        start, end = p.get("start"), p.get("end")
        if period and ((end and end < period["from"]) or (start and start > period["to"])):
            continue
        if status in ("ended", "ongoing") and project_status(p, now) != status:
            continue
        pid = p.get("projectId")
        out.append({**p, "clientIds": p["clientIds"] if "clientIds" in p else clients.get(pid, []),
                    "domainIds": p["domainIds"] if "domainIds" in p else domains.get(pid, [])})
    return out


def _hits(p: dict, f: dict, similar: str | None, reference: dict | None = None) -> int:
    """그 프로젝트가 맞춘 조건 수 (글에 쓸 프로젝트 순서용)"""
    n = sum(len(set(p.get(k) or []) & set(f.get(k) or [])) for k in ("skillIds", "roleIds", "clientIds", "domainIds"))
    n += p.get("projectId") in (f.get("projectIds") or [])
    if similar:
        ref = reference if reference is not None else project_reference(similar, [])
        n += p.get("projectId") == similar
        n += any(set(p[k]) & set(ref[k]) for k in ("clientIds", "domainIds"))
    return n


def _names(ids, wanted) -> str:
    """조건에 든 것은 모두, 나머지는 MAX_LIST개만 이름으로"""
    ids = list(dict.fromkeys(ids or []))
    hit = [i for i in ids if i in wanted]
    rest = [i for i in ids if i not in wanted]
    shown = [name(i) for i in hit + rest[:MAX_LIST]]
    return ", ".join(shown) + (f" 외 {len(rest) - MAX_LIST}개" if len(rest) > MAX_LIST else "")


def candidate_text(c: dict, projects: list[dict], query: dict, reference: dict | None = None) -> str:
    """후보 근거를 표준 이름으로 (Jev 질문의 instructions에 들어감)"""
    f = query.get("filters") or {}
    similar = (query.get("target") or {}).get("similarToProjectId")
    if similar and reference is None:
        reference = project_reference(similar, c.get("projects") or [])
    lines = []
    head = [f"경력 {c['careerYears']}년" if c.get("careerYears") is not None else "경력 정보 없음",
            f"투입 가능 {c['availableFrom']}부터" if c.get("availableFrom") else "투입 가능 시점 정보 없음"]
    if c.get("jobId"):
        head.append(f"직무 {name(c['jobId'])}")
    if c.get("skillsetIds"):
        head.append(f"스킬셋 {_names(c['skillsetIds'], set(f.get('skillsetIds') or []))}")
    lines.append(" / ".join(head))
    if c.get("memberSkillIds"):
        lines.append(f"보유기술: {_names(c['memberSkillIds'], set(f.get('memberSkillIds') or []))}")
    order = sorted(projects, key=lambda p: p.get("end") or "9999", reverse=True)      # 최근 순 (진행 중이 맨 앞)
    order = sorted(order, key=lambda p: -_hits(p, f, similar, reference))              # 조건에 맞는 것 먼저
    if not projects:
        lines.append("프로젝트: 없음 (조건의 수행 시기에 맞는 프로젝트 없음)" if f.get("period") or f.get("projectStatus") else "프로젝트: 없음")
    for p in order[:MAX_PROJECTS]:
        meta = [x for x in (", ".join(map(name, p["clientIds"])) and f"고객사 {', '.join(map(name, p['clientIds']))}",
                            ", ".join(map(name, p["domainIds"])) and f"도메인 {', '.join(map(name, p['domainIds']))}",
                            f"{p.get('start') or '?'}~{p.get('end') or '진행 중'}") if x]
        body = [x for x in (p.get("roleIds") and f"역할 {', '.join(map(name, p['roleIds']))}",
                            p.get("skillIds") and f"기술 {_names(p['skillIds'], set(f.get('skillIds') or []))}") if x]
        lines.append(f"- {name(p.get('projectId'))} ({', '.join(meta)})" + (f": {' / '.join(body)}" if body else ""))
    if len(order) > MAX_PROJECTS:
        lines.append(f"- 그 밖의 프로젝트 {len(order) - MAX_PROJECTS}개")
    return "\n".join(lines)

def _ym(d) -> str | None:
    return str(d)[:7] if d else None


def career_label(f: dict) -> str:
    """경력 조건 → 경력 7~15년 · 경력 15년 이상 · 경력 7년 미만"""
    lo, hi = f.get("minCareerYears"), f.get("maxCareerYears")
    return f"경력 {lo:g}~{hi:g}년" if lo is not None and hi is not None else f"경력 {lo:g}년 이상" if lo is not None else f"경력 {hi:g}년 미만"


def busy_in(projects: list[dict], start: str, end: str) -> bool | None:
    """[start, end] 월 구간에 참여하는 프로젝트가 있나 (시작 전 프로젝트 포함, 종료월 포함: BE 사람 검색 availability 와 같은 기준).
    겹치는 프로젝트가 있으면 True, 그 구간 전에 시작해 종료가 미정인 프로젝트가 있으면 모름(None). 시작월이 없는 프로젝트는 뺀다"""
    dated = [p for p in projects if p.get("start") and p["start"] <= end]
    if any(p.get("end") and p["end"] >= start for p in dated):
        return True
    return None if any(not p.get("end") for p in dated) else False


def _next_month(ym: str) -> str:
    return f"{int(ym[:4]) + int(ym[5:7]) // 12}-{int(ym[5:7]) % 12 + 1:02d}"


def candidate(d: dict, asked_at: str) -> dict:
    """BE 사람별 상세(employee-detail) → 후보 모양. 투입 가능 = 기준월부터 참여 중인 프로젝트가 없는 첫 달
    (이어지는 프로젝트·시작 전 프로젝트도 넘김. 종료 미정이면 모름). 검색이 종료월을 포함([start, end])하므로 그다음 달부터"""
    projects = [{"projectId": p.get("projectId"), "roleIds": p.get("roleIds") or [], "skillIds": p.get("skillIds") or [],
                 **{k: p[k] or [] for k in ("clientIds", "domainIds") if k in p},       # BE 값 (없으면 evidence가 표준 목록으로)
                 "start": _ym(p.get("start")), "end": _ym(p.get("end"))} for p in d.get("projects") or []]
    avail = asked_at[:7]
    while avail is not None and (cover := [p for p in projects if p["start"] and p["start"] <= avail <= (p["end"] or "9999-12")]):
        ends = [p["end"] for p in cover]
        avail = None if None in ends else _next_month(max(ends))
    return {"employeeId": d.get("employeeId"), "careerYears": d.get("careerYears"), "availableFrom": avail,
            "memberSkillIds": [s["skillId"] for s in d.get("skills") or [] if str(s.get("skillId", "")).startswith("MS")],
            "projects": projects}


def base_conditions(q: dict) -> list[dict]:
    """질문 해석 → 표준 조건·경력·투입 시점 (LLM 없음)"""
    f, t = q.get("filters") or {}, q.get("target") or {}
    out, seen = [], set()
    ref = t.get("similarToProjectId")
    for r in q.get("resolved") or []:
        if r.get("field") == "projectIds" and ref in (r.get("standardIds") or []):
            continue                              # 비슷한 경험의 기준 프로젝트는 아래 "○○와 비슷한 경험" 조건 하나로
        if r.get("status") == "linked" and r.get("field") in FACT and r.get("standardIds"):
            same = next((c for c in out if r.get("vague") and c["label"] == r["text"]), None)   # 모호한 조건이 여러 표에 걸치면 한 조건
            if same:
                same["ids"] += r["standardIds"]
            else:
                out.append({"field": r["field"], "ids": list(r["standardIds"]), "label": r["text"], "kind": "요구" if r.get("vague") else FACT[r["field"]],
                            **({"preferred": True} if r.get("preferred") else {})})
            seen |= set(r["standardIds"])
            if r["field"] == "skillIds":
                seen.update(m for s in r["standardIds"] for m in query.member_skill_ids().get(s, []))
    for field, kind in FACT.items():              # 되묻기 보기를 고른 응답은 resolved 가 비어 filters 에만 조건이 있음
        if ids := [i for i in f.get(field) or [] if i not in seen]:
            out.append({"field": field, "ids": ids, "label": ", ".join(map(name, ids)), "kind": kind})
            if field == "skillIds":
                seen.update(m for s in ids for m in query.member_skill_ids().get(s, []))
    if s := t.get("similarToProjectId"):
        n = name(s)
        wa = "과" if "가" <= n[-1:] <= "힣" and (ord(n[-1]) - 0xAC00) % 28 else "와"
        out.append({"field": "similarToProjectId", "ids": [s], "label": f"{n}{wa} 비슷한 경험", "kind": "비슷한 경험"})
    if f.get("minCareerYears") is not None or f.get("maxCareerYears") is not None:
        out.append({"field": "minCareerYears", "ids": [], "label": career_label(f), "kind": "경력"})
    if a := f.get("availability"):
        out.append({"field": "availability", "ids": [], "label": f"{a['to']}까지 투입 가능", "kind": "투입 가능"})
    return out


def judge_condition(c: dict, req: dict, cands: list[dict], calls: list) -> dict[str, dict]:
    """조건 하나 → Jev 1번에 후보 전원 (후보마다 1문항). 후보 ID → {value = P(적합), probabilities, confidence}
    Jev 가 요청이 너무 크다고(max_tokens_exceeded) 거절할 때만 반으로 나눠 다시 묻는다 (실측: 80명 약 9.5만 자 통과, 137명 15.6만 자 거절).
    크기 거절은 예비 모델(Gemini)로 넘기지 않는다 (무료 한도에 걸려 분 단위로 기다림)"""
    q = req["query"]
    state = f"판단할 조건: {c['label']} / 기준일: {req['askedAt']}"
    similar = (q.get("target") or {}).get("similarToProjectId")
    records = [*(req.get("projects") or []), *(p for x in cands for p in x.get("projects") or [])]
    reference = project_reference(similar, records) if similar else None
    questions = {f"q{i}": {"type": "choice", "criteria": FIT,
                           "instructions": ASK.format(label=c["label"], evidence=candidate_text(x, evidence(x, q, req["askedAt"]), q, reference))}
                 for i, x in enumerate(cands)}
    entry = {"condition": c["key"], "label": c["label"], "state": state, "questions": questions}
    t = time.time()
    try:
        resp = {**_jev(state, questions), "model": "jev"}
    except JevError as e:
        if "max_tokens_exceeded" in str(e) and len(cands) > 1:
            half = len(cands) // 2
            return judge_condition(c, req, cands[:half], calls) | judge_condition(c, req, cands[half:], calls)
        try:
            resp = jev_call(state, questions, kind="조건별 적합도")      # 다른 실패는 예비 모델까지
        except JevError as e2:
            entry["error"] = str(e2)
            calls.append(entry)
            return {}
    entry.update(response=resp, ms=round((time.time() - t) * 1000))
    calls.append(entry)
    out = {}
    for i, x in enumerate(cands):
        a = resp["answers"].get(f"q{i}") or {}
        p = a.get("probabilities") or ({a["choice"]: 1.0} if a.get("choice") else {})
        out[x["employeeId"]] = {"value": round(p.get("적합", 0.0), 3), "probabilities": p, "confidence": a.get("confidence"), "question": f"q{i}"}
    return out


def _jev(state: str, questions: dict) -> dict:
    """기본 모델(Jev)만, 재시도 없이 (크기 거절을 바로 알아야 나눠 물을 수 있음)"""
    return judge._cached(judge.models()["default"], state, questions, 0)
