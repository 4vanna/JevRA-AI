"""조건별 Jev 적합도 → 산점도 축·순위 (프로토타입)

    조건      질문 해석(query.py)의 기술·고객사·도메인·역할·프로젝트 + 경력·투입 시점
              모호한 조건("결제 시스템 설계 경험")은 query.py 가 관련 표준 ID 여러 개로 연결해 둠 (vague) → 한 조건 "요구"
              직무·스킬셋("개발자")은 찾는 대상을 가리키는 일반어라 뺌 (검색에서 이미 걸렀음)
    Jev       조건마다 1번에 후보 전원: 「{조건}」에 이 후보는 얼마나 적합한가? → 적합 / 일부 적합 / 부적합
              축 값 = P(적합) 그대로 (계산식·가중치 없음). 질문 원문은 넣지 않음 (조건마다 독립 판단)
    축        후보 간 표준편차가 노이즈의 MIN_SNR배 이상인 조건 중 표준편차 상위 2개
    추천      추천도 높은 순 상위 TOP(10)명 = 카드·관계 그래프 하이라이트, 나머지는 산점도 회색 점
    순위      추천도 = 1 - ((1,1)까지 유클리드 거리)/√축 수, 높은 순. 축 1개면 = 그 조건 P(적합) (산점도 없음) / 0개: 검색 순서

응답에 쓴 프롬프트(LLM·Jev)와 원본 답을 모두 담는다 (prompts · jev.calls).
"""
from __future__ import annotations

import collections
import functools
import math
import statistics as st
import time
from datetime import date

import judge
from judge import JevError, _by_id
from judge import call as jev_call
from preprocess import _standard

FACT = {"skillIds": "기술", "memberSkillIds": "기술", "clientIds": "고객사", "roleIds": "역할", "domainIds": "도메인", "projectIds": "프로젝트"}
FIT = {"적합": "적합하다", "일부 적합": "일부만 적합하다", "부적합": "적합하지 않다"}
ASK = "「{label}」에 이 후보는 얼마나 적합한가? 후보 근거에 적힌 것만 보고 판단한다.\n후보 근거:\n{evidence}"
TOP = 10            # 추천(카드·관계 그래프 하이라이트) 최대 인원. 나머지는 산점도 회색 점
NO_RANK = ("project_review", "skill_distribution", "growth_check")   # 집계·성장 확인: 사람 순위 없음 (화면이 셈·평균 비교)
NOISE, MIN_SNR, MIN_SD = 0.02, 3.0, 0.02    # 노이즈 = 같은 질문 3회 반복의 표준편차 (choice 2026-12-03: 0.008~0.033)
# Noul 재측정 2026-12-04 (eval/evaluate_tool.py noise, 5질문 170쌍): 평균 0.007 · 상위 10% 0.014 · 최대 0.031 → 0.02 유지 (상위 10%보다 넉넉)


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
        started = bool(start) and start[:7] <= now                  # search.py·aggregate.py 와 같은 판단 (월 단위, #138)
        ended, ongoing = started and bool(end) and end[:7] < now, started and (not end or end[:7] >= now)
        if status == "ended" and not ended or status == "ongoing" and not ongoing:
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


def candidate(d: dict, asked_at: str) -> dict:
    """BE 사람별 상세(employee-detail) → 후보 모양. 투입 가능 = 진행 중 프로젝트 중 가장 늦은 종료월의 다음 달
    (없으면 기준월, 종료 미정이면 모름). 검색이 종료월을 포함([start, end])하므로 그다음 달부터 (BE 와 같은 기준)"""
    projects = [{"projectId": p.get("projectId"), "roleIds": p.get("roleIds") or [], "skillIds": p.get("skillIds") or [],
                 **{k: p[k] or [] for k in ("clientIds", "domainIds") if k in p},       # BE 값 (없으면 evidence가 표준 목록으로)
                 "start": _ym(p.get("start")), "end": _ym(p.get("end"))} for p in d.get("projects") or []]
    now = asked_at[:7]
    busy = [p["end"] for p in projects if p["start"] and p["start"] <= now and (not p["end"] or p["end"] >= now)]
    nxt = lambda ym: f"{int(ym[:4]) + int(ym[5:7]) // 12}-{int(ym[5:7]) % 12 + 1:02d}"
    avail = None if any(e is None for e in busy) else (nxt(max(busy)) if busy else now)
    return {"employeeId": d.get("employeeId"), "careerYears": d.get("careerYears"), "availableFrom": avail,
            "memberSkillIds": [s["skillId"] for s in d.get("skills") or [] if str(s.get("skillId", "")).startswith("MS")],
            "projects": projects}


