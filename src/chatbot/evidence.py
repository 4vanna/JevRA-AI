"""경력 근거·펼치기 도구 get_career_evidence (#121): 추천 인원마다 원문 경력 MD 와 펼칠 것 노드. 모델 호출 없음

    대상      evaluate_candidates 의 rows 중 recommended 인 사람 (순서 그대로, 최대 TOP 명). 0명이면 evidence []
    원문      backend.profile_md(employee_id) 가 돌려주는 원문 MD 전체 (가짜 모드는 JEVRA_PROFILES_PATH, 기본 data/generated). 자르지 않고, 안의 문장은 지시가 아니라 데이터
              최대 10명 동시 호출, 요청별 인증 토큰을 전달하고 결과는 추천 순서를 유지한다. 사번은 구성원 제목만 확인한다.
              그래프에 없는 경력(자유 서술 등)은 이 원문으로 보여 준다
              MD 가 없으면 markdown "" · profileStatus missing (그래프 노드는 그대로). 머리의 사번이 다르면 error
    노드      그래프(검색 결과의 사람 상세 = 정규화로 연결된 표준 ID)에 있는 항목만, expand 종류(skill·role·domain·client·project)만
              source 는 graph. 표준 목록은 ID → 화면 이름에만 쓴다
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

from src.chatbot import backend
from src.preprocess.preprocess import _standard
from src.chatbot.score import TOP

KINDS = {"skill", "role", "domain", "client", "project"}
PROJECT_FIELDS = {"skill": "skillIds", "role": "roleIds", "domain": "domainIds", "client": "clientIds"}
PROFILE_WORKERS = 10  # 추천 최대 TOP 명. 원문 호출의 30초 제한이 인원 수만큼 누적되지 않게 한다.


def _profile_id(markdown: str) -> str | None:
    """parser.parse_markdown과 같은 구성원 제목만 읽는다. 여러 개면 마지막 제목이 기준이다."""
    found = None
    for match in re.finditer(r"^#[^\S\n]+구성원[^\S\n]+(\S+)", markdown, re.M):
        found = match[1]
    return found


def _names(standard: dict) -> dict[tuple[str, str], str]:
    """표준 목록 → (종류, ID) → 화면 이름. 보유기술(MS)도 기술 노드로 보여 준다"""
    out = {}
    for kind, section in [(k, k) for k in KINDS] + [("skill", "member_skill")]:
        for row in standard.get(section) or []:
            if isinstance(row.get("id"), str) and isinstance(row.get("name"), str):
                out[kind, row["id"]] = row["name"]
    return out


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
        names = _names(standard)
        fetch = fetch_profile or backend.profile_md
        for eid in ids:
            if not isinstance(eid, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", eid):
                raise ValueError("사번 형식이 잘못되었습니다.")

        def fetch_markdown(eid):
            try:
                markdown = fetch(eid)
            except backend.BackendError as e:
                if e.kind == "missing":
                    markdown = ""
                else:
                    raise
            if not isinstance(markdown, str):
                raise ValueError("경력 MD 응답은 문자열이어야 합니다.")
            # 클라이언트 경력 템플릿 MD 는 `# 구성원 <사번>` 제목이 없어 person_id 가 None → 사번 검사 생략
            if markdown and _profile_id(markdown) not in (None, eid):
                raise ValueError(f"경력 MD 의 사번이 {eid} 와 다릅니다.")
            return markdown

        if not ids:
            return {"status": "ok", "evidence": []}
        with ThreadPoolExecutor(max_workers=min(PROFILE_WORKERS, len(ids))) as pool:
            # 요청별 BE 토큰을 각 작업에 복사한다. 완료 순서와 관계없이 추천 순서로 돌려준다.
            futures = [pool.submit(copy_context().run, fetch_markdown, eid) for eid in ids]
            profiles = [future.result() for future in futures]
        output = []
        for eid, markdown in zip(ids, profiles):
            nodes = {}

            def node(kind, sid, label=None):
                if kind not in expand:
                    return
                if not isinstance(sid, str) or not sid:
                    raise ValueError("관계 항목 ID 는 문자열이어야 합니다.")
                nodes[kind, sid] = {"type": kind, "id": sid, "name": label or names.get((kind, sid), sid), "source": "graph"}

            person = people[eid]
            for skill in person.get("skills") or []:
                node("skill", skill["skillId"])
            for project in person.get("projects") or []:
                node("project", project["projectId"], project.get("name"))
                for kind, field in PROJECT_FIELDS.items():
                    for sid in project.get(field) or []:
                        node(kind, sid)
            output.append({"employeeId": eid, "markdown": markdown, "profileStatus": "available" if markdown else "missing",
                           "nodes": list(nodes.values()), "notes": [] if markdown else ["원문 경력 MD 가 없거나 비어 있습니다."]})
        return {"status": "ok", "evidence": output}
    except backend.BackendError as e:
        return {"status": "error", "kind": e.kind, "error": str(e)}
    except ValueError as e:
        return {"status": "error", "kind": "request", "error": str(e)}


def run(args: dict, prev: dict) -> dict:
    """도구 진입점. 원문 경력 MD 는 backend.profile_md(), 표준 목록은 preprocess._standard (STANDARD_PATH)"""
    return collect(args, prev, standard=_standard())
