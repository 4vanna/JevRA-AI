"""#188 추천 수치 대조·민감도·단순 정렬 비교. 개발용만, 네트워크·모델 호출 없음.

python -m eval.recommend_rules --out out/eval/recommend-rules.json
python -m eval.recommend_rules --snapshot out/eval/recommend.json  # #193 이전 저장 결과와 6개 질문 회귀 비교
"""
from __future__ import annotations

import argparse
import copy
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from eval.recommend import ASKED, DATA, QUESTIONS, ROOT, evaluate, people, query, search
from src.preprocess.preprocess import _standard
from eval.recommend_reference import Policy, calculate, skill_mapping

KINDS = {"skillIds": "기술", "memberSkillIds": "기술", "roleIds": "역할", "clientIds": "고객사",
         "domainIds": "도메인", "projectIds": "프로젝트"}
VARIANTS = {
    "years_minus_10pct": Policy(years=(2.7, 9)),
    "years_plus_10pct": Policy(years=(3.3, 11)),
    "count_cuts_minus_one": Policy(counts=(1, 3)),
    "count_cuts_plus_one": Policy(counts=(3, 5)),
    "total_fraction_weight_0.9": Policy(total_weight=0.9),
    "total_fraction_weight_1.1": Policy(total_weight=1.1),
    "distance_axis_weights_0.9_1.1": Policy(distance_weights=(0.9, 1.1)),
    "distance_axis_weights_1.1_0.9": Policy(distance_weights=(1.1, 0.9)),
    "stress_without_total_tiebreak": Policy(total_tiebreak=False),
    "stress_without_career_tiebreak": Policy(career_tiebreak=False),
}


def case(name, specifications=(), extra=None, *, target=None, preferred=()):
    q = query(list(specifications), extra or {})
    if target:
        q["target"] = target
    conditions = []
    for text, field, sid in specifications:
        cond = {"key": f"c{len(conditions)}", "label": text, "field": field, "ids": [sid], "kind": KINDS[field]}
        if sid in preferred:
            cond["preferred"] = True
            q["filters"][field].remove(sid)
            if not q["filters"][field]:
                del q["filters"][field]
            next(r for r in q["resolved"] if sid in r["standardIds"])["preferred"] = True
        conditions.append(cond)
    if target and target.get("similarToProjectId"):
        conditions.append({"key": f"c{len(conditions)}", "label": name, "field": "similarToProjectId",
                           "ids": [target["similarToProjectId"]], "kind": "비슷한 경험"})
    if any(k in (extra or {}) for k in ("minCareerYears", "maxCareerYears")):
        conditions.append({"key": f"c{len(conditions)}", "label": "경력", "field": "minCareerYears", "ids": [], "kind": "경력"})
    if "availability" in (extra or {}):
        conditions.append({"key": f"c{len(conditions)}", "label": "투입 가능", "field": "availability", "ids": [], "kind": "투입 가능"})
    return {"name": name, "query": q, "conditions": conditions}


def cases(standard):
    output = [case(name, specs, extra) for name, (specs, extra) in QUESTIONS.items()]
    output += [
        case("Python", [("Python", "skillIds", "S002")]),
        case("React", [("React", "skillIds", "S033")]),
        case("직접 보유기술 Java", [("보유 Java", "memberSkillIds", skill_mapping(standard)["S001"][0])]),
        case("끝난 Java 프로젝트", [("Java", "skillIds", "S001")], {"projectStatus": "ended"}),
        case("진행 중 Linux 프로젝트", [("Linux", "skillIds", "S270")], {"projectStatus": "ongoing"}),
        case("최근 5년 공공", [("공공", "domainIds", "D06")], {"period": {"from": "2021-01", "to": ASKED[:7]}}),
        case("같은 프로젝트 Java PM", [("Java", "skillIds", "S001"), ("PM", "roleIds", "R01")], {"sameProject": True}),
        case("Java PM 공공", [("Java", "skillIds", "S001"), ("PM", "roleIds", "R01"), ("공공", "domainIds", "D06")]),
        case("Java 필수 React 우대", [("Java", "skillIds", "S001"), ("React", "skillIds", "S033")], preferred=("S033",)),
        case("경력만", extra={"minCareerYears": 5}),
        case("조건 없음"),
        case("11월 투입 가능", extra={"availability": {"from": "2026-11", "to": "2026-11"}}),
    ]
    pid = standard["project"][0]["id"]
    output += [case("특정 프로젝트", [("프로젝트", "projectIds", pid)]),
               case("기준 프로젝트와 유사", target={"similarToProjectId": pid})]
    return output