def base_conditions(q: dict) -> list[dict]:
    """질문 해석 → 표준 조건·경력·투입 시점 (LLM 없음)"""
    from query import member_skill_ids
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
                seen.update(m for s in r["standardIds"] for m in member_skill_ids().get(s, []))
    for field, kind in FACT.items():              # 되묻기 보기를 고른 응답은 resolved 가 비어 filters 에만 조건이 있음
        if ids := [i for i in f.get(field) or [] if i not in seen]:
            out.append({"field": field, "ids": ids, "label": ", ".join(map(name, ids)), "kind": kind})
            if field == "skillIds":
                seen.update(m for s in ids for m in member_skill_ids().get(s, []))
    if s := t.get("similarToProjectId"):
        n = name(s)
        wa = "과" if "가" <= n[-1:] <= "힣" and (ord(n[-1]) - 0xAC00) % 28 else "와"
        out.append({"field": "similarToProjectId", "ids": [s], "label": f"{n}{wa} 비슷한 경험", "kind": "비슷한 경험"})
    if (lo := f.get("minCareerYears")) is not None or f.get("maxCareerYears") is not None:
        out.append({"field": "minCareerYears", "ids": [], "label": career_label(f), "kind": "경력"})
    if a := f.get("availability"):
        out.append({"field": "availability", "ids": [], "label": f"{a['to']}까지 투입 가능", "kind": "투입 가능"})
    return out


def conditions(req: dict, log: list) -> list[dict]:
    """평가할 조건 = 질문 해석의 조건 (모호한 조건은 chat 에서 이미 관련 표준 ID로 resolved 에 들어 있음) + 경력·투입 시점"""
    q = req["query"]
    out = base_conditions(q)
    for i, c in enumerate(out):
        c.update(key=f"c{i}", method="jev")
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


def pick_axes(conds: list[dict], rows: list[dict]) -> list[dict]:
    """노이즈의 MIN_SNR배 이상 갈리는 조건 중 표준편차 상위 2개"""
    out = []
    for c in conds:
        vals = [r["scores"][c["key"]]["value"] for r in rows if r["scores"][c["key"]]["value"] is not None]
        sd = st.pstdev(vals) if len(vals) > 1 else 0
        if sd >= MIN_SD and sd >= MIN_SNR * NOISE:
            out.append({"key": c["key"], "label": c["label"], "unit": "점수", "sd": round(sd, 3), "noise": NOISE, "snr": round(sd / NOISE, 1)})
    return sorted(out, key=lambda a: -a["sd"])[:2]


def order(rows: list[dict], axes: list[dict]) -> None:
    """추천도 = 1 - (축 값 점에서 (1,…,1)까지 유클리드 거리) / √축 수. 축 값 = P(적합) 그대로 (정규화 안 함, 1이면 그 조건 완전 적합)
    추천도 높은 순 (같으면 BE 순서). 축 0개면 검색 순서, 추천도 없음. 제자리 정렬·rank 부여"""
    ks = [a["key"] for a in axes]
    for r in rows:
        r["axisRaw"] = {k: r["scores"][k]["value"] for k in ks}
        r["axis"] = {k: r["axisRaw"][k] or 0 for k in ks}          # 판정 실패(None)는 0으로 본다
        d = math.dist(list(r["axis"].values()), [1.0] * len(ks)) if ks else None
        r.update(dist=None if d is None else round(d, 3),
                 recommend=None if d is None else round(1 - d / math.sqrt(len(ks)), 3), failed=[], unknown=[])
    if ks:
        rows.sort(key=lambda r: r["dist"])                          # 안정 정렬: 같으면 BE 순서
    for i, r in enumerate(rows):
        r["rank"] = i + 1


def score(req: dict) -> dict:
    """{question, askedAt, query(챗봇 응답), details(BE 사람별 상세)} → 조건별 Jev 적합도·축·순위와 쓴 프롬프트 전부"""
    if (req.get("query") or {}).get("intent") in NO_RANK:
        return {"aggregate": "none", "axes": [], "conditions": [], "ranked": [], "prompts": [], "jev": {"calls": []}}
    asked = req.get("askedAt") or date.today().isoformat()
    req = {**req, "askedAt": asked}
    cands = [candidate(d, asked) for d in req.get("details") or [] if d.get("employeeId")]
    log, calls = [], []
    conds = conditions(req, log)
    rows = [{"employeeId": x["employeeId"], "scores": {}} for x in cands]
    for c in conds:
        got = judge_condition(c, req, cands, calls)
        for r in rows:
            r["scores"][c["key"]] = got.get(r["employeeId"]) or {"value": None}
    axes = pick_axes(conds, rows) if rows else []
    order(rows, axes)
    return {"aggregate": "distance" if len(axes) == 2 else "single" if axes else "none", "axes": axes,
            "rule": {"noise": NOISE, "minSnr": MIN_SNR, "minSd": MIN_SD, "top": TOP, "value": "P(적합)", "recommend": "1 - dist((1,1)) / sqrt(축 수)"},
            "conditions": conds, "ranked": rows, "prompts": log, "jev": {"model": "jev", "calls": calls}}
