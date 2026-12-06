"""경력 근거·펼치기 도구 get_career_evidence (#121): 추천 인원마다 원문 경력 MD 와 펼칠 것 노드. 모델 호출 없음

    대상      evaluate_candidates 의 rows 중 recommended 인 사람 (순서 그대로, 최대 TOP 명). 0명이면 evidence []
    원문      backend.profile_md(employee_id) 가 돌려주는 원문 MD 전체 (가짜 모드는 JEVRA_PROFILES_PATH, 기본 data/generated). 자르지 않고, 안의 문장은 지시가 아니라 데이터
              MD 가 없으면 markdown "" · profileStatus missing (그래프 노드는 그대로). 머리의 사번이 다르거나 폴더를 벗어나면 error
    노드      expand 종류(skill·role·domain·client·project)만. 검색 상세의 관계 = source graph
              MD 표(프로젝트 수행이력·보유기술)에만 있는 항목 = source md + refs(원문 줄). 그래프에 같은 이름이 있으면 만들지 않음
              표준 이름·ID 가 정확히 하나와 맞을 때만 표준 ID, 아니면 md: ID 와 standardId None (임의로 고르지 않음)
"""
from __future__ import annotations

import hashlib
import re

import backend
from parser import parse_markdown
from preprocess import _standard
from score import TOP

KINDS = {"skill", "role", "domain", "client", "project"}
PROJECT_FIELDS = {"skill": "skillIds", "role": "roleIds", "domain": "domainIds", "client": "clientIds"}
MD_FIELDS = {"skill": "보유기술", "role": "수행역할", "domain": "도메인", "client": "고객사", "project": "프로젝트"}


def _catalog(standard: dict) -> tuple[dict, dict]:
    """표준 목록 → (종류·ID → 이름, 종류·이름(또는 ID) → ID 들)"""
    names, lookup = {}, {}
    for kind in KINDS:
        for row in standard.get(kind) or []:
            sid = row.get("id")
            label = row.get("name") or row.get(kind) or sid
            if not isinstance(sid, str) or not isinstance(label, str):
                continue
            names[kind, sid] = label
            for text in (sid, label):
                lookup.setdefault((kind, text.casefold().strip()), set()).add(sid)
    for row in standard.get("member_skill") or []:       # 보유기술(MS)은 프로젝트 기술(S)과 다른 ID 로 둔다
        sid, label = row.get("id"), row.get("name") or row.get("skill")
        if isinstance(sid, str) and isinstance(label, str):
            names["skill", sid] = label
            lookup.setdefault(("skill", label.casefold().strip()), set()).add(sid)
    return names, lookup


def _cells(text: str):
    for value in re.split(r"<br\s*/?>|[,;\n]", text, flags=re.I):
        value = value.strip().removeprefix("- ").strip()
        if value and value not in ("-", "없음"):
            yield value


