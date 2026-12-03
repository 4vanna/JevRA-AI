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

import math
import statistics as st
import time
from datetime import date

import judge
import rank
from judge import JevError
from judge import call as jev_call

FACT = {"skillIds": "기술", "clientIds": "고객사", "roleIds": "역할", "domainIds": "도메인", "projectIds": "프로젝트"}
FIT = {"적합": "적합하다", "일부 적합": "일부만 적합하다", "부적합": "적합하지 않다"}
ASK = "「{label}」에 이 후보는 얼마나 적합한가? 후보 근거에 적힌 것만 보고 판단한다.\n후보 근거:\n{evidence}"
TOP = 10            # 추천(카드·관계 그래프 하이라이트) 최대 인원. 나머지는 산점도 회색 점
NO_RANK = ("project_review", "skill_distribution", "growth_check")   # 집계·성장 확인: 사람 순위 없음 (화면이 셈·평균 비교)
NOISE, MIN_SNR, MIN_SD = 0.02, 3.0, 0.02    # 노이즈 = 같은 질문 3회 반복의 표준편차 (실험 2026-12-03: 0.008~0.033)
def _ym(d) -> str | None:
    return str(d)[:7] if d else None


def career_label(f: dict) -> str:
    """경력 조건 → 경력 7~15년 · 경력 15년 이상 · 경력 7년 미만"""
    lo, hi = f.get("minCareerYears"), f.get("maxCareerYears")
    return f"경력 {lo:g}~{hi:g}년" if lo is not None and hi is not None else f"경력 {lo:g}년 이상" if lo is not None else f"경력 {hi:g}년 미만"


def candidate(d: dict, asked_at: str) -> dict:
    """BE 사람별 상세(employee-detail) → rank.py 후보 모양. 투입 가능 = 진행 중 프로젝트 중 가장 늦은 종료 (없으면 지금, 종료 미정이면 모름)"""
    projects = [{"projectId": p.get("projectId"), "roleIds": p.get("roleIds") or [], "skillIds": p.get("skillIds") or [],
                 "start": _ym(p.get("start")), "end": _ym(p.get("end"))} for p in d.get("projects") or []]
    now = asked_at[:7]
    busy = [p["end"] for p in projects if p["start"] and p["start"] <= now and (not p["end"] or p["end"] >= now)]
    avail = None if any(e is None for e in busy) else (max(busy) if busy else now)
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
                out.append({"field": r["field"], "ids": list(r["standardIds"]), "label": r["text"], "kind": "요구" if r.get("vague") else FACT[r["field"]]})
            seen |= set(r["standardIds"])
    for field, kind in FACT.items():              # 되묻기 보기를 고른 응답은 resolved 가 비어 filters 에만 조건이 있음
        if ids := [i for i in f.get(field) or [] if i not in seen]:
            out.append({"field": field, "ids": ids, "label": ", ".join(map(rank.name, ids)), "kind": kind})
    if s := t.get("similarToProjectId"):
        n = rank.name(s)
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
    questions = {f"q{i}": {"type": "choice", "criteria": FIT,
                           "instructions": ASK.format(label=c["label"], evidence=rank.candidate_text(x, rank.evidence(x, q, req["askedAt"]), q))}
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