class Checks:
    def __init__(self):
        self.stages = {}
        self.failures = []

    def equal(self, stage, expected, actual, context):
        stats = self.stages.setdefault(stage, {"checked": 0, "mismatches": 0, "maxAbsoluteError": 0.0})
        stats["checked"] += 1
        numeric = isinstance(expected, (int, float)) and isinstance(actual, (int, float))
        error = abs(expected - actual) if numeric else 0
        stats["maxAbsoluteError"] = max(stats["maxAbsoluteError"], error)
        same = error <= 1e-9 if isinstance(expected, float) and numeric else expected == actual
        if not same:
            stats["mismatches"] += 1
            self.failures.append({"stage": stage, **context, "expected": expected, "actual": actual})

    def report(self):
        return {"stages": {k: {**v, "mismatchRate": v["mismatches"] / v["checked"]} for k, v in self.stages.items()},
                "failureCount": len(self.failures), "failures": self.failures}


def audit_inputs(everyone, standard, checks):
    """개발용 템플릿 표 행·정답 ID로 입력을 별도 대조한다. loader의 parser/등급 함수는 쓰지 않는다."""
    from eval.recommend_reference import links
    gold = {}
    path = Path(DATA) / "gold_normalize.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if isinstance(row["gold"], str) and re.fullmatch(r"[A-Z]{1,3}\d{1,4}", row["gold"]):
            gold.setdefault(row["file_id"], {}).setdefault(row["line"], {}).setdefault(row["field"], []).append(row["gold"])
    relation = links(standard)
    for person in everyone:
        eid = person["employeeId"]
        lines = (Path(DATA) / "profiles" / f"{eid}.md").read_text(encoding="utf-8").splitlines()
        source = gold[eid]
        projects = [(number, fields) for number, fields in sorted(source.items()) if fields.get("project")]
        checks.equal("input_project_count", len(projects), len(person["projects"]), {"employeeId": eid})
        headers = next([cell.strip() for cell in text.strip().strip("|").split("|")]
                       for text in lines if text.startswith("| 프로젝트명 |"))
        for actual, (number, fields) in zip(person["projects"], projects):
            context = {"employeeId": eid, "line": number}
            cells = [cell.strip() for cell in lines[number - 1].strip().strip("|").split("|")]
            for field, gold_field in (("projectId", "project"), ("skillIds", "skills"), ("roleIds", "role")):
                expected = fields[gold_field][0] if field == "projectId" else fields.get(gold_field, [])
                checks.equal("input_project_ids", expected, actual[field], {**context, "field": field})
            for field in ("clientIds", "domainIds"):
                checks.equal("input_project_links", relation[field].get(fields["project"][0], []), actual[field], {**context, "field": field})
            for field, label in (("start", "시작일"), ("end", "종료일")):
                date = re.sub(r"-", "", cells[headers.index(label)])
                expected = f"{date[:4]}-{date[4:6]}-{date[6:]}" if re.fullmatch(r"\d{8}", date) else None
                checks.equal("input_project_dates", expected, actual[field], {**context, "field": field})
        expected_skills = []
        for number, fields in sorted(source.items()):
            if fields.get("member_skill"):
                level = lines[number - 1].strip().strip("|").split("|")[-1].strip()
                if level in ("하", "중", "상"):
                    expected_skills.append({"skillId": fields["member_skill"][0], "proficiency": {"하": 1, "중": 2, "상": 3}[level]})
        checks.equal("input_recorded_skills", expected_skills, person["skills"], {"employeeId": eid})
        career_header = next(i for i, line in enumerate(lines) if line.startswith("| 전체 경력 |"))
        text = lines[career_header + 2].strip().strip("|").split("|")[0].strip()
        match = re.match(r"\d+(?:\.\d+)?", text)
        checks.equal("input_career_years", float(match[0]) if match else None, person["careerYears"], {"employeeId": eid})


