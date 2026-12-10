"""#188: 손계산 기대값, 경계/결측/중복/우대, 독립 계산기, 오류 탐지, 민감도 측정 단위."""
import copy
import itertools
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
import recommend_reference as reference
import recommend_rules as rules
import score

STANDARD = {"skill": [{"id": "S1", "name": "Java"}],
            "member_skill": [{"id": "MS1", "name": "Java"}, {"id": "MS2", "name": "Java"}],
            "project_client": [{"project_id": "REF", "client_id": "CSTD"}],
            "project_domain": [{"project_id": "REF", "domain_id": "DSTD"}]}
JAVA = ("Java", "skillIds", "S1")


def person(eid, years, projects=(), proficiency=None):
    return {"employeeId": eid, "careerYears": years, "projects": list(projects),
            "skills": [] if proficiency is None else [{"skillId": "MS1", "proficiency": proficiency}]}


def project(pid="P1", **extra):
    return {"projectId": pid, "skillIds": ["S1"], "start": "2025-01", "end": "2025-12", **extra}


class ReferenceTest(unittest.TestCase):
    def test_hand_calculated_axis_values_and_grade_boundaries(self):
        triples = [(0, 0, 0), (1, 1, 1), (2, 2, 3)]
        hand = [0.0, 0.5833, 0.9722]
        self.assertEqual(reference.axis_scores(triples, reference.Policy()), hand)
        self.assertEqual(rules.evaluate.axis_values(triples), hand)
        for years, count, expected in ((2.999, 1, 0), (3, 2, 1), (9.999, 3, 1), (10, 4, 2), (10, 0, 1)):
            with self.subTest(years=years, count=count):
                self.assertEqual(reference.grade(person("A", years), {"field": "skillIds", "ids": ["S1"]},
                                                 count, {"S1": ["MS1"]}, reference.Policy()), (expected, "fallback"))

    def test_recorded_priority_multiple_mapping_and_invalid_fallback(self):
        cond = {"field": "skillIds", "ids": ["S1", "S2"]}
        p = person("A", 1, proficiency=3)
        p["skills"].append({"skillId": "MS2", "proficiency": 2})
        self.assertEqual(reference.grade(p, cond, 0, {"S1": ["MS1"], "S2": ["MS2"]}, reference.Policy()), (2, "recorded"))
        for invalid in (None, "상", 0, 4):
            self.assertEqual(reference.grade(person("A", 12, proficiency=invalid), cond, 4,
                                             {"S1": ["MS1"]}, reference.Policy()), (2, "fallback"))
        self.assertEqual(reference.skill_mapping(STANDARD), {"S1": ["MS1"]})

    def test_count_is_rows_not_unique_projects_or_duplicate_ids_in_one_row(self):
        records = [project(skillIds=["S1", "S1"])] * 2
        normalized = reference.project_rows(person("A", 5, records), {}, rules.ASKED, reference.links(STANDARD))
        self.assertEqual(reference.related_count(normalized, {"field": "skillIds", "ids": ["S1"]}, {}), 2)
        self.assertEqual(len({p["projectId"] for p in normalized}), 1)

    def test_status_and_period_boundaries(self):
        p = person("A", 5, [project("end", end="2026-09-30"), project("now", end="2026-10-31"),
                             project("open", end=None), project("future", start="2026-11", end=None),
                             project("no-start", start=None, end=None)])
        for status, expected in (("ended", ["end"]), ("ongoing", ["now", "open"])):
            rows = reference.project_rows(p, {"filters": {"projectStatus": status}}, rules.ASKED, reference.links(STANDARD))
            self.assertEqual([r["projectId"] for r in rows], expected)
        rows = reference.project_rows(p, {"filters": {"period": {"from": "2026-10", "to": "2026-10"},
                                                       "projectStatus": "ongoing"}}, rules.ASKED, reference.links(STANDARD))
        self.assertEqual([r["projectId"] for r in rows], ["now", "open"])

    def test_explicit_empty_reference_values_win_and_order_does_not_matter(self):
        links = reference.links(STANDARD)
        people = [person("A", 5, [project("REF", clientIds=[], domainIds=["DBE"])]),
                  person("B", 5, [project("REF")])]
        for ordered in (people, list(reversed(people))):
            ref = reference.reference_project("REF", ordered, links)
            self.assertEqual(ref, {"clientIds": [], "domainIds": ["DBE"]})
        rows = reference.project_rows(person("A", 5, [project("REF", clientIds=[])]), {}, rules.ASKED, links)
        self.assertEqual((rows[0]["clientIds"], rows[0]["domainIds"]), ([], ["DSTD"]))

    def test_axis_hierarchy_grid_including_rounding(self):
        triples = [(g, n, n + extra) for g, n, extra in itertools.product(range(3), range(6), range(4))]
        expected = reference.axis_scores(triples, reference.Policy())
        self.assertEqual(rules.evaluate.axis_values(triples), expected)
        self.assertEqual(expected, sorted(expected))
        self.assertTrue(all(0 <= x <= 1 for x in expected))


