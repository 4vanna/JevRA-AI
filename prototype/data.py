"""Read-only tools over the supplied graph export and original profile Markdown.

This module performs factual retrieval, not LLM/Jev evaluation. Node IDs are never
treated as employee IDs, unknown filters never broaden a search, and availability
is explicitly an estimate from participation records rather than a real schedule.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
import json
import math
import os
from pathlib import Path
import re
import unicodedata
from typing import Any

import yaml


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GRAPH = Path("/Users/choseonjeong/Downloads/graph-export.json")
SECTIONS = {
    "skill": ("skill", "member_skill"), "domain": ("domain",),
    "client": ("client",), "role": ("role",), "job": ("job",),
    "team": ("team",),
}
FILTER_KINDS = {
    "skills": "skill", "domains": "domain", "clients": "client",
    "roles": "role", "jobs": "job", "teams": "team",
}
ALIAS_GROUPS = {
    "skill": [
        ("Java", "자바"), ("JavaScript", "자바스크립트", "JS"),
        ("Python", "파이썬"), ("Apache Kafka", "Kafka", "카프카"),
        ("Kafka Connect", "카프카 커넥트"),
        ("Spring Framework", "Spring", "스프링"),
        ("Spring Boot", "SpringBoot", "스프링부트", "스프링 부트"),
        ("Kubernetes", "쿠버네티스", "k8s"), ("Docker", "도커"),
        ("Amazon Web Services", "AWS", "아마존 웹 서비스"),
        ("React", "React.js", "리액트"), ("PostgreSQL", "포스트그레SQL"),
    ],
    "job": [
        ("Software Development", "소프트웨어 개발", "개발자"),
        ("Architect", "아키텍트"), ("Project Management", "프로젝트 관리"),
        ("Cloud/Infra Engineering", "클라우드 인프라", "인프라"),
    ],
    "role": [
        ("PM", "프로젝트 매니저", "총괄 PM"),
        ("PL", "프로젝트 리더"), ("백엔드 개발자", "백엔드"),
        ("프론트엔드 개발자", "프론트엔드"),
        ("데이터 엔지니어", "Data Engineer"),
    ],
    "domain": [("Global", "글로벌"), ("미디어/콘텐츠", "미디어", "콘텐츠")],
}


def key(value: str) -> str:
    return re.sub(r"[\s._\-/()·]", "", unicodedata.normalize("NFKC", str(value)).casefold())


def _date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        if re.fullmatch(r"\d{8}", value):
            return date(int(value[:4]), int(value[4:6]), int(value[6:8]))
        if re.match(r"^\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value[:10])
        if re.fullmatch(r"\d{4}-\d{2}", value):
            return date.fromisoformat(value + "-01")
    except ValueError:
        pass
    return None


def _terms(text: str) -> list[str]:
    return list(dict.fromkeys(t for t in re.findall(r"[가-힣A-Za-z0-9+#.]+", text) if len(t) >= 2))


def _contains(text: str, term: str) -> bool:
    if re.fullmatch(r"[A-Za-z0-9+#.]+", term):
        return bool(re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text, re.I))
    return key(term) in key(text)


class Catalog:
    """Factual graph and profile tools with explicit candidate scope."""

    def __init__(self, export_path=None, profiles_dir=None, standards_path=None):
        self.export_path = Path(export_path or os.environ.get("PROTOTYPE_GRAPH_PATH") or DEFAULT_GRAPH)
        self.profiles_dir = Path(profiles_dir or os.environ.get("PROTOTYPE_PROFILES_PATH") or ROOT / "data/generated")
        self.standards_path = Path(standards_path or ROOT / "config/standard.yml")
        graph = json.loads(self.export_path.read_text(encoding="utf-8"))
        if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list) or not isinstance(graph.get("links"), list):
            raise ValueError("graph export에는 nodes와 links 목록이 필요합니다.")
        self.nodes = {n["id"]: n for n in graph["nodes"]}
        if len(self.nodes) != len(graph["nodes"]):
            raise ValueError("graph export의 node ID가 중복됩니다.")
        self.links = graph["links"]
        if any(e.get("source") not in self.nodes or e.get("target") not in self.nodes for e in self.links):
            raise ValueError("graph export에 존재하지 않는 노드를 가리키는 관계가 있습니다.")
        self.exported_at = graph.get("exported_at")
        standard = yaml.safe_load(self.standards_path.read_text(encoding="utf-8")) or {}
        self._records: dict[str, dict] = {}
        self._kinds: dict[str, str] = {}
        self._aliases: dict[str, dict[str, set[str]]] = {kind: defaultdict(set) for kind in SECTIONS}
        self._labels: dict[str, str] = {}
        for kind, sections in SECTIONS.items():
            for section in sections:
                for record in standard.get(section, []):
                    rid = record.get("id")
                    if not rid:
                        continue
                    label = record.get("name") or record.get(section) or record.get("skill") or str(rid)
                    self._records[rid], self._kinds[rid], self._labels[rid] = record, kind, str(label)
                    # Only identity/name fields, never descriptions, become exact aliases.
                    fields = ("name", section, "skill", "legal_name", "english_abbreviation", "korean_names")
                    for field in fields:
                        values = record.get(field)
                        for alias in values if isinstance(values, list) else [values]:
                            if isinstance(alias, str) and alias.strip():
                                self._aliases[kind][key(alias)].add(rid)
                    self._aliases[kind][key(rid)].add(rid)
        # Names actually present in the export remain usable with a minimal catalog.
        node_labels = {"Skill": ("skill", "memberSkillId"), "Client": ("client", "clientId")}
        for n in self.nodes.values():
            for label, (kind, id_field) in node_labels.items():
                if label in n.get("labels", []):
                    p = n.get("properties", {})
                    rid = p.get(id_field) or p.get("id")
                    if rid:
                        self._labels.setdefault(rid, str(p.get("name") or rid))
                        self._kinds.setdefault(rid, kind)
                        self._aliases[kind][key(rid)].add(rid)
                        self._aliases[kind][key(p.get("name") or rid)].add(rid)
        for kind, groups in ALIAS_GROUPS.items():
            for aliases in groups:
                ids = set().union(*(self._aliases[kind].get(key(a), set()) for a in aliases))
                for alias in aliases:
                    if ids:
                        self._aliases[kind][key(alias)].update(ids)

        self.employees: dict[str, dict] = {}
        self._employee_nodes: dict[str, str] = {}
        self._projects: dict[str, list[dict]] = defaultdict(list)
        self._skills: dict[str, set[str]] = defaultdict(set)
        self._project_clients: dict[str, set[str]] = defaultdict(set)
        self._md_cache: dict[str, str] = {}
        for n in self.nodes.values():
            if "Employee" in n.get("labels", []):
                p = dict(n.get("properties") or {})
                employee_id = p.get("employeeId")
                if not isinstance(employee_id, str) or not employee_id:
                    raise ValueError("직원 node에 employeeId가 없습니다.")
                if employee_id in self.employees:
                    raise ValueError("employeeId가 중복됩니다.")
                p.setdefault("name", employee_id)
                self.employees[employee_id] = p
                self._employee_nodes[n["id"]] = employee_id
        for e in self.links:
            if e.get("type") == "FOR_CLIENT":
                target = self.nodes[e["target"]].get("properties", {})
                cid = target.get("clientId") or target.get("id")
                if cid:
                    self._project_clients[e["source"]].add(cid)
        for e in self.links:
            employee_id = self._employee_nodes.get(e.get("source"))
            if not employee_id:
                continue
            target = self.nodes[e["target"]]
            p = target.get("properties") or {}
            if e.get("type") == "HAS_SKILL":
                sid = p.get("memberSkillId") or p.get("skillId") or p.get("id")
                if sid:
                    self._skills[employee_id].add(sid)
            elif e.get("type") == "PARTICIPATED_IN":
                participation = e.get("properties") or {}
                self._projects[employee_id].append({
                    "projectId": p.get("projectId") or p.get("id"),
                    "name": p.get("name") or p.get("projectId") or p.get("id"),
                    "domainIds": list(p.get("domainIds") or []),
                    "clientIds": sorted(self._project_clients.get(e["target"], set())),
                    "roleIds": list(participation.get("roles") or []),
                    "skillIds": list(participation.get("skillIds") or []),
                    "startDate": participation.get("startDate"),
                    "endDate": participation.get("endDate"),
                    "ref": "graph:" + str(e["id"]),
                })
                self._skills[employee_id].update(participation.get("skillIds") or [])
        self.ids = sorted(self.employees)

    def _validate_ids(self, values: list[str] | None) -> list[str]:
        if values is None:
            return self.ids.copy()
        if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
            raise ValueError("후보 범위는 employeeId 문자열 목록이어야 합니다.")
        unknown = sorted(set(values) - self.employees.keys())
        if unknown:
            raise ValueError("존재하지 않는 employeeId: " + ", ".join(unknown[:10]))
        return list(dict.fromkeys(values))

    def _resolve(self, kind: str, term: str) -> set[str]:
        if not isinstance(term, str) or not term.strip():
            raise ValueError("조건은 비어 있지 않은 문자열이어야 합니다.")
        exact = self._aliases[kind].get(key(term), set())
        if exact:
            return set(exact)
        # Broad industry/client/org expressions may intentionally span standards.
        # Skill substring matching is unsafe: Java must never match JavaScript.
        if kind in ("domain", "client", "team") and len(key(term)) >= 2:
            return set().union(*(ids for alias, ids in self._aliases[kind].items() if key(term) in alias))
        return set()

    def _attributes(self, employee_id: str, kind: str) -> set[str]:
        p = self.employees[employee_id]
        if kind == "skill":
            return self._skills[employee_id]
        if kind == "job":
            return set(p.get("jobIds") or [])
        if kind == "team":
            return set(p.get("teamIds") or [])
        field = {"domain": "domainIds", "client": "clientIds", "role": "roleIds"}[kind]
        return {v for project in self._projects[employee_id] for v in project[field]}

    def basic(self, employee_id: str) -> dict:
        self._validate_ids([employee_id])
        p = self.employees[employee_id]
        years = p.get("careerYears")
        if isinstance(years, bool) or not isinstance(years, (int, float)) or not math.isfinite(years):
            years = None
        return {"employeeId": employee_id, "name": str(p.get("name") or employee_id), "careerYears": years}

    def markdown(self, employee_id: str) -> str:
        self._validate_ids([employee_id])
        if employee_id not in self._md_cache:
            # ID validation above prevents filesystem traversal through an ID.
            path = self.profiles_dir / f"{employee_id}.md"
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            if text:
                m = re.search(r"^#\s+구성원\s+(\S+)", text, re.M)
                if not m or m.group(1) != employee_id:
                    raise ValueError(f"경력 MD의 구성원 ID가 {employee_id}와 일치하지 않습니다.")
            self._md_cache[employee_id] = text
        return self._md_cache[employee_id]

    def _availability(self, employee_id: str, month: str) -> str:
        rows = self._projects[employee_id]
        if not rows:
            return "unknown"
        unknown = False
        for row in rows:
            start, end = _date(row.get("startDate")), _date(row.get("endDate"))
            if start is None or end is None or start > end:
                unknown = True
                continue
            if start.strftime("%Y-%m") <= month <= end.strftime("%Y-%m"):
                return "unavailable"
        return "unknown" if unknown else "estimated_available"

    def _filtered(self, filters: dict, candidate_ids: list[str] | None) -> tuple[list[str], list[str]]:
        if not isinstance(filters, dict):
            raise ValueError("filters는 객체여야 합니다.")
        allowed = {*FILTER_KINDS, "minCareerYears", "availabilityMonth", "projectQuery", "employeeName", "keywords"}
        extra = set(filters) - allowed
        if extra:
            raise ValueError("지원하지 않는 필터: " + ", ".join(sorted(extra)))
        ids, notes = self._validate_ids(candidate_ids), []
        keywords = filters.get("keywords") or []
        if not isinstance(keywords, list) or any(not isinstance(k, str) or not k.strip() for k in keywords):
            raise ValueError("keywords는 문자열 목록이어야 합니다.")
        for word in keywords:
            # Work terms outside the standard (결제, 정산 …) are found in project names.
            ids = [eid for eid in ids if any(_contains(str(p["name"]), word) for p in self._projects[eid])]
        for field, kind in FILTER_KINDS.items():
            values = filters.get(field) or []
            if not isinstance(values, list):
                raise ValueError(field + "는 문자열 목록이어야 합니다.")
            for term in values:
                resolved = self._resolve(kind, term)
                if not resolved:
                    notes.append(f"확인하지 못한 {field} 조건: {term}. 조건을 제거하지 않고 결과 없음으로 처리했습니다.")
                    ids = []
                    continue
                ids = [eid for eid in ids if self._attributes(eid, kind) & resolved]
        if filters.get("minCareerYears") is not None:
            minimum = filters["minCareerYears"]
            if isinstance(minimum, bool) or not isinstance(minimum, (int, float)) or not math.isfinite(minimum) or minimum < 0:
                raise ValueError("minCareerYears는 0 이상의 유한한 숫자여야 합니다.")
            ids = [eid for eid in ids if self.basic(eid)["careerYears"] is not None and self.basic(eid)["careerYears"] >= minimum]
        name = filters.get("employeeName")
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                raise ValueError("employeeName은 문자열이어야 합니다.")
            ids = [eid for eid in ids if key(name) in (key(eid), key(self.employees[eid].get("name", "")))]
        query = filters.get("projectQuery")
        if query is not None:
            if not isinstance(query, str) or not query.strip():
                raise ValueError("projectQuery는 비어 있지 않은 문자열이어야 합니다.")
            terms = _terms(query)
            if not terms:
                raise ValueError("projectQuery에 검색 가능한 낱말이 없습니다.")
            def project_match(eid):
                # Match within one project title or one original Markdown row;
                # do not synthesize a joint experience from unrelated rows.
                texts = [str(p["name"]) for p in self._projects[eid]]
                texts += [line for line in self.markdown(eid).splitlines() if line.startswith("|")]
                return any(all(_contains(text, term) for term in terms) for text in texts)
            ids = [eid for eid in ids if project_match(eid)]
            notes.append("프로젝트/원문 행의 문자 검색 결과입니다. 의미상 설계 수준이나 동일 프로젝트의 기술·역할 충족은 별도 근거 평가가 필요합니다.")
        month = filters.get("availabilityMonth")
        if month is not None:
            if not isinstance(month, str) or not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", month):
                raise ValueError("availabilityMonth는 YYYY-MM 형식이어야 합니다.")
            states = {eid: self._availability(eid, month) for eid in ids}
            unknown = sum(v == "unknown" for v in states.values())
            ids = [eid for eid in ids if states[eid] == "estimated_available"]
            notes.append("실제 투입 일정이 아닌 프로젝트 참여기간 기반 가용성 추정입니다.")
            if unknown:
                notes.append(f"참여 시작·종료 기록 부족으로 가용성을 확인하지 못한 {unknown}명은 가용 후보에서 제외했습니다.")
        return sorted(ids), notes

    MATCH_FIELDS = {"skills": ("skill", "skillIds"), "domains": ("domain", "domainIds"), "clients": ("client", "clientIds"),
                    "roles": ("role", "roleIds")}

    def _match_terms(self, match: dict) -> list[tuple]:
        """Resolve match terms to standard IDs; anything else must appear in a project name."""
        if not isinstance(match, dict) or not match or set(match) - {*self.MATCH_FIELDS, "keywords"}:
            raise ValueError("셀 대상은 skills·domains·clients·roles·keywords 중 하나 이상이어야 합니다.")
        terms = []
        for name, values in match.items():
            if not isinstance(values, list) or not values or any(not isinstance(v, str) or not v.strip() for v in values):
                raise ValueError(name + "는 비어 있지 않은 문자열 목록이어야 합니다.")
            for value in values:
                if name != "keywords":
                    kind, field = self.MATCH_FIELDS[name]
                    resolved = self._resolve(kind, value)
                    if resolved:
                        terms.append((kind, field, resolved))
                        continue
                # e.g. "결제" is not a standard skill or domain, only part of project names.
                if not any(_contains(str(p["name"]), value) for rows in self._projects.values() for p in rows):
                    raise ValueError(f"데이터에서 찾지 못한 조건: {value}")
                terms.append(("keyword", None, value))
        return terms

    @staticmethod
    def _project_has(project: dict, term: tuple) -> bool:
        kind, field, value = term
        return _contains(str(project["name"]), value) if kind == "keyword" else bool(set(project[field]) & value)

    def project_count(self, employee_id: str, match: dict) -> int:
        """Distinct projects where one participation matches every given term."""
        self._validate_ids([employee_id])
        terms = self._match_terms(match)
        return len({p["projectId"] for p in self._projects[employee_id] if all(self._project_has(p, t) for t in terms)})

    def has_experience(self, employee_id: str, match: dict) -> bool:
        """Existence on the same basis as search: a held skill counts even without a project using it."""
        self._validate_ids([employee_id])
        for term in self._match_terms(match):
            if term[0] == "skill" and self._skills[employee_id] & term[2]:
                continue
            if not any(self._project_has(p, term) for p in self._projects[employee_id]):
                return False
        return True

    def search(self, filters: dict, candidate_ids: list[str] | None = None, limit: int | None = None) -> dict:
        matched, notes = self._filtered(filters, candidate_ids)
        if limit is None:
            limit = max(1, len(matched))
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("후보 검색 limit은 1 이상의 정수여야 합니다.")
        selected = matched[:limit]
        if len(matched) > limit:
            notes.append(f"일치한 {len(matched)}명 중 직원 ID 순 앞 {limit}명만 이번 분석 후보로 반환했습니다. 전체 최적 추천을 의미하지 않습니다.")
        return {
            "total": len(matched), "candidateIds": selected,
            "candidates": [self.basic(eid) for eid in selected],
            "truncated": len(matched) > limit, "notes": notes,
        }

    def evidence(self, employee_id: str, focus: str = "") -> dict:
        self._validate_ids([employee_id])
        if not isinstance(focus, str):
            raise ValueError("focus는 문자열이어야 합니다.")
        # Only names that resolve to standard skills/domains/clients/roles decide priority, never generic words.
        names = set()
        for term in _terms(focus):
            for kind in ("skill", "domain", "client", "role"):
                for rid in self._resolve(kind, term):
                    names.update({term, self._labels.get(rid, rid)})
        def mentions(text):
            return any(_contains(text, name) for name in names)
        projects = []
        for p in self._projects[employee_id]:
            project = dict(p)
            for field, labels in (("skillIds", "skills"), ("roleIds", "roles"), ("domainIds", "domains"), ("clientIds", "clients")):
                project[labels] = [self._labels.get(i, i) for i in p[field]]
            projects.append(project)
        projects.sort(key=lambda p: (not mentions(json.dumps(p, ensure_ascii=False)), str(p.get("startDate") or ""), str(p.get("projectId") or "")))
        selected_projects = projects[:12]
        lines = self.markdown(employee_id).splitlines()
        # Sections in a fixed order: held skills first, then the project history, then the rest.
        sections, current = defaultdict(list), ""
        for number, line in enumerate(lines, 1):
            if line.startswith("## "):
                current = line[3:].strip()
            if line.strip() and not re.fullmatch(r"[| :\-]+", line):
                sections[current].append((number, line))
        order = ["보유역량 및 기술", "프로젝트 수행이력", "프로필", "경력 및 이력"]
        ordered = [s for s in order if s in sections] + [s for s in sections if s not in order]
        refs, chunks, excerpt = [], [], []
        basic = self.basic(employee_id)
        chunks.append(json.dumps(basic, ensure_ascii=False))
        budget = 16000
        def add(rendered, ref):
            if len("\n".join(chunks)) + len(rendered) + 1 > budget:
                return False
            refs.append(ref)
            chunks.append(rendered)
            return True
        for section in ordered:
            rows = sections[section]
            if section == "프로젝트 수행이력":
                # When the history does not fit, rows naming the asked skills/domains/clients go first.
                rows = [r for r in rows if r[1].startswith(("#", "| 프로젝트 |"))] + \
                       [r for r in rows if not r[1].startswith(("#", "| 프로젝트 |")) and mentions(r[1])] + \
                       [r for r in rows if not r[1].startswith(("#", "| 프로젝트 |")) and not mentions(r[1])]
            for line_no, line in rows:
                ref = f"profile:{employee_id}:L{line_no}"
                # Whole lines only: never return a citation whose body was truncated.
                if add(f"[{ref}] {line}", ref):
                    excerpt.append({"ref": ref, "line": line_no, "text": line})
        # Normalized graph records go last; they repeat the history and can miss skills the MD lists.
        for p in selected_projects:
            add(f"[{p['ref']}] " + json.dumps(p, ensure_ascii=False), p["ref"])
        text = "\n".join(chunks)
        # Graph rows can be large in hostile input; drop complete tail rows rather
        # than splitting a record or silently truncating a citation body.
        while len(text) > 16000 and len(chunks) > 1:
            removed = chunks.pop()
            m = re.match(r"\[([^]]+)\]", removed)
            if m and m.group(1) in refs:
                refs.remove(m.group(1))
            text = "\n".join(chunks)
        project_count = len({p.get("projectId") for p in projects if p.get("projectId")})
        return {
            **basic, "text": text, "refs": refs,
            "projects": selected_projects, "projectCount": project_count,
            "profileExcerpt": excerpt,
            "profileAvailable": bool(lines),
            "notes": [
                "그래프 표준화 관계와 MD 원문은 별도 출처로 제공하며 원문 행을 특정 정규 프로젝트에 임의 연결하지 않았습니다.",
                "발췌에 없는 경험이 실제로 없다는 의미는 아닙니다. 전체 문서와 선택된 근거의 범위를 구분해야 합니다.",
            ],
        }

    def aggregate(self, dimension: str, employee_ids: list[str] | None = None, filters: dict | None = None) -> dict:
        if dimension not in ("skill", "domain", "job", "team", "client"):
            raise ValueError("집계 dimension은 skill/domain/job/team/client 중 하나여야 합니다.")
        matched, notes = self._filtered(filters or {}, employee_ids)
        groups: dict[str, set[str]] = defaultdict(set)
        for eid in matched:
            # Merge same-name project/member skills, preserving unique employees.
            for rid in self._attributes(eid, dimension):
                label = self._labels.get(rid, rid)
                if dimension == "skill" and key(label).startswith("apache"):
                    label = re.sub(r"^Apache\s+", "", label, flags=re.I)
                groups[label].add(eid)
        rows = [
            {"name": label, "count": len(ids), "employeeIds": sorted(ids)}
            for label, ids in groups.items()
        ]
        rows.sort(key=lambda row: (-row["count"], row["name"]))
        return {"dimension": dimension, "totalEmployees": len(matched), "rows": rows, "notes": notes}