def validate(actual, expected, conditions, name, checks):
    context = {"case": name}
    checks.equal("axes", expected["axes"], actual["axes"], context)
    # 경력 표시 축을 빼면 조건 키·종류·대상 ID가 사례에 명시한 것과 같아야 한다.
    fields = ("key", "field", "ids", "kind")
    checks.equal("conditions", [{k: c[k] for k in fields} for c in conditions],
                 [{k: c[k] for k in fields} for c in actual["conditions"] if c["key"] != "career"], context)
    actual_rows = {r["employeeId"]: r for r in actual["rows"]}
    checks.equal("candidate_set", sorted(r["employeeId"] for r in expected["rows"]), sorted(actual_rows), context)
    for row in expected["rows"]:
        eid = row["employeeId"]
        found = actual_rows.get(eid, {})
        ctx = {**context, "employeeId": eid, "expectedEvidence": expected["evidence"][eid]}
        for key, detail in row["detail"].items():
            for field in ("grade", "rows", "total"):
                checks.equal(field, detail[field], found.get("detail", {}).get(key, {}).get(field), {**ctx, "condition": key})
        checks.equal("score_keys", sorted(row["scores"]), sorted(found.get("scores", {})), ctx)
        for key, value in row["scores"].items():
            checks.equal("axis_value", value, found.get("scores", {}).get(key), {**ctx, "condition": key})
            if value is not None:
                checks.equal("score_range", True, 0 <= value <= 1, {**ctx, "condition": key})
        for field in ("recommend", "rank", "recommended"):
            checks.equal(field, row.get(field), found.get(field), ctx)
    checks.equal("row_order", [r["employeeId"] for r in expected["rows"]], [r["employeeId"] for r in actual["rows"]], context)
    for key, sd in expected["spreads"].items():
        stats = next((s for s in actual["axisStats"] if s["key"] == key), {})
        checks.equal("axis_spread", sd, stats.get("sd"), {**context, "condition": key})
    for cond in conditions:
        key = cond["key"]
        if cond.get("preferred") or not expected["rows"] or key not in expected["rows"][0]["detail"]:
            continue  # 우대 미경험 점수 0은 명시한 예외. 경력·투입 가능은 등급 축이 아니다.
        ordered = sorted(expected["rows"], key=lambda r: (
            "하중상".index(r["detail"][key]["grade"]), r["detail"][key]["rows"], r["detail"][key]["total"]))
        for low, high in zip(ordered, ordered[1:]):
            low_value = actual_rows.get(low["employeeId"], {}).get("scores", {}).get(key)
            high_value = actual_rows.get(high["employeeId"], {}).get("scores", {}).get(key)
            checks.equal("hierarchy_order", True,
                         low_value is not None and high_value is not None and low_value <= high_value,
                         {**context, "condition": key, "lowerEmployeeId": low["employeeId"], "upperEmployeeId": high["employeeId"]})


def ranked_ids(result):
    return [r["employeeId"] for r in result["rows"] if r.get("rank") is not None]


def compare_orders(base, other):
    first, second = base[:10], other[:10]
    positions = {eid: i for i, eid in enumerate(other, 1)}
    shifts = [abs(i - positions[eid]) for i, eid in enumerate(base, 1) if eid in positions]
    return {"topK": len(first), "overlapCount": len(set(first) & set(second)),
            "top10Retention": len(set(first) & set(second)) / len(first) if first else None,
            "meanAbsoluteRankShift": sum(shifts) / len(shifts) if shifts else None,
            "maxAbsoluteRankShift": max(shifts, default=None), "sameEligibleCandidates": set(base) == set(other),
            "baselineOnly": sorted(set(base) - set(other)), "variantOnly": sorted(set(other) - set(base))}


def comparison_examples(base, other, expected, people_by_id):
    actual_pos, other_pos = {eid: i for i, eid in enumerate(base, 1)}, {eid: i for i, eid in enumerate(other, 1)}
    rows = {r["employeeId"]: r for r in expected["rows"]}
    different = [eid for eid in base if eid in other_pos and actual_pos[eid] != other_pos[eid]]
    top_changed = set(base[:10]) ^ set(other[:10])
    chosen = sorted(different, key=lambda eid: (eid not in top_changed, -abs(actual_pos[eid] - other_pos[eid]), eid))[:3]
    return [{"employeeId": eid, "ruleRank": actual_pos[eid], "simpleRank": other_pos[eid],
             "careerYears": people_by_id[eid].get("careerYears"), "detail": rows[eid]["detail"],
             "gradeSource": rows[eid]["gradeSource"], "scores": rows[eid]["scores"],
             "recommend": rows[eid].get("recommend"), "evidence": expected["evidence"][eid]} for eid in chosen]


