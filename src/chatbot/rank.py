"""챗봇 후보 랭킹 (Jev ④): BE가 조회한 사람 목록 → 질문 조건에 맞는 순서 (JEV-136)

    근거 거르기     수행 시기(period)·끝난 프로젝트(projectStatus)에 맞는 프로젝트만 근거로 본다
    Jev 요청 1번    글(state) = 질문 + 조건을 표준 이름으로 / 후보마다 질문 1개: 근거를 표준 이름으로 풀어 쓰고 GOOD·PARTIAL·POOR
    적합도          P(GOOD) + 0.5 × P(PARTIAL), 높은 순 (같으면 BE 순서)

요청·응답 형식: docs/chatbot_rank.md
"""
from __future__ import annotations

import collections
import functools
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "preprocess"), os.path.join(HERE, "..", "normalize")]
from judge import JevError, _by_id  # noqa: E402
from judge import call as jev_call  # noqa: E402
from preprocess import _standard  # noqa: E402
from query import member_skill_ids  # noqa: E402

MAX_JUDGED = 30         # Jev로 판정하는 후보 수 (31번째부터 BE 순서 그대로 뒤에)
MAX_PROJECTS = 8        # 후보 한 명당 글에 쓰는 프로젝트 수 (조건에 맞는 것 먼저, 그다음 최근)
                        # ponytail: 요청 크기 상한용 (30명 × 8개). 근거가 잘려 판정이 흔들리면 늘리기
MAX_LIST = 5            # 조건과 상관없는 기술·보유기술은 이만큼만 이름으로, 나머지는 "외 N개"

# 역량 조건: 하나라도 있으면 Jev로 판정, 없으면 규칙 정렬 (투입 가능·경력만 있는 질문)
COMPETENCY = {"skillIds": "기술", "memberSkillIds": "보유기술", "roleIds": "역할", "jobIds": "직무", "skillsetIds": "스킬셋",
              "domainIds": "도메인", "clientIds": "고객사", "projectIds": "프로젝트"}

FIT = {"GOOD": "질문의 조건을 모두 충족하고, 그 경험을 프로젝트에서 직접 했다",
       "PARTIAL": "조건 일부만 충족하거나, 관련 경험은 있지만 조건과 정확히 같지는 않다",
       "POOR": "핵심 조건(기술·역할·고객사·도메인·프로젝트 등)을 충족하지 못한다"}
ASK_FIT = ("아래 후보의 경력이 사용자 질문의 조건에 얼마나 맞는지 고른다. 후보 근거에 적힌 것만 보고 판단한다.\n"
           "기준:\n- 조건마다 근거 프로젝트·보유기술에 같은 항목이 있는지 본다\n"
           "- 기술·역할·고객사·도메인은 프로젝트에서 직접 쓴 경험이 보유기술만 있는 것보다 강한 근거다\n"
           "- 투입 가능 시점·경력 연수 조건도 함께 본다\n후보 근거:\n{evidence}")


def name(sid) -> str:
    return _by_id().get(sid, {}).get("name", str(sid))


@functools.lru_cache(maxsize=None)
def project_links() -> tuple[dict, dict]:
    """프로젝트 ID → 고객사 ID들, 도메인 ID들 (BE가 보내지 않고 표준 목록에서 찾음)"""
    clients, domains = collections.defaultdict(list), collections.defaultdict(list)
    for x in _standard().get("project_client") or []:
        clients[x["project_id"]].append(x["client_id"])
    for x in _standard().get("project_domain") or []:
        domains[x["project_id"]].append(x["domain_id"])
    return dict(clients), dict(domains)


def has_competency(query: dict) -> bool:
    f = query.get("filters") or {}
    return any(f.get(k) for k in COMPETENCY) or bool((query.get("target") or {}).get("similarToProjectId"))


# ---------------------------------------------------------------------------
# 근거
# ---------------------------------------------------------------------------

def _month(asked_at: str) -> str:
    return asked_at[:7]


def evidence(c: dict, query: dict, asked_at: str) -> list[dict]:
    """조건의 수행 시기·끝난 프로젝트에 맞는 프로젝트만. 각 프로젝트에 표준 목록의 고객사·도메인을 붙인다."""
    f = query.get("filters") or {}
    period, status, now = f.get("period"), f.get("projectStatus"), _month(asked_at)
    clients, domains = project_links()
    out = []
    for p in c.get("projects") or []:
        start, end = p.get("start"), p.get("end")
        if period and ((end and end < period["from"]) or (start and start > period["to"])):
            continue
        if status == "ended" and not (end and end < now) or status == "ongoing" and end and end < now:
            continue
        pid = p.get("projectId")
        out.append({**p, "clientIds": clients.get(pid, []), "domainIds": domains.get(pid, [])})
    return out