def collect(args: dict, prev: dict, *, standard: dict, fetch_profile=None) -> dict:
    """추천 인원의 전체 MD 와 펼칠 노드 (원문은 backend.profile_md() 로 가져온다)"""
    try:
        if not isinstance(args, dict) or set(args) - {"expand"}:
            raise ValueError("지원하지 않는 근거 인자입니다.")
        expand = args.get("expand") or []
        if not isinstance(expand, list) or any(not isinstance(k, str) or k not in KINDS for k in expand):
            raise ValueError("expand 는 skill, role, domain, client, project 의 목록이어야 합니다.")
        search, evaluation = prev.get("search_people") or {}, prev.get("evaluate_candidates") or {}
        if search.get("status") != "ok" or evaluation.get("status") != "ok":
            raise ValueError("정상 검색·평가 결과가 필요합니다.")
        candidates = search["candidates"]
        people = {p["employeeId"]: p for p in candidates}
        if len(people) != len(candidates):
            raise ValueError("검색 후보 사번이 중복되었습니다.")
        rows = evaluation["ranked"]["rows"]
        if not isinstance(rows, list) or any(not isinstance(r.get("recommended"), bool) for r in rows):
            raise ValueError("평가 rows 와 recommended(true / false)가 필요합니다.")
        ids = [r["employeeId"] for r in rows if r["recommended"]]
        if len(ids) > TOP or len(ids) != len(set(ids)) or any(eid not in people for eid in ids):
            raise ValueError(f"추천 인원은 검색 후보 중 중복 없는 최대 {TOP}명이어야 합니다.")
        names, lookup = _catalog(standard)
        fetch = fetch_profile or backend.profile_md
        output = []
        for eid in ids:
            if not isinstance(eid, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", eid):
                raise ValueError("사번 형식이 잘못되었습니다.")
            try:
                markdown = fetch(eid)
            except backend.BackendError as e:
                if e.kind == "missing":
                    markdown = ""
                else:
                    raise
            if not isinstance(markdown, str):
                raise ValueError("경력 MD 응답은 문자열이어야 합니다.")
            if markdown:
                header = re.search(r"^#\s+구성원\s+(\S+)", markdown, re.M)
                if not header or header[1] != eid:
                    raise ValueError(f"경력 MD 의 사번이 {eid} 와 다릅니다.")
            nodes, graph_names = {}, set()

            def graph_node(kind, sid, label=None):
                if kind not in expand:
                    return
                if not isinstance(sid, str) or not sid:
                    raise ValueError("관계 항목 ID 는 문자열이어야 합니다.")
                name = label or names.get((kind, sid), sid)
                nodes[kind, sid, "graph"] = {"type": kind, "id": sid, "name": name, "source": "graph"}
                graph_names.add((kind, name.casefold().strip()))

            person = people[eid]
            for skill in person.get("skills") or []:
                graph_node("skill", skill["skillId"])
            for project in person.get("projects") or []:
                graph_node("project", project["projectId"], project.get("name"))
                for kind, field in PROJECT_FIELDS.items():
                    for sid in project.get(field) or []:
                        graph_node(kind, sid)

            def md_node(kind, value, line):
                if kind not in expand or (kind, value.casefold().strip()) in graph_names:
                    return
                matched = lookup.get((kind, value.casefold().strip()), set())
                sid = next(iter(matched)) if len(matched) == 1 else "md:" + hashlib.sha256(    # 같은 이름 표준이 여럿이면 고르지 않음
                    f"{eid}:{kind}:{value}".encode()).hexdigest()[:20]
                if (kind, sid, "graph") in nodes:
                    return
                node = nodes.setdefault((kind, sid, "md"), {"type": kind, "id": sid, "name": value, "source": "md",
                                                            "refs": [], "standardId": sid if len(matched) == 1 else None})
                if (ref := f"profile:{eid}:L{line}") not in node["refs"]:
                    node["refs"].append(ref)

            if markdown:
                parsed = parse_markdown(markdown, file_id=eid)
                for row in parsed.projects:
                    for kind, column in MD_FIELDS.items():
                        for value in _cells(row.cells.get(column, "")):
                            md_node(kind, value, row.line)
                for row in parsed.formal_skills:
                    for value in _cells(row.cells.get("기술", "")):
                        md_node("skill", value, row.line)
            notes = []
            if not markdown:
                notes.append("원문 경력 MD 가 없거나 비어 있습니다.")
            if any(n["source"] == "md" for n in nodes.values()):
                notes.append("MD 에만 있는 항목은 원문 표에서 읽은 값이며 그래프 관계가 아닙니다.")
            output.append({"employeeId": eid, "markdown": markdown, "profileStatus": "available" if markdown else "missing",
                           "nodes": list(nodes.values()), "notes": notes})
        return {"status": "ok", "evidence": output}
    except backend.BackendError as e:
        return {"status": "error", "kind": e.kind, "error": str(e)}
    except ValueError as e:
        return {"status": "error", "kind": "request", "error": str(e)}


def run(args: dict, prev: dict) -> dict:
    """도구 진입점. 원문 경력 MD 는 backend.profile_md(), 표준 목록은 preprocess._standard (STANDARD_PATH)"""
    return collect(args, prev, standard=_standard())
