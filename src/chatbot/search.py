"""사람 찾기 도구 search_people (#119): 질문 해석 조건(filters·target)으로 사람별 상세를 거른다. 네트워크·LLM 호출 없음

    데이터    backend.search(filters, target) 가 돌려주는 {candidates, projects?, askedAt?} (가짜 모드는 JEVRA_PEOPLE_PATH)
              실제 백엔드(#141)면 BE 가 이미 거른 결과 {candidates, applied, unapplied, notes, filtered} → 다시 거르지 않고 동명이인만 확인
              candidates = 서버 사람별 상세 모양 [{employeeId, name?, careerYears, skills: [{skillId}], projects: [...]}]
    조건      기술·고객사·도메인·프로젝트 ID 는 모두(AND), 역할은 하나 이상(OR), personSkills 는 그룹 안 OR·그룹 간 AND
              anyOf = [{칸: [ID…]}] 모호한 조건 하나 = 묶음 하나. 묶음 안 ID 중 하나라도 있으면 만족, 묶음끼리는 AND
              memberSkillIds (기술 조건과 같은 이름의 보유기술 ID 들, query.py 가 붙임) 는 skills[] 의 MS ID 중 하나 이상
              직무·스킬셋·자격증·직급·팀은 가짜 데이터에 칸이 없어 거르지 않고 unapplied 로 알린다 (오류로 끝내지 않음, #138)
              sameProject 면 한 프로젝트 안에서 프로젝트 조건을 다 만족 (보유기술로 대신하지 않음)
    시기      period·projectStatus·비슷한 프로젝트(고객사·도메인 공유)는 해당하는 프로젝트만 골라 판단. 종료일 없음 = 진행 중
              availability = 그 기간에 겹치는 프로젝트가 없는 사람. 이력이 없거나 시작일 없는 프로젝트가 있으면 확인 불가로 제외 (notes)
    범위      AI 는 범위를 거르지 않는다. 보이는 직원은 BE 가 로그인 권한(토큰)으로 정해 보낸다 (#147)
              myTeam: true (단기 지원) = 질문한 사람의 팀원만. BE 가 토큰으로 거름, 팀이 없으면 BE 400 NO_TEAM. 가짜 모드는 unapplied
    결과      {status: ok, candidates: 사번 순 전원 (0명도 ok), applied: 실제로 거른 조건, unapplied: [{field, reason}], notes}
              applied = args 에서 unapplied 칸만 뺀 것 (실제 백엔드는 BE 가 준 applied). 모르는 칸·잘못된 값은 error
    기준일    args.askedAt (질문 날짜, 없으면 오늘): 끝난·진행 중 프로젝트 판단. 실제 백엔드에도 그대로 보낸다
    되묻기    {status: ask, ask: {about, question, options}} (#137, 에이전트가 clarify 로 되묻고 고른 보기로 이어서 실행)
              동명이인: 이름(employeeName) 검색이 여러 명 → 보기 = 사람 (고르면 에이전트가 그 사번으로 다시 검색)
              기준 프로젝트의 고객사·도메인을 못 찾음 → 보기 없이 기타(직접 입력)만
              데이터가 잘못된 사람은 그 사람만 빼고 notes 로 알린다 (사번 없음·중복은 error)
"""
from __future__ import annotations

import copy
import datetime as dt
import math
import re

from src.chatbot import backend
from src.chatbot.project_period import project_status

ID_FIELDS = ("skillIds", "roleIds", "domainIds", "clientIds", "projectIds")
UNSUPPORTED = {"jobIds": "직무", "skillsetIds": "스킬셋", "certificationIds": "자격증", "jobGradeIds": "직급", "teamIds": "팀",
               "myTeam": "내 팀"}
# 가짜 데이터(사람별 상세)에 칸이 없음 → 거르지 않고 unapplied (실제 백엔드는 BE 가 거를 수 있는 건 거름)
FILTERS = {*ID_FIELDS, *UNSUPPORTED, "memberSkillIds", "personSkills", "minCareerYears", "maxCareerYears", "careerScope",
           "availability", "period", "projectStatus", "sameProject", "anyOf"}
OPEN_END = "9999-12"        # 종료일 없음 = 진행 중
SAME_NAME_OPTIONS = 3       # 동명이인 되묻기 보기 수 (+ 기타)