def run_case(item, everyone, standard, checks):
    q = item["query"]
    result = search.search({"filters": q["filters"], "target": q["target"], "askedAt": ASKED}, everyone)
    if result["status"] != "ok":
        raise ValueError(f"{item['name']}: 검색 실패 {result}")
    found = result["candidates"]
    actual = evaluate.run({"query": q, "askedAt": ASKED}, {"search_people": result})["ranked"]
    expected = calculate(found, item["conditions"], q, ASKED, standard)
    validate(actual, expected, item["conditions"], item["name"], checks)
    repeated = evaluate.run({"query": q, "askedAt": ASKED}, {"search_people": result})["ranked"]
    checks.equal("reproducibility", actual, repeated, {"case": item["name"]})
    base_ids = ranked_ids(actual)
    by_id = {p["employeeId"]: p for p in found}
    ref_rows = {r["employeeId"]: r for r in expected["rows"]}
    simple = {
        "career": sorted(base_ids, key=lambda eid: (-(by_id[eid].get("careerYears") or 0), eid)),
        "related_rows": sorted(base_ids, key=lambda eid: (-sum(d["rows"] for d in ref_rows[eid]["detail"].values()), eid)),
    }
    comparisons = {name: {**compare_orders(base_ids, ids), "top10": ids[:10],
                          "examples": comparison_examples(base_ids, ids, expected, by_id)} for name, ids in simple.items()}
    comparisons["career"]["applicable"] = True
    comparisons["related_rows"]["applicable"] = bool(any(row["detail"] for row in expected["rows"]))
    sensitivity = {}
    for name, policy in VARIANTS.items():
        changed = calculate(found, item["conditions"], q, ASKED, standard, policy)
        changed_rows = {r["employeeId"]: r for r in changed["rows"]}
        grade_changes = sum(ref_rows[eid]["detail"][key]["grade"] != detail["grade"]
                            for eid, row in changed_rows.items() for key, detail in row["detail"].items())
        sensitivity[name] = {**compare_orders(base_ids, ranked_ids(changed)), "axes": changed["axes"],
                             "axesChanged": actual["axes"] != changed["axes"], "changedGrades": grade_changes,
                             "changedScoreCandidates": sum(ref_rows[eid]["scores"] != row["scores"] for eid, row in changed_rows.items()),
                             "top10": ranked_ids(changed)[:10]}
    return {"query": q, "candidates": len(found), "axes": actual["axes"], "top10": base_ids[:10],
            "duplicateProjectRows": sum(len(records) - len({p.get('projectId') for p in records}) for records in expected["evidence"].values()),
            "ranked": actual, "gradeSources": {source: sum(source == v for r in expected["rows"] for v in r["gradeSource"].values())
                                               for source in ("recorded", "fallback")},
            "comparisons": comparisons, "sensitivity": sensitivity}


def provenance():
    root = Path(ROOT).resolve()
    paths = sorted([*root.glob("src/**/*.py"), *root.glob("config/*.yml"), *Path(DATA).glob("profiles/*.md"),
                    Path(DATA) / "gold_normalize.jsonl", Path(__file__), root / "eval/recommend.py", root / "eval/recommend_reference.py"])
    return {"commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
            "worktreeDirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=root, text=True).strip()),
            "sha256": {str(p.resolve().relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(ROOT) / "out/eval/recommend-rules.json")
    parser.add_argument("--snapshot", type=Path)
    args = parser.parse_args()
    checks = Checks()
    standard = copy.deepcopy(_standard())
    everyone = people()
    audit_inputs(everyone, standard, checks)
    reports = {}
    for item in cases(standard):
        reports[item["name"]] = run_case(item, everyone, standard, checks)
        print(f"{item['name']}: {reports[item['name']]['candidates']}명")
    if args.snapshot:
        saved = json.loads(args.snapshot.read_text(encoding="utf-8"))
        for name in QUESTIONS:
            checks.equal("saved_snapshot_candidates", saved[name]["candidates"], reports[name]["candidates"], {"case": name})
            checks.equal("saved_snapshot_top10", [r["employeeId"] for r in saved[name]["top10"]], reports[name]["top10"], {"case": name})
            checks.equal("saved_snapshot_recommend", [r["recommend"] for r in saved[name]["top10"]],
                         [r.get("recommend") for r in reports[name]["ranked"]["rows"][:10]], {"case": name})
    report = {"schemaVersion": 1, "askedAt": ASKED, "data": "data/template", "people": len(everyone),
              "provenance": provenance(), "policies": {k: asdict(v) for k, v in VARIANTS.items()},
              "validation": checks.report(), "cases": reports}
    report["standardSHA256"] = hashlib.sha256(json.dumps(standard, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if args.snapshot:
        report["snapshot"] = {"path": str(args.snapshot), "sha256": hashlib.sha256(args.snapshot.read_bytes()).hexdigest()}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"불일치 {len(checks.failures)}건 → {args.out}")
    for failure in checks.failures[:5]:
        print({k: v for k, v in failure.items() if k != "expectedEvidence"})
    return int(bool(checks.failures))


if __name__ == "__main__":
    sys.exit(main())