def _hits(p: dict, f: dict, similar: str | None) -> int:
    """그 프로젝트가 맞춘 조건 수 (글에 쓸 프로젝트 순서용)"""
    n = sum(len(set(p.get(k) or []) & set(f.get(k) or [])) for k in ("skillIds", "roleIds", "clientIds", "domainIds"))
    n += p.get("projectId") in (f.get("projectIds") or [])
    if similar:
        clients, domains = project_links()
        n += p.get("projectId") == similar
        n += bool(set(p["clientIds"]) & set(clients.get(similar, [])) or set(p["domainIds"]) & set(domains.get(similar, [])))
    return n


def job_ids(c: dict) -> list[str]:
    """후보 직무 목록. jobIds(목록)가 기준, 옛 jobId(하나)도 받는다 (서버 전환 기간)"""
    ids = c.get("jobIds")
    if not isinstance(ids, list):
        ids = [c.get("jobId")]
    return list(dict.fromkeys(i for i in ids if isinstance(i, str) and i))


def _names(ids, wanted) -> str:
    """조건에 든 것은 모두, 나머지는 MAX_LIST개만 이름으로"""
    ids = list(dict.fromkeys(ids or []))
    hit = [i for i in ids if i in wanted]
    rest = [i for i in ids if i not in wanted]
    shown = [name(i) for i in hit + rest[:MAX_LIST]]
    return ", ".join(shown) + (f" 외 {len(rest) - MAX_LIST}개" if len(rest) > MAX_LIST else "")


def candidate_text(c: dict, projects: list[dict], query: dict) -> str:
    """후보 근거를 표준 이름으로 (Jev 질문의 instructions에 들어감)"""
    f = query.get("filters") or {}
    similar = (query.get("target") or {}).get("similarToProjectId")
    lines = []
    head = [f"경력 {c['careerYears']}년" if c.get("careerYears") is not None else "경력 정보 없음",
            f"투입 가능 {c['availableFrom']}부터" if c.get("availableFrom") else "투입 가능 시점 정보 없음"]
    if jobs := job_ids(c):
        head.append(f"직무 {_names(jobs, set(f.get('jobIds') or []))}")
    if c.get("skillsetIds"):
        head.append(f"스킬셋 {_names(c['skillsetIds'], set(f.get('skillsetIds') or []))}")
    lines.append(" / ".join(head))
    if c.get("memberSkillIds"):
        lines.append(f"보유기술: {_names(c['memberSkillIds'], set(f.get('memberSkillIds') or []))}")
    order = sorted(projects, key=lambda p: p.get("end") or "9999", reverse=True)      # 최근 순 (진행 중이 맨 앞)
    order = sorted(order, key=lambda p: -_hits(p, f, similar))                         # 조건에 맞는 것 먼저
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


# ---------------------------------------------------------------------------
# Jev 질문
# ---------------------------------------------------------------------------

def state_text(req: dict) -> str:
    """질문 + 조건을 표준 이름으로 (Jev 요청의 state)"""
    q = req["query"]
    f, t = q.get("filters") or {}, q.get("target") or {}
    skill_names = {name(s) for s in f.get("skillIds") or []}
    shown = {k: [n for n in map(name, f.get(k) or []) if k != "memberSkillIds" or n not in skill_names] for k in COMPETENCY}
    conds = [f"{label} {', '.join(shown[k])}" for k, label in COMPETENCY.items() if shown[k]]   # 기술과 같은 이름의 보유기술은 한 번만 (둘 중 하나면 충족)
    if t.get("similarToProjectId"):
        conds.append(f"비슷한 프로젝트 {name(t['similarToProjectId'])}")
    if a := f.get("availability"):
        conds.append(f"투입 가능 {a['from']}" + (f"~{a['to']}" if a.get("to") and a["to"] != a["from"] else ""))
    if p := f.get("period"):
        conds.append(f"수행 시기 {p['from']}~{p['to']}")
    if f.get("projectStatus"):
        conds.append({"ended": "끝난 프로젝트", "ongoing": "진행 중인 프로젝트"}[f["projectStatus"]])
    if f.get("minCareerYears") is not None or f.get("maxCareerYears") is not None:
        lo, hi = f.get("minCareerYears"), f.get("maxCareerYears")
        conds.append(f"경력 {lo:g}~{hi:g}년" if lo is not None and hi is not None else f"경력 {lo:g}년 이상" if lo is not None else f"경력 {hi:g}년 미만")
    return f"사용자 질문: {req['question']} / 기준일: {req['askedAt']} / 조건: {', '.join(conds) or '없음'}"