def _month(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])(?:-\d{2})?", value) or value.startswith("0000"):
        raise ValueError(f"날짜는 YYYY-MM 또는 YYYY-MM-DD 여야 합니다: {value!r}")
    if len(value) == 10:
        dt.date.fromisoformat(value)
    return value[:7]


def _span(value) -> tuple[str, str]:
    if not isinstance(value, dict) or set(value) != {"from", "to"}:
        raise ValueError("기간에는 from, to 가 필요합니다.")
    start, end = _month(value["from"]), _month(value["to"])
    if start > end:
        raise ValueError("기간의 시작이 종료보다 늦습니다.")
    return start, end


def _ids(value) -> set[str]:
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise ValueError("ID 조건은 비어 있지 않은 문자열의 목록이어야 합니다.")
    return set(value)


def _validate(args) -> tuple[dict, dict]:
    if not isinstance(args, dict) or set(args) - {"filters", "target", "askedAt"}:
        raise ValueError("지원하지 않는 검색 인자입니다.")
    if args.get("askedAt") is not None:
        _month(args["askedAt"])
    f, t = args.get("filters") or {}, args.get("target") or {}
    if not isinstance(f, dict) or set(f) - FILTERS:
        raise ValueError("지원하지 않는 검색 조건입니다.")
    if not isinstance(t, dict) or set(t) - {"employeeName", "similarToProjectId"}:
        raise ValueError("지원하지 않는 검색 대상입니다.")
    for key in (*ID_FIELDS, *(k for k in UNSUPPORTED if k != "myTeam"), "memberSkillIds"):
        if key in f:
            _ids(f[key])
    if "anyOf" in f:
        if not isinstance(f["anyOf"], list) or any(not isinstance(g, dict) or not g or set(g) - set(ID_FIELDS)
                                                   or not all(_ids(v) for v in g.values()) for g in f["anyOf"]):
            raise ValueError("anyOf 는 {ID 칸: [ID…]} 묶음의 목록이어야 합니다.")
    if "personSkills" in f:
        if not isinstance(f["personSkills"], list):
            raise ValueError("personSkills 는 OR 조건 그룹의 목록입니다.")
        for group in f["personSkills"]:
            if not _ids(group):
                raise ValueError("빈 OR 조건은 쓸 수 없습니다.")
    for key in ("minCareerYears", "maxCareerYears"):
        if key in f and (isinstance(f[key], bool) or not isinstance(f[key], (int, float))
                         or not math.isfinite(f[key]) or f[key] < 0):
            raise ValueError("경력은 0 이상의 유한한 숫자여야 합니다.")
    if f.get("minCareerYears", 0) >= f.get("maxCareerYears", math.inf):                  # 상한은 미만이라 같으면 빈 범위
        raise ValueError("경력 범위가 잘못되었습니다.")
    if f.get("careerScope", "total") != "total":
        raise ValueError("지금은 전체 경력(total)만 지원합니다.")
    if "sameProject" in f and not isinstance(f["sameProject"], bool):
        raise ValueError("sameProject 는 true / false 입니다.")
    if "myTeam" in f and f["myTeam"] is not True:
        raise ValueError("myTeam 은 true 만 씁니다.")
    if "projectStatus" in f and f["projectStatus"] not in ("ended", "ongoing"):
        raise ValueError("projectStatus 는 ended 또는 ongoing 입니다.")
    for key in ("availability", "period"):
        if key in f:
            _span(f[key])
    if any(not isinstance(v, str) or not v.strip() for v in t.values()):
        raise ValueError("검색 대상은 비어 있지 않은 문자열이어야 합니다.")
    return f, t


def _check_person(p: dict) -> None:
    """사람 한 명의 상세가 계약 모양인지. 틀리면 ValueError (그 사람만 뺀다)"""
    if not isinstance(p.get("projects"), list) or any(not isinstance(r, dict) or not r.get("projectId") for r in p["projects"]):
        raise ValueError("projects 와 projectId 가 필요합니다.")
    if not isinstance(p.get("skills") or [], list) or any(not isinstance(s, dict) for s in p.get("skills") or []):
        raise ValueError("skills 는 [{skillId}] 목록이어야 합니다.")
    for r in p["projects"]:
        for key in ("skillIds", "roleIds", "domainIds", "clientIds"):
            _ids(r.get(key) or [])
        start = _month(r["start"]) if r.get("start") else None
        if start and r.get("end") and start > _month(r["end"]):
            raise ValueError("프로젝트 시작이 종료보다 늦습니다.")


