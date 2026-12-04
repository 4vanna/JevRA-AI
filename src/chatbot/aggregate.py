"""분포 집계 도구 aggregate_capabilities (분기 ③ 점검·분포, JEV-192)

    입력  args = {"dimensions": [skill·role·domain·client·project·job]}
          prev["search_people"]["candidates"] = 검색된 사람들 (서버 사람별 상세)
          prev["search_people"]["applied"]["filters"] = 검색에 실제로 쓴 조건 (프로젝트 조건을 여기서 읽음)
    출력  {"status": "ok", "bars": [{"dimension", "total", "rows": [{"id", "name", "count"}]}]}
          count = 그 값을 가진 사람 수 (같은 사람은 한 번만), 많은 순. total = 센 사람 수

    어느 기록을 세나 (local 클라이언트 services/chat.ts 의 집계를 옮김)
        프로젝트 조건(filters.projectIds · projectStatus)이 있으면  그 조건에 맞는 프로젝트 참여 기록만 (끝난 프로젝트 점검)
                                                                   기술 = 그 프로젝트에서 쓴 기술. 맞는 기록이 없는 사람은 total 에서 뺌
        없으면                                                     모든 프로젝트 기록, 기술 = 보유 기술(skills)
        job 은 사람 단위 값(candidates[].jobIds). 서버가 안 주면 빈 막대
"""
from __future__ import annotations

import collections
import datetime

PROJECT_FIELD = {"role": "roleIds", "domain": "domainIds", "client": "clientIds", "skill": "skillIds"}


def _records(person: dict, filters: dict, today: str) -> list[dict] | None:
    """세는 프로젝트 기록. 프로젝트 조건이 없으면 None (전부 + 보유 기술)"""
    ids, status = set(filters.get("projectIds") or []), filters.get("projectStatus")
    if not ids and not status:
        return None
    ended = lambda p: bool(p.get("end")) and p["end"] < today
    return [p for p in person.get("projects") or []
            if (not ids or p.get("projectId") in ids)
            and (status != "ended" or ended(p)) and (status != "ongoing" or not ended(p))]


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
    today = datetime.date.today().isoformat()[:7]
    counted = []                         # [(사람, 세는 기록)] 프로젝트 조건이 있으면 맞는 기록이 있는 사람만
    for p in people:
        records = _records(p, filters, today)
        if records is None or records:
            counted.append((p, records))
    n = names()
    bars = []
    for dim in dims:
        count = collections.Counter(x for p, records in counted for x in _values(p, dim, records))
        rows = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))
        bars.append({"dimension": dim, "total": len(counted), "rows": [{"id": i, "name": n.get(i, i), "count": c} for i, c in rows]})
    return {"status": "ok", "bars": bars}