def questions(req: dict, cands: list[dict]) -> dict:
    """후보마다 질문 1개 (c0, c1, ...). cands는 판정할 후보만 (MAX_JUDGED 이하)"""
    q = req["query"]
    return {f"c{i}": {"type": "choice", "criteria": FIT,
                      "instructions": ASK_FIT.format(evidence=candidate_text(c, evidence(c, q, req["askedAt"]), q))}
            for i, c in enumerate(cands)}


def judge(req: dict, cands: list[dict]) -> dict[int, dict]:
    """Jev 요청 1번 → 후보 순번마다 보기별 확률. 실패하면 JevError (호출하는 쪽이 BE 순서로)"""
    resp = jev_call(state_text(req), questions(req, cands), kind="랭킹")
    return {i: resp["answers"][f"c{i}"].get("probabilities") or {resp["answers"][f"c{i}"]["choice"]: 1.0}
            for i in range(len(cands))}


# ---------------------------------------------------------------------------
# 추천 이유·미충족 조건 (규칙: 조건과 근거를 표준 ID로 비교)
# ---------------------------------------------------------------------------

# 근거 프로젝트에서 찾는 조건 (조건 칸 → 프로젝트 칸)
IN_PROJECTS = {"skillIds": "skillIds", "roleIds": "roleIds", "clientIds": "clientIds", "projectIds": "projectId"}
ANY_OF = ("domainIds",)     # 일반 표현이 여러 표준으로 풀린 칸 ("금융" → D07·D08): 하나만 맞아도 충족


def _item(field: str, sid: str, **kw) -> dict:
    return {"field": field, "standardId": sid, "name": name(sid), **kw}


def match(c: dict, query: dict, asked_at: str) -> tuple[list[dict], list[dict]]:
    """조건마다 근거에 있으면 reasons, 없으면 unmet. 근거 자료가 없어 모르면 unmet에 reason NO_DATA"""
    f, t = query.get("filters") or {}, query.get("target") or {}
    projects = evidence(c, query, asked_at)
    reasons, unmet = [], []

    def in_projects(key, sid):
        return [p.get("projectId") for p in projects if sid == p.get(key) or sid in (p.get(key) or [])]

    paired = set()          # 기술과 같은 이름의 보유기술 (기술 조건 하나로 셈, 둘 중 하나면 충족)
    for field, key in IN_PROJECTS.items():
        for sid in f.get(field) or []:
            pids = in_projects(key, sid)
            ms = []
            if field == "skillIds":
                same = member_skill_ids().get(sid, [])
                paired.update(same)
                ms = [m for m in same if m in (c.get("memberSkillIds") or [])]
            extra = {k: v for k, v in (("projectIds", pids), ("memberSkillIds", ms)) if v}
            (reasons if extra else unmet).append(_item(field, sid, **extra))
    for field in ANY_OF:
        hits = [(sid, in_projects(field, sid)) for sid in f.get(field) or []]
        if any(pids for _, pids in hits):
            reasons += [_item(field, sid, projectIds=pids) for sid, pids in hits if pids]
        else:
            unmet += [_item(field, sid) for sid, _ in hits]
    own = {"memberSkillIds": c.get("memberSkillIds") or [], "skillsetIds": c.get("skillsetIds") or [], "jobIds": job_ids(c)}
    for field, have in own.items():
        for sid in f.get(field) or []:
            if field == "memberSkillIds" and sid in paired:
                continue
            (reasons if sid in have else unmet).append(_item(field, sid))

    if similar := t.get("similarToProjectId"):
        clients, domains = project_links()
        tests = (("same", lambda p: p.get("projectId") == similar),                 # 같은 프로젝트 → 같은 고객사 → 같은 도메인
                 ("client", lambda p: set(p["clientIds"]) & set(clients.get(similar, []))),
                 ("domain", lambda p: set(p["domainIds"]) & set(domains.get(similar, []))))
        for basis, hit in tests:
            if pids := [p.get("projectId") for p in projects if hit(p)]:
                reasons.append(_item("similarToProjectId", similar, projectIds=pids, basis=basis))
                break
        else:
            unmet.append(_item("similarToProjectId", similar))

    if need := f.get("minCareerYears"):
        years = c.get("careerYears")
        if years is None:
            unmet.append({"field": "minCareerYears", "value": need, "reason": "NO_DATA"})
        else:
            (reasons if years >= need else unmet).append({"field": "minCareerYears", "value": years})
    if a := f.get("availability"):
        start = c.get("availableFrom")
        if not start:
            unmet.append({"field": "availability", "reason": "NO_DATA"})
        else:
            (reasons if start <= a["to"] else unmet).append({"field": "availability", "value": start})
    return reasons, unmet


