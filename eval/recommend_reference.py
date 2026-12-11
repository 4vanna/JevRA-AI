"""#188 명세 대조용 독립 계산기. src의 평가·등급·근거 집계 함수를 가져오지 않는다.

기대값은 행 단위 입력과 명시한 조건으로 계산한다. 민감도 정책은 이 계산기 안에서만 바뀐다.
정수/범주는 정확히, 축 값·추천도는 명세의 4자리 반올림으로 대조한다.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from fractions import Fraction


@dataclass(frozen=True)
class Policy:
    years: tuple = (3, 10)
    counts: tuple = (2, 4)
    total_weight: float = 1.0
    distance_weights: tuple = (1.0, 1.0)
    total_tiebreak: bool = True
    career_tiebreak: bool = True


def skill_mapping(standard):
    def key(name):
        text = unicodedata.normalize("NFKC", name).casefold()
        return re.sub(r"frameworks?$", "", "".join(text.split()))
    by_name = {}
    for row in standard.get("member_skill", []):
        by_name.setdefault(key(row["name"]), []).append(row["id"])
    return {s["id"]: [min(by_name[key(s["name"])])] for s in standard.get("skill", []) if key(s["name"]) in by_name}


def links(standard):
    result = {"clientIds": {}, "domainIds": {}}
    for table, field, value in (("project_client", "clientIds", "client_id"), ("project_domain", "domainIds", "domain_id")):
        for row in standard.get(table, []):
            result[field].setdefault(row["project_id"], []).append(row[value])
    return result


def project_rows(person, query, asked, standard_links):
    """중복 행을 유지한다. 이름이 아닌 ID·기간·참여 기록의 명시 값을 기준으로 센다."""
    filters = query.get("filters") or {}
    output = []
    for original in person.get("projects") or []:
        row = dict(original)
        start, end = (str(row.get(k))[:7] if row.get(k) else None for k in ("start", "end"))
        period = filters.get("period")
        if period and ((end and end < period["from"]) or (start and start > period["to"])):
            continue
        status = filters.get("projectStatus")
        if status in ("ended", "ongoing"):
            if not start or start > asked[:7]:
                continue
            actual = "ended" if end and end < asked[:7] else "ongoing"
            if actual != status:
                continue
        for field in ("clientIds", "domainIds"):
            row[field] = original[field] if field in original else standard_links[field].get(row.get("projectId"), [])
        row.update(start=start, end=end)
        output.append(row)
    return output


def reference_project(pid, people, standard_links):
    records = [r for p in people for r in p.get("projects") or [] if r.get("projectId") == pid]
    return {field: sorted({i for r in records if field in r for i in r[field]})
            if any(field in r for r in records) else standard_links[field].get(pid, [])
            for field in ("clientIds", "domainIds")}


def related_count(records, condition, reference):
    wanted = set(condition["ids"])
    count = 0
    for row in records:
        if condition["field"] == "similarToProjectId":
            matched = row.get("projectId") in wanted or any(
                set(row[k]) & set(reference[k]) for k in ("clientIds", "domainIds"))
        else:
            values = {row.get("projectId")}
            for field in ("skillIds", "roleIds", "clientIds", "domainIds"):
                values.update(row.get(field) or [])
            matched = bool(values & wanted)
        count += bool(matched)
    return count


def grade(person, condition, n, mapping, policy):
    held = {s.get("skillId"): s.get("proficiency") for s in person.get("skills") or []}
    ids = [m for sid in condition["ids"] for m in mapping.get(sid, [])]
    if condition["field"] == "memberSkillIds":
        ids += condition["ids"]
    recorded = [held[i] for i in ids if held.get(i) in (1, 2, 3)]
    if recorded:
        return int(max(recorded)) - 1, "recorded"
    years = person.get("careerYears") or 0
    # 0부터의 경력 단계와 관련 행 단계의 평균 내림.
    return (sum(years >= cut for cut in policy.years) + sum(n >= cut for cut in policy.counts)) // 2, "fallback"


def axis_scores(triples, policy):
    values = []
    for g, n, total in triples:
        max_n = max(x[1] for x in triples if x[0] == g)
        max_t = max(x[2] for x in triples if x[:2] == (g, n))
        fraction = Fraction(total, max_t + 1) if policy.total_tiebreak else Fraction(0)
        # 0<weight일 때도 하위 기준의 영향이 한 칸을 넘지 않게 분수 위치만 바꾼다.
        if policy.total_weight != 1:
            fraction = policy.total_weight * float(fraction) / (1 + (policy.total_weight - 1) * float(fraction))
        values.append(round(float((g + (n + fraction) / (max_n + 1)) / 3), 4))
    return values


def deviation(values):
    values = [v for v in values if v is not None]
    if len(values) < 2:
        return 0.0
    mean = math.fsum(values) / len(values)
    return round(math.sqrt(math.fsum((x - mean) ** 2 for x in values) / len(values)), 3)


def availability_busy(person, start, end):
    """[start, end]에 참여하는 프로젝트 (시작 전 포함, 종료월 포함). 겹치면 True, 그 전에 시작해 종료 미정이면 None."""
    known = unknown = False
    for p in person.get("projects") or []:
        if not p.get("start") or p["start"][:7] > end:
            continue
        if not p.get("end"):
            unknown = True
        elif p["end"][:7] >= start:
            known = True
    return True if known else None if unknown else False


def calculate(people, conditions, query, asked, standard, policy=Policy()):
    """조건은 평가 사례에 명시한다. src의 base_conditions/grade/axis/order를 정답으로 쓰지 않는다."""
    mapping, standard_links = skill_mapping(standard), links(standard)
    rows = [{"employeeId": p["employeeId"], "scores": {}, "detail": {}, "gradeSource": {}} for p in people]
    top = max((p["careerYears"] for p in people if isinstance(p.get("careerYears"), (int, float))), default=0)
    career = {p["employeeId"]: None if not isinstance(p.get("careerYears"), (int, float)) else
              round(p["careerYears"] / top, 3) if top else 0.0 for p in people}
    evidence = {p["employeeId"]: project_rows(p, query, asked, standard_links) for p in people}
    for cond in conditions:
        key = cond["key"]
        if cond["kind"] == "경력":
            for r in rows:
                r["scores"][key] = career[r["employeeId"]]
            continue
        if cond["field"] == "availability":
            want = query["filters"]["availability"]
            for r, p in zip(rows, people):
                busy = availability_busy(p, want["from"][:7], want["to"][:7])
                r["scores"][key] = None if busy is None else float(not busy)
            continue
        reference = reference_project(cond["ids"][0], people, standard_links) if cond["field"] == "similarToProjectId" else {}
        triples = []
        for row, person in zip(rows, people):
            ev = evidence[person["employeeId"]]
            n = related_count(ev, cond, reference)
            g, source = grade(person, cond, n, mapping, policy)
            triples.append((g, n, len(ev)))
            row["detail"][key] = {"grade": "하중상"[g], "rows": n, "total": len(ev)}
            row["gradeSource"][key] = source
        values = axis_scores(triples, policy)
        for r, p, value in zip(rows, people, values):
            if cond.get("preferred") and r["detail"][key]["rows"] == 0:
                held = {s.get("skillId") for s in p.get("skills") or []}
                supporting = {m for sid in cond["ids"] for m in mapping.get(sid, [])}
                direct = set(cond["ids"]) if cond["field"] == "memberSkillIds" else set()
                if not held & (supporting | direct):
                    value = 0.0
            r["scores"][key] = value
    spreads = {c["key"]: deviation([r["scores"][c["key"]] for r in rows]) for c in conditions}
    axes = sorted((key for key, sd in spreads.items() if sd > 0), key=lambda key: -spreads[key])[:2]
    if len(axes) == 1 and next(c for c in conditions if c["key"] == axes[0])["kind"] != "경력":
        for r in rows:
            r["scores"]["career"] = career[r["employeeId"]]
        axes = ["career", axes[0]]
    used = [key for key in axes if key != "career"]
    preferred = [c["key"] for c in conditions if c.get("preferred")]
    good, missing = [], []
    for row in rows:
        if any(row["scores"][key] is None for key in axes):
            row.update(rank=None, recommended=False)
            missing.append(row)
            continue
        weights = policy.distance_weights[:len(used)]
        distance = math.fsum(w * (1 - row["scores"][key]) ** 2 for w, key in zip(weights, used))
        row["recommend"] = round(1 - math.sqrt(distance / sum(weights)), 4) if used else None
        good.append(row)
    good.sort(key=lambda r: (-sum(r["scores"].get(key) or 0 for key in preferred), -(r["recommend"] or 0),
                             -(career[r["employeeId"]] or 0) if policy.career_tiebreak else 0))
    for rank, row in enumerate(good, 1):
        row.update(rank=rank, recommended=rank <= 10)
    return {"rows": good + missing, "axes": axes, "spreads": spreads,
            "evidence": evidence, "career": career}