class PipelineOracleTest(unittest.TestCase):
    def evaluate(self, case, people):
        standard_links = ({"REF": ["CSTD"]}, {"REF": ["DSTD"]})
        with patch.object(rules.evaluate, "member_skill_ids", return_value={"S1": ["MS1"]}), \
                patch("query.member_skill_ids", return_value={"S1": ["MS1"]}), \
                patch.object(rules.evaluate, "project_links", return_value=standard_links), \
                patch.object(score, "project_links", return_value=standard_links):
            actual = rules.evaluate.run({"query": case["query"], "askedAt": rules.ASKED},
                                        {"search_people": {"candidates": people}})["ranked"]
        expected = reference.calculate(people, case["conditions"], case["query"], rules.ASKED, STANDARD)
        checks = rules.Checks()
        rules.validate(actual, expected, case["conditions"], case["name"], checks)
        self.assertEqual(checks.failures, [])
        return actual, expected

    def test_zero_one_many_conditions_missing_data_empty_candidates_and_top10(self):
        people = [person("A", 1, [project()], 3), person("B", 12, [project()] * 4, 1),
                  person("C", None, [project()], 2)]
        one, _ = self.evaluate(rules.case("one", [JAVA]), people)
        self.assertEqual([r["employeeId"] for r in one["rows"]], ["A", "B", "C"])
        self.assertIsNone(one["rows"][-1]["rank"])
        for case in (rules.case("zero"), rules.case("career", extra={"minCareerYears": 5}),
                     rules.case("many", [JAVA, ("role", "roleIds", "R1"), ("client", "clientIds", "C1")])):
            for data in (people, [], [person(str(i), i, [project()] * i) for i in range(15)]):
                with self.subTest(case=case["name"], size=len(data)):
                    self.evaluate(case, data)

    def test_hand_calculated_two_axis_recommendation_and_stable_ties(self):
        rows = [{"employeeId": "A", "scores": {"a": 0.4, "b": 0.2}},
                {"employeeId": "B", "scores": {"a": 0.4, "b": 0.2}}]
        result = rules.evaluate.order(rows, ["a", "b"], [0.5, 0.5])
        self.assertEqual([r["employeeId"] for r in result], ["A", "B"])
        self.assertEqual([r["recommend"] for r in result], [0.2929, 0.2929])
        self.assertEqual([r["rank"] for r in result], [1, 2])

    def test_preferred_no_experience_is_zero_and_availability_unknown_is_unranked(self):
        preferred = rules.case("preferred", [JAVA], preferred=("S1",))
        actual, _ = self.evaluate(preferred, [person("A", 20), person("B", 1, [project()])])
        self.assertEqual(next(r for r in actual["rows"] if r["employeeId"] == "A")["scores"]["c0"], 0)
        available = rules.case("available", extra={"availability": {"from": "2026-11", "to": "2026-11"}})
        actual, _ = self.evaluate(available, [person("A", 5, [project(end=None)]), person("B", 6),
                                            person("C", 7, [project(end="2026-12")])])
        self.assertIsNone(next(r for r in actual["rows"] if r["employeeId"] == "A")["rank"])

    def test_checker_detects_changed_count_score_and_rank(self):
        case = rules.case("Java", [JAVA])
        actual, expected = self.evaluate(case, [person("A", 1, [project()], 3), person("B", 12, [project()], 1)])
        broken = copy.deepcopy(actual)
        broken["rows"][0]["detail"]["c0"]["rows"] += 1
        broken["rows"][0]["scores"]["c0"] = 0.1234
        broken["rows"][0]["rank"] = 99
        checks = rules.Checks()
        rules.validate(broken, expected, case["conditions"], "broken", checks)
        self.assertTrue({"rows", "axis_value", "rank"} <= {f["stage"] for f in checks.failures})


