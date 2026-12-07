"""분포 집계 도구 aggregate_capabilities (분기 ③ 점검·분포, JEV-192)

    입력  args = {"dimensions": [skill·role·domain·client·project·job], "askedAt"?: 질문 날짜 (끝난·진행 중 판단 기준, 없으면 오늘)}
          prev["search_people"]["candidates"] = 검색된 사람들 (서버 사람별 상세)
          prev["search_people"]["applied"]["filters"] = 검색에 실제로 쓴 조건 (프로젝트 조건을 여기서 읽음)
    출력  {"status": "ok", "bars": [{"dimension", "total", "rows": [{"id", "name", "count", "group"}]}]}
          화면은 트리맵: 네모 넓이 = count, group 이 같은 네모를 한 묶음으로 (group 이 None 이면 묶지 않음)
          count = 그 값을 가진 사람 수 (같은 사람은 한 번만), 많은 순. total = 센 사람 수
          group = 표준 목록의 분류. 기술은 종류(프로그래밍 언어·클라우드 …), 보유기술은 기술 분류, 고객사는 그룹(SK그룹 …)

    어느 기록을 세나
        프로젝트 조건(filters.projectIds·anyOf 의 projectIds · projectStatus)이 있으면  그 조건에 맞는 프로젝트 참여 기록만 (끝난 프로젝트 점검)
                                                                   기술 = 그 프로젝트에서 쓴 기술. 맞는 기록이 없는 사람은 total 에서 뺌
        없으면                                                     모든 프로젝트 기록, 기술 = 보유 기술(skills)
        job 은 사람 단위 값(candidates[].jobIds). 서버가 안 주면 빈 결과
"""
from __future__ import annotations

import collections
import datetime

PROJECT_FIELD = {"role": "roleIds", "domain": "domainIds", "client": "clientIds", "skill": "skillIds"}
GROUP_FIELD = {"skill": "kind", "member_skill": "category", "client": "group_name"}   # 표준 목록 섹션 → 트리맵 묶음 칸


def groups() -> dict[str, str]:
    """표준 ID → 트리맵 묶음 이름 (분류가 있는 섹션만)"""
    from preprocess import _standard
    st = _standard()
    return {r["id"]: r[f] for sec, f in GROUP_FIELD.items() for r in st.get(sec) or [] if r.get(f)}


def _records(person: dict, filters: dict, today: str) -> list[dict] | None:
    """세는 프로젝트 기록. 프로젝트 조건이 없으면 None (전부 + 보유 기술)"""
    ids = {*(filters.get("projectIds") or []), *(i for g in filters.get("anyOf") or [] for i in g.get("projectIds") or [])}
    status = filters.get("projectStatus")
    if not ids and not status:
        return None
    # search.py 와 같은 판단 (월 단위): 끝남 = 시작 ≤ 기준월 이고 종료 < 기준월 / 진행 중 = 시작 ≤ 기준월 ≤ 종료(없으면 진행 중)
    started = lambda p: bool(p.get("start")) and p["start"][:7] <= today
    ended = lambda p: started(p) and bool(p.get("end")) and p["end"][:7] < today
    ongoing = lambda p: started(p) and (not p.get("end") or p["end"][:7] >= today)
    return [p for p in person.get("projects") or []
            if (not ids or p.get("projectId") in ids)
            and (status != "ended" or ended(p)) and (status != "ongoing" or ongoing(p))]


def _values(person: dict, dim: str, records: list[dict] | None) -> set[str]:
    """한 사람이 그 차원에서 가진 ID (중복 없이)"""
    if dim == "job":
        return set(person.get("jobIds") or [])
    if dim == "skill" and records is None:
        return {s["skillId"] for s in person.get("skills") or [] if s.get("skillId")}
    projects = person.get("projects") or [] if records is None else records
    if dim == "project":
        return {p["projectId"] for p in projects if p.get("projectId")}
    return {x for p in projects for x in p.get(PROJECT_FIELD[dim]) or []}


def run(args: dict, prev: dict) -> dict:
    from agent import names              # agent 가 이 파일을 불러 도구로 등록하므로 순환을 피해 여기서
    dims = [d for d in dict.fromkeys(args.get("dimensions") or []) if d in PROJECT_FIELD or d in ("project", "job")]
    people = (prev.get("search_people") or {}).get("candidates") or []
    filters = ((prev.get("search_people") or {}).get("applied") or {}).get("filters") or {}
    today = (args.get("askedAt") or datetime.date.today().isoformat())[:7]
    counted = []                         # [(사람, 세는 기록)] 프로젝트 조건이 있으면 맞는 기록이 있는 사람만
    for p in people:
        records = _records(p, filters, today)
        if records is None or records:
            counted.append((p, records))
    n, g = names(), groups()
    bars = []
    for dim in dims:
        count = collections.Counter(x for p, records in counted for x in _values(p, dim, records))
        rows = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))
        bars.append({"dimension": dim, "total": len(counted), "rows": [{"id": i, "name": n.get(i, i), "count": c, "group": g.get(i)} for i, c in rows]})
    return {"status": "ok", "bars": bars}
