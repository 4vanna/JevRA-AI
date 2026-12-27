"""항목별 평가 도구 (evaluate_candidates, #171): 후보마다 조건별 축 값(등급 + 관련 프로젝트 수, 0~1) → 축 2개 → 추천 순위.
Jev·LLM 호출 없음 (같은 질문·같은 데이터면 같은 순위).

    조건      score.base_conditions: 기술·고객사·도메인·역할·프로젝트·모호한 요구·비슷한 경험·경력·투입 시점
              직무·스킬셋("개발자")은 찾는 대상을 가리키는 일반어라 뺌
    관련 행   score.evidence 의 프로젝트(수행 시기·끝남/진행 중 조건 반영) 중 그 조건에 맞는 행 수 n
              ID 조건: 프로젝트·기술·역할·고객사·도메인 ID 중 하나라도 / 비슷한 경험: 기준 프로젝트이거나 고객사·도메인 공유
    등급      하·중·상 (K = 3). 기술 조건은 같은 이름 보유기술의 숙련도(BE currentSkills.proficiency)가 있으면 그것,
              없으면 grade.proficiency(전체 경력, n) — 데이터 생성(generator)과 같은 규칙 (src/grade.py)
    축 값     (등급 순번 + (n + t / (같은 등급·같은 n 중 최대 t + 1)) / (같은 등급 중 최대 n + 1)) / K
              → 하 0~0.33 · 중 0.33~0.67 · 상 0.67~1. t = 전체 프로젝트 행 수 (수행 시기 조건 반영)
              등급 → 관련 프로젝트 수 → 전체 프로젝트 수 순 (뒤 기준은 앞 기준 한 칸을 넘지 않아 순서가 뒤집히지 않음)
              경력 조건 = 경력 / 후보 중 최대 경력 · 투입 가능 조건 = 기간 안에 투입 가능 1, 아니면 0 (모르면 None)
    축        후보 간 표준편차가 0보다 큰 조건 중 큰 순 2개 (축 고르기와 순위가 같은 값에서 나옴)
              하나뿐이면 x = 전체 경력(조건 key "career" 를 덧붙임), y = 그 조건. 화면은 축이 2개면 산점도
    순위      추천도 = 1 - (축 값 점에서 (1,…,1)까지 거리)/√축 수 높은 순 (경력 축은 추천도에서 뺌 → 조건 1개면 그 조건 값), 같으면 경력 순
              축 0개면 경력 순 (추천도 없음). 축 값이 None 인 사람은 순위 없이 뒤에. 추천 = 순위 TOP 이내

결과 모양: agent.py "결과 모양"의 ranked (Jev 때와 같은 칸). 화면용으로 조건의 field·ids, axisStats(축 근거, snr 은 None)·
recommend(추천도)·notes, 행마다 detail {조건 key: {grade 하·중·상, rows 관련 행 수, total 전체 행 수}} (설명용) 을 더 담는다.
"""
from __future__ import annotations

import collections
import math
import statistics as st
from datetime import date

from src.chatbot.query import member_skill_ids
from src.grade import PROFICIENCY, proficiency   # noqa: E402
from src.chatbot.score import TOP, base_conditions, busy_in, candidate, evidence, project_links, project_reference   # noqa: E402

K = len(PROFICIENCY)
CAREER = {"key": "career", "label": "경력", "kind": "경력", "field": "careerYears", "ids": []}   # 조건 1개일 때 x 축


def related(projects: list[dict], cond: dict, records: list[dict] | None = None) -> int:
    """조건에 맞는 프로젝트 행 수"""
    ids = set(cond["ids"])
    if cond["field"] == "similarToProjectId":
        ref = cond["ids"][0]
        reference = project_reference(ref, records if records is not None else projects, project_links())
        return sum(p.get("projectId") == ref or any(set(p[k]) & set(reference[k]) for k in ("clientIds", "domainIds")) for p in projects)
    return sum(bool(ids & {p.get("projectId"), *(p.get("skillIds") or []), *(p.get("roleIds") or []),
                           *p["clientIds"], *p["domainIds"]}) for p in projects)


def grade_of(cond: dict, person: dict, c: dict, n: int) -> int:
    """등급 순번 0 하 · 1 중 · 2 상. 기술 조건은 같은 이름 보유기술의 기록된 숙련도(1~3) 우선"""
    held = {s.get("skillId"): s.get("proficiency") for s in person.get("skills") or []}
    recorded = [held[m] for s in cond["ids"] for m in member_skill_ids().get(s, []) if held.get(m) in (1, 2, 3)]
    if cond["field"] == "memberSkillIds":
        recorded += [held[m] for m in cond["ids"] if held.get(m) in (1, 2, 3)]
    if recorded:
        return max(recorded) - 1
    return PROFICIENCY.index(proficiency(c.get("careerYears") or 0, n))


def axis_values(triples: list[tuple[int, int, int]]) -> list[float]:
    """(등급, 관련 행 n, 전체 행 t) → 0~1. 같은 등급 안 위치 = (n + t / (같은 (등급, n) 최대 t + 1)) / (그 등급 최대 n + 1)"""
    top_n, top_t = collections.defaultdict(int), collections.defaultdict(int)
    for g, n, t in triples:
        top_n[g], top_t[g, n] = max(top_n[g], n), max(top_t[g, n], t)
    return [round((g + (n + t / (top_t[g, n] + 1)) / (top_n[g] + 1)) / K, 4) for g, n, t in triples]