class SensitivityTest(unittest.TestCase):
    def test_retention_denominator_and_empty_pool(self):
        self.assertEqual(rules.compare_orders(["A", "B"], ["B", "C"])["top10Retention"], 0.5)
        self.assertIsNone(rules.compare_orders([], [])["top10Retention"])
        self.assertFalse(rules.compare_orders(["A"], [])["sameEligibleCandidates"])

    def test_variants_change_fallback_boundary_but_not_recorded_grade(self):
        cond = {"field": "skillIds", "ids": ["S1"]}
        mapping = {"S1": ["MS1"]}
        self.assertEqual(reference.grade(person("A", 9.5), cond, 4, mapping, reference.Policy()), (1, "fallback"))
        self.assertEqual(reference.grade(person("A", 9.5), cond, 4, mapping, rules.VARIANTS["years_minus_10pct"]), (2, "fallback"))
        for policy in rules.VARIANTS.values():
            self.assertEqual(reference.grade(person("A", 9.5, proficiency=1), cond, 4, mapping, policy), (0, "recorded"))

    def test_variants_leave_inputs_unchanged(self):
        case = rules.case("one", [JAVA])
        people = [person("A", 9.5, [project()] * 4), person("B", 12, [project()], 3)]
        before = copy.deepcopy((people, case, STANDARD))
        for policy in rules.VARIANTS.values():
            reference.calculate(people, case["conditions"], case["query"], rules.ASKED, STANDARD, policy)
        self.assertEqual((people, case, STANDARD), before)


class SourceAuditTest(unittest.TestCase):
    def test_raw_template_and_gold_are_checked_without_loader_functions(self):
        lines = ["# 경력 템플릿", "| 전체 경력 | 근속연수 |", "| --- | --- |", "| 12년 | 3년 |",
                 "## 보유기술", "| 보유 기술 | 숙련도 |", "| --- | --- |", "| Java | 상 |",
                 "## 프로젝트", "| 프로젝트명 | 시작일 | 종료일 |", "| --- | --- | --- |",
                 "| 예제 | 20250101 | 20251231 |"]
        gold = [{"file_id": "V1", "line": line, "field": field, "gold": value}
                for line, field, value in ((8, "member_skill", "MS1"), (12, "project", "P1"),
                                           (12, "skills", "S1"), (12, "role", "R1"))]
        p = person("V1", 12, [project(start="2025-01-01", end="2025-12-31", roleIds=["R1"], clientIds=[], domainIds=[])], 3)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "profiles").mkdir()
            (directory / "profiles/V1.md").write_text("\n".join(lines), encoding="utf-8")
            (directory / "gold_normalize.jsonl").write_text("\n".join(json.dumps(g) for g in gold), encoding="utf-8")
            with patch.object(rules, "DATA", tmp):
                checks = rules.Checks()
                rules.audit_inputs([p], STANDARD, checks)
                self.assertEqual(checks.failures, [])
                p["projects"].append(copy.deepcopy(p["projects"][0]))
                p["skills"][0]["proficiency"] = 2
                checks = rules.Checks()
                rules.audit_inputs([p], STANDARD, checks)
                self.assertEqual({f["stage"] for f in checks.failures}, {"input_project_count", "input_recorded_skills"})


if __name__ == "__main__":
    unittest.main()