# ---------------------------------------------------------------------------
# 정렬
# ---------------------------------------------------------------------------

TARGET_INTENTS = ("employee_search", "available_staff", "short_term_support", "similar_experience")


def fit_score(probs: dict) -> float:
    return round(probs.get("GOOD", 0.0) + 0.5 * probs.get("PARTIAL", 0.0), 4)


def _ok(c) -> bool:
    """판정할 수 있는 후보 모양: employeeId 문자열, projects는 dict 목록"""
    return (isinstance(c, dict) and isinstance(c.get("employeeId"), str) and c["employeeId"].strip() != ""
            and isinstance(c.get("projects", []), list) and all(isinstance(p, dict) for p in c.get("projects") or []))


class BadRequest(ValueError):
    """요청 전체 모양이 틀림 (서버가 400 INVALID_INPUT)"""


def check(req: dict):
    if not isinstance(req.get("query"), dict) or not isinstance(req.get("candidates"), list):
        raise BadRequest("query 또는 candidates 목록 없음")
    if not isinstance(req.get("question"), str) or not isinstance(req.get("askedAt"), str):
        raise BadRequest("question 또는 askedAt 없음")


def _row(req: dict, c, probs: dict | None) -> dict:
    eid = c.get("employeeId") if isinstance(c, dict) else None
    reasons, unmet = match(c, req["query"], req["askedAt"]) if _ok(c) else ([], [])
    score = (fit_score(probs), max(FIT, key=lambda k: probs.get(k, 0.0))) if probs is not None else (None, None)
    return {"employeeId": eid, "fitScore": score[0], "fitLabel": score[1], "reasons": reasons, "unmet": unmet}


def rule_key(c: dict, f: dict) -> tuple:
    """규칙 정렬: 못 맞춘 조건(투입 가능·경력) 적은 순 → 투입 가능 시작이 이른 순 (없으면 뒤) → 경력 많은 순"""
    a, years, start = f.get("availability"), c.get("careerYears"), c.get("availableFrom")
    miss = (bool(a) and not (start and start <= a["to"])) + (bool(f.get("minCareerYears")) and not (years is not None and years >= f["minCareerYears"]))
    return miss, start or "9999-99", -(years or 0)


def rank(req: dict) -> dict:
    """후보 목록 → {ranked, method}. 받은 후보는 하나도 빼지 않는다."""
    check(req)
    cands = req["candidates"]
    ok = [i for i, c in enumerate(cands) if _ok(c)]
    judged, rest = ok[:MAX_JUDGED], [i for i in range(len(cands)) if i not in set(ok[:MAX_JUDGED])]
    as_is = {"ranked": [_row(req, c, None) for c in cands], "method": "fallback"}
    if req["query"].get("intent") not in TARGET_INTENTS or not judged:
        return as_is
    if not has_competency(req["query"]):          # 투입 가능·경력만 있는 질문: Jev 없이 규칙 (판정 근거가 없어 호출만 늘어남)
        f = req["query"].get("filters") or {}
        order = sorted(ok, key=lambda i: rule_key(cands[i], f))                 # 안정 정렬: 같으면 BE 순서
        return {"ranked": [_row(req, cands[i], None) for i in order] + [_row(req, cands[i], None) for i in range(len(cands)) if i not in set(ok)],
                "method": "rule"}
    try:
        probs = judge(req, [cands[i] for i in judged])
    except JevError:
        return as_is
    order = sorted(range(len(judged)), key=lambda k: -fit_score(probs[k]))      # 안정 정렬: 같으면 BE 순서
    return {"ranked": [_row(req, cands[judged[k]], probs[k]) for k in order] + [_row(req, cands[i], None) for i in rest],
            "method": "jev"}