def _end(r: dict) -> str:
    return _month(r["end"]) if r.get("end") else OPEN_END


def _values(person: dict, records: list[dict]) -> dict[str, set]:
    """조건 칸별로 그 사람이 가진 ID. 기술은 보유기술(skills[] 의 S ID) + 프로젝트 기술"""
    held = {s.get("skillId") for s in person.get("skills") or [] if s.get("skillId")}
    out = {key: set() for key in ID_FIELDS}
    out["skillIds"] = {i for i in held if not i.startswith("MS")}
    for r in records:
        out["projectIds"].add(r["projectId"])
        for key in ("skillIds", "roleIds", "domainIds", "clientIds"):
            out[key].update(r.get(key) or [])
    return out


def _matches(values: dict[str, set], f: dict) -> bool:
    for key in ID_FIELDS:
        wanted = set(f.get(key) or [])
        if key == "roleIds":
            if wanted and not wanted & values[key]:
                return False
        elif not wanted <= values[key]:
            return False
    if not all(any(set(ids) & values[key] for key, ids in group.items()) for group in f.get("anyOf") or []):
        return False
    return all(set(group) & values["skillIds"] for group in f.get("personSkills") or [])


def _member_skill(person: dict, f: dict) -> bool:
    """memberSkillIds = 기술 조건과 같은 이름의 보유기술 ID 들 (같은 기술의 다른 이름) → 하나라도 있으면 만족"""
    wanted = set(f.get("memberSkillIds") or [])
    return not wanted or bool(wanted & {s.get("skillId") for s in person.get("skills") or []})


def search(args, candidates, *, projects=(), asked_at=None) -> dict:
    """사람별 상세를 그대로 두고 조건에 맞는 사람 전원을 돌려준다. 정상 0명과 실행 실패를 구분한다."""
    try:
        f, target = _validate(args)
        return _search(args, candidates, projects=projects, asked_at=asked_at, filters=f, target=target)
    except ValueError as e:
        return {"status": "error", "kind": "request", "error": str(e)}


def _search(args, candidates, *, projects, asked_at, filters, target) -> dict:
    """검증한 조건으로 검색한다. public search와 run 모두 검증을 한 번만 거친다."""
    f = filters
    try:
        if not isinstance(candidates, list):
            raise ValueError("candidates 는 목록이어야 합니다.")
        people, seen, bad = [], set(), 0
        for p in candidates:
            if not isinstance(p, dict) or not isinstance(p.get("employeeId"), str) or not p["employeeId"] or p["employeeId"] in seen:
                raise ValueError("후보 사번이 없거나 중복되었습니다.")
            seen.add(p["employeeId"])
            try:
                _check_person(p)
            except ValueError:
                bad += 1
                continue
            people.append(p)
        reference = None
        if pid := target.get("similarToProjectId"):
            reference = next((r for r in [*projects, *(r for p in people for r in p["projects"])] if r.get("projectId") == pid), None)
            if reference is None or not (reference.get("clientIds") or reference.get("domainIds")):
                return {"status": "ask", "applied": copy.deepcopy(args),
                        "ask": {"about": "project", "question": "기준 프로젝트의 고객사·도메인을 찾지 못했어요. 비교할 다른 프로젝트를 알려 주세요.",
                                "options": []}}
        now = _month(args.get("askedAt") or asked_at or dt.date.today().isoformat())
        found, unknown = [], 0
        for person in people:
            if target.get("employeeName") and target["employeeName"].strip().casefold() not in (
                    person["employeeId"].casefold(), str(person.get("name") or "").strip().casefold()):
                continue
            years = person.get("careerYears")
            if "minCareerYears" in f or "maxCareerYears" in f:
                if isinstance(years, bool) or not isinstance(years, (int, float)) or not math.isfinite(years):
                    continue
                if not f.get("minCareerYears", 0) <= years < f.get("maxCareerYears", math.inf):   # 하한 이상·상한 미만 (질문 해석·"N년 미만" 표시와 같게, #165)
                    continue
            records = person["projects"]
            if "availability" in f:
                a, b = _span(f["availability"])
                if not records or any(not r.get("start") for r in records):
                    unknown += 1
                    continue
                if any(_month(r["start"]) <= b and _end(r) >= a for r in records):
                    continue
            if reference:
                records = [r for r in records if any(set(r.get(k) or []) & set(reference.get(k) or []) for k in ("clientIds", "domainIds"))]
            if f.get("projectStatus") in ("ended", "ongoing"):
                records = [r for r in records if project_status(r, now) == f["projectStatus"]]
            if "period" in f:
                a, b = _span(f["period"])
                records = [r for r in records if r.get("start") and _month(r["start"]) <= b and _end(r) >= a]
            if (reference or "period" in f or f.get("projectStatus")) and not records:
                continue
            if not _member_skill(person, f):
                continue
            if f.get("sameProject"):
                matched = any(_matches(_values({**person, "skills": []}, [r]), f) for r in records)
            else:
                matched = _matches(_values(person, records), f)
            if matched:
                found.append(person)
        notes = []
        if unknown:
            notes.append(f"투입 가능 여부를 확인할 수 없는 {unknown}명을 제외했습니다.")
        if bad:
            notes.append(f"상세 데이터 형식이 잘못된 {bad}명을 제외했습니다.")
        return _result(args, target, found, notes, [{"field": k, "reason": "UNSUPPORTED"} for k in UNSUPPORTED if f.get(k)])
    except ValueError as e:
        return {"status": "error", "kind": "request", "error": str(e)}