def career_values(cands: list[dict]) -> list[float | None]:
    years = [c.get("careerYears") if isinstance(c.get("careerYears"), (int, float)) else None for c in cands]
    top = max((y for y in years if y is not None), default=0)
    return [None if y is None else round(y / top, 3) if top else 0.0 for y in years]


def fill(cond: dict, q: dict, asked: str, people: list[dict], cands: list[dict], rows: list[dict], career: list) -> None:
    """조건 하나 → 사람마다 scores[key] (0~1 | None), detail[key]"""
    key = cond["key"]
    if cond["kind"] == "경력":
        for r, v in zip(rows, career):
            r["scores"][key] = v
        return
    if cond["field"] == "availability":
        want = (q.get("filters") or {})["availability"]
        for r, c in zip(rows, cands):                     # 그 기간에 참여하는 프로젝트가 없어야 투입 가능 (BE 검색과 같은 기준)
            busy = busy_in(c.get("projects") or [], want["from"][:7], want["to"][:7])
            r["scores"][key] = None if busy is None else float(not busy)
        return
    triples = []
    records = [p for c in cands for p in c.get("projects") or []]
    for person, c in zip(people, cands):
        ev = evidence(c, q, asked)
        n = related(ev, cond, records)
        triples.append((grade_of(cond, person, c, n), n, len(ev)))
    for r, v, (g, n, t) in zip(rows, axis_values(triples), triples):
        r["scores"][key] = v
        r["detail"][key] = {"grade": PROFICIENCY[g], "rows": n, "total": t}
    if cond.get("preferred"):
        # 경험이 없는 우대 기술에는 경력 등급만으로 점수를 주지 않는다.
        for r, person, (_, n, _) in zip(rows, people, triples):
            held = {s.get("skillId") for s in person.get("skills") or []}
            direct = cond["field"] == "memberSkillIds" and bool(held & set(cond["ids"]))
            if not n and not direct and not any(m in held for s in cond["ids"] for m in member_skill_ids().get(s, [])):
                r["scores"][key] = 0.0


def pick_axes(conds: list[dict], rows: list[dict]) -> tuple[list[str], list[dict]]:
    """→ (축 key 0~2개, 조건마다 {key, sd, snr, axis}). 후보 간 표준편차가 0보다 큰 조건 중 큰 순 2개"""
    stats = []
    for c in conds:
        vals = [r["scores"][c["key"]] for r in rows if r["scores"][c["key"]] is not None]
        sd = round(st.pstdev(vals), 3) if len(vals) > 1 else 0.0
        stats.append({"key": c["key"], "sd": sd, "snr": None, "axis": sd > 0})
    axes = [s["key"] for s in sorted((s for s in stats if s["axis"]), key=lambda s: -s["sd"])[:2]]
    for s in stats:
        s["axis"] = s["key"] in axes
    return axes, stats


def order(rows: list[dict], axes: list[str], career: list, preferred: tuple[str, ...] = ()) -> list[dict]:
    """순위 매기기. 축 값이 다 있는 사람만 순위, 나머지는 검색 순서로 뒤에 (rank None, 추천 안 함)"""
    keys = [k for k in axes if k != CAREER["key"]]                 # 경력 축은 x 로만 (추천도에서 뺌)
    x = {id(r): v or 0 for r, v in zip(rows, career)}
    scored, rest = [], []
    for r in rows:
        (scored if all(r["scores"].get(k) is not None for k in axes) else rest).append(r)
    for r in scored:
        d = math.dist([r["scores"][k] for k in keys], [1.0] * len(keys)) if keys else None
        r["recommend"] = None if d is None else round(1 - d / math.sqrt(len(keys)), 4)
    # 우대 경험 점수 → 기존 추천도 → 경력. 우대가 없는 후보도 순위에 남긴다.
    scored.sort(key=lambda r: (-sum(r["scores"].get(k) or 0 for k in preferred), -(r["recommend"] or 0), -x[id(r)]))
    for i, r in enumerate(scored):
        r["rank"], r["recommended"] = i + 1, i < TOP
    for r in rest:
        r["rank"], r["recommended"] = None, False
    return scored + rest


def run(args: dict, prev: dict) -> dict:
    q = args["query"]
    asked = args.get("askedAt") or date.today().isoformat()
    people = [d for d in prev["search_people"]["candidates"] if d.get("employeeId")]
    cands = [candidate(d, asked) for d in people]
    conds = [{"key": f"c{i}", **c} for i, c in enumerate(base_conditions(q))]
    notes = [] if conds else ["평가할 조건이 없어 경력 순으로 보여 줍니다."]
    rows = [{"employeeId": c["employeeId"], "scores": {}, "detail": {}} for c in cands]
    career = career_values(cands)
    for cond in conds:
        fill(cond, q, asked, people, cands, rows, career)
    axes, stats = pick_axes(conds, rows)
    if len(axes) == 1 and next(c for c in conds if c["key"] == axes[0])["kind"] != "경력":   # x = 경력, y = 그 조건
        conds.append(dict(CAREER))
        for r, v in zip(rows, career):
            r["scores"][CAREER["key"]] = v
        sd = st.pstdev([v for v in career if v is not None]) if sum(v is not None for v in career) > 1 else 0.0
        stats.append({"key": CAREER["key"], "sd": round(sd, 3), "snr": None, "axis": True})
        axes = [CAREER["key"], axes[0]]
    return {"status": "ok", "ranked": {"conditions": [{k: c[k] for k in ("key", "label", "kind", "field", "ids")} for c in conds],
                                       "rows": order(rows, axes, career, tuple(c["key"] for c in conds if c.get("preferred"))), "axes": axes, "axisStats": stats, "notes": notes}}