def _result(args: dict, target: dict, found: list, notes: list, unapplied: list) -> dict:
    """사번 순 결과. applied = args 에서 못 거른 칸만 뺀 것. 이름 검색이 여러 명이면 되묻기 (#137)"""
    found = sorted(found, key=lambda p: p["employeeId"])
    skip = {u["field"] for u in unapplied}
    applied = {**copy.deepcopy(args), "filters": {k: copy.deepcopy(v) for k, v in (args.get("filters") or {}).items() if k not in skip}}
    if (name := target.get("employeeName")) and len(found) > 1:
        return {"status": "ask", "applied": applied, "unapplied": unapplied, "notes": notes,
                "ask": {"about": "person", "question": f"「{name}」 이름의 구성원이 {len(found)}명이에요. 어느 분인가요?",
                        "options": [{"label": f"{p.get('name') or p['employeeId']} ({p['employeeId']})", "employeeId": p["employeeId"]}
                                    for p in found[:SAME_NAME_OPTIONS]]}}
    return {"status": "ok", "candidates": copy.deepcopy(found), "applied": applied, "unapplied": unapplied, "notes": notes}


def run(args: dict, prev: dict) -> dict:
    """도구 진입점. 사람별 상세는 backend.search() 에서 가져온다."""
    try:
        f, target = _validate(args)
        data = backend.search(args.get("filters") or {}, args.get("target") or {}, args.get("askedAt"))
    except ValueError as e:
        return {"status": "error", "kind": "request", "error": str(e)}
    except backend.BackendError as e:                          # code: BE 오류 code (NO_TEAM 이면 에이전트가 NO_TEAM 안내)
        return {"status": "error", "kind": e.kind, "error": str(e), **({"code": e.code} if e.code else {})}
    if not isinstance(data, dict):
        return {"status": "error", "kind": "request", "error": "사람별 상세 응답은 {candidates, ...} 객체여야 합니다."}
    if data.get("filtered"):                                   # 실제 백엔드가 거른 결과: 다시 거르지 않음
        unapplied = [u for u in data.get("unapplied") or [] if isinstance(u, dict) and isinstance(u.get("field"), str)]
        out = _result(args, args.get("target") or {}, data.get("candidates") or [], list(data.get("notes") or []), unapplied)
        return {**out, "applied": data["applied"] if isinstance(data.get("applied"), dict) else out["applied"]}   # BE 가 실제로 거른 조건
    return _search(args, data.get("candidates"), projects=data.get("projects") or [],
                   asked_at=data.get("askedAt"), filters=f, target=target)
