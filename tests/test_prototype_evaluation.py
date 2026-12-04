"""Prototype evaluation invariants; no remote model or credentials required."""
from __future__ import annotations

import json
import math
import unittest

from prototype.evaluation import evaluate_candidates, normalize_criteria, rank_and_visualize


def criterion(cid="java", rubric="responsibility_depth"):
    return {"id": cid, "label": cid, "requirement": f"{cid} 경력", "rubricId": rubric}


def row(eid, **values):
    return {"employeeId": eid, "evaluations": [
        {"criterionId": cid, "score": value, "status": "evaluated" if value is not None else "insufficient_evidence"}
        for cid, value in values.items()]}


class Catalog:
    counts = {"V001": 0, "V002": 3, "V003": 9}

    def basic(self, eid):
        if eid not in ("V001", "V002", "V003"):
            raise ValueError("unknown employee")
        return {"employeeId": eid, "name": eid, "careerYears": 10}

    def evidence(self, eid, focus=""):
        return {"employeeId": eid, "text": "Java API 설계 담당. Kafka 사용 기록.", "refs": [f"{eid}.md:L42"]}

    def project_count(self, eid, match):
        if match.get("domains") == ["없는도메인"]:
            raise ValueError("unknown")
        return self.counts[eid]

    def has_experience(self, eid, match):
        return self.counts[eid] > 0


def unexpected(*args):
    raise AssertionError("must not call Jev")


class CountAndCheckTest(unittest.TestCase):
    def test_richness_with_match_is_counted_by_code_into_bands(self):
        from prototype.evaluation import count_score
        self.assertEqual([count_score(n) for n in (0, 1, 2, 3, 4, 5, 7, 8, 11)], [0, 20, 40, 60, 60, 80, 80, 100, 100])
        richness = {**criterion("finance", "experience_richness"), "match": {"domains": ["금융"]}}
        result = evaluate_candidates(Catalog(), ["V001", "V002", "V003"], [richness], "찾아줘", unexpected)
        rows = {r["employeeId"]: r["evaluations"][0] for r in result["candidates"]}
        self.assertEqual([rows[e]["score"] for e in ("V001", "V002", "V003")], [0, 60, 100])
        self.assertEqual(rows["V002"]["projectCount"], 3)
        self.assertEqual(rows["V002"]["method"], "project_count")
        self.assertEqual(result["criteria"][0]["rubricVersion"], "prototype-score-v0.2")

    def test_existence_is_not_a_scored_criterion(self):
        with self.assertRaises(ValueError):
            evaluate_candidates(Catalog(), ["V001"], [criterion("kafka", "experience_exists")], "찾아줘", unexpected)

    def test_existence_check_with_match_uses_code_and_without_match_uses_jev_choice(self):
        from prototype.evaluation import check_requirements
        coded = check_requirements(Catalog(), ["V001", "V002"], [{"id": "k", "label": "금융", "requirement": "금융 경험",
                                   "rubricId": "experience_exists", "match": {"domains": ["금융"]}}], "찾아줘", unexpected)
        self.assertEqual(coded["status"], {"V001": "not_met", "V002": "met"})
        answers = {"V001": "met", "V002": "insufficient_evidence"}
        def client(state, questions):
            self.assertEqual(questions["check_0"]["type"], "choice")
            return {"answers": {"check_0": {"choice": answers[json.loads(state)["employeeId"]]}}}
        judged = check_requirements(Catalog(), ["V001", "V002"], [{"id": "p", "label": "결제 설계", "requirement": "결제 설계 경험",
                                    "rubricId": "experience_exists"}], "찾아줘", client)
        self.assertEqual(judged["status"], {"V001": "met", "V002": "insufficient_evidence"})

    def test_jev_limit_marks_overflow_as_failed_instead_of_calling(self):
        seen = []
        def client(state, questions):
            seen.append(json.loads(state)["employeeId"])
            return {"answers": {"support_0": {"choice": "supported"}, "score_0": {"score": 2}}}
        result = evaluate_candidates(Catalog(), ["V001", "V002", "V003"], [criterion()], "찾아줘", client, jev_limit=2)
        self.assertEqual(sorted(seen), ["V001", "V002"])
        self.assertEqual(result["candidates"][2]["evaluations"][0]["status"], "failed")
        self.assertTrue(any("2명" in n for n in result["notes"]))


class NormalizeTest(unittest.TestCase):
    def test_freezes_default_rubric_and_keeps_requirement_source(self):
        items = [{**criterion(), "sourceText": "Java 잘하는", "requirementEvidenceRef": "question:0-8"}]
        normalized = normalize_criteria(items)
        self.assertEqual(len(normalized[0]["levels"]), 5)
        self.assertEqual(normalized[0]["rubricVersion"], "prototype-score-v0.2")
        self.assertEqual(normalized[0]["requirementEvidenceRef"], "question:0-8")
        normalized[0]["levels"][0] = "changed"
        self.assertNotEqual(normalize_criteria(items)[0]["levels"][0], "changed")

    def test_rejects_duplicates_unknown_rubric_invalid_scale_and_excess(self):
        for items in ([criterion(), criterion()], [criterion(rubric="invented")],
                      [{**criterion(), "levels": ["only one"]}], [criterion(str(i)) for i in range(7)]):
            with self.assertRaises(ValueError):
                normalize_criteria(items)


class EvaluationTest(unittest.TestCase):
    def test_same_rubric_and_state_batch_preserve_fractional_score_and_low_confidence(self):
        calls = []
        def client(state, questions):
            calls.append((json.loads(state), questions))
            return {"answers": {
                "support_0": {"choice": "supported"}, "score_0": {"score": 2.5, "confidence": .1},
                "support_1": {"choice": "supported"}, "score_1": {"score": 1, "confidence": 1},
            }, "usage": {"input_tokens": 100, "output_tokens": 20}}
        result = evaluate_candidates(Catalog(), ["V002", "V001"],
                                     [criterion(), {**criterion("kafka"), "levels": ["없음", "있음"]}], "찾아줘", client)
        self.assertEqual([r["employeeId"] for r in result["candidates"]], ["V002", "V001"])
        self.assertEqual(result["candidates"][0]["evaluations"][0]["score"], 62.5)
        self.assertEqual(result["candidates"][0]["evaluations"][0]["confidence"], .1)
        self.assertEqual(result["candidates"][0]["evaluations"][1]["score"], 100)
        self.assertEqual(result["usage"]["input_tokens"], 200)
        self.assertEqual(calls[0][1], calls[1][1])
        self.assertEqual(len(calls[0][1]), 4)
        self.assertIn("sourceRefs", calls[0][0])

    def test_missing_evidence_is_null_even_if_score_is_high(self):
        def client(state, questions):
            return {"answers": {"support_0": {"choice": "insufficient_evidence"}, "score_0": {"score": 4}}}
        result = evaluate_candidates(Catalog(), ["V001"], [criterion()], "찾아줘", client)
        evaluation = result["candidates"][0]["evaluations"][0]
        self.assertIsNone(evaluation["score"])
        self.assertEqual(evaluation["status"], "insufficient_evidence")

    def test_no_evidence_skips_model_and_unknown_employee_is_rejected(self):
        class Empty(Catalog):
            def evidence(self, eid, focus=""):
                return {"text": "", "refs": []}
        def unexpected(*args):
            raise AssertionError("must not call")
        result = evaluate_candidates(Empty(), ["V001"], [criterion()], "찾아줘", unexpected)
        self.assertEqual(result["candidates"][0]["evaluations"][0]["status"], "insufficient_evidence")
        with self.assertRaises(ValueError):
            evaluate_candidates(Catalog(), ["V999"], [criterion()], "찾아줘", unexpected)
        with self.assertRaises(ValueError):
            evaluate_candidates(Catalog(), ["V001", "V001"], [criterion()], "찾아줘", unexpected)

    def test_provider_or_invalid_answer_is_failed_not_zero(self):
        clients = [lambda *_: (_ for _ in ()).throw(TimeoutError()),
                   lambda *_: {"answers": {}},
                   lambda *_: {"answers": {"support_0": {"choice": "supported"}, "score_0": {"score": 5}}},
                   lambda *_: {"answers": {"support_0": {"choice": "supported"}, "score_0": {"score": True}}},
                   lambda *_: {"answers": {"support_0": {"choice": "supported"}, "score_0": {"score": 2, "confidence": math.nan}}}]
        for client in clients:
            evaluation = evaluate_candidates(Catalog(), ["V001"], [criterion()], "찾아줘", client)["candidates"][0]["evaluations"][0]
            self.assertEqual(evaluation["status"], "failed")
            self.assertIsNone(evaluation["score"])


class RankingTest(unittest.TestCase):
    def setUp(self):
        self.criteria = [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]

    def test_distance_sort_and_ties_use_employee_id_without_exposing_distance(self):
        result = rank_and_visualize([row("V003", a=90, b=50), row("V002", a=50, b=90), row("V001", a=95, b=95)], self.criteria)
        self.assertEqual([r["employeeId"] for r in result["results"]], ["V001", "V002", "V003"])
        self.assertEqual(result["scatter"]["xCriterionId"], "a")
        self.assertTrue(all("distance" not in r and "fitScore" not in r for r in result["results"]))
        self.assertEqual([r["rank"] for r in result["results"]], [1, 2, 3])

    def test_null_is_excluded_from_shared_population_and_appended_unranked(self):
        result = rank_and_visualize([row("V003", a=None, b=100), row("V001", a=10, b=90), row("V002", a=90, b=20)], self.criteria)
        self.assertEqual(result["results"][-1]["employeeId"], "V003")
        self.assertNotIn("rank", result["results"][-1])
        self.assertEqual(len(result["scatter"]["points"]), 2)
        self.assertTrue(all(s["count"] == 2 for s in result["axisStats"]))
        self.assertAlmostEqual(next(s["std"] for s in result["axisStats"] if s["criterionId"] == "a"), 40)

    def test_zero_population_variance_has_no_scatter_or_fabricated_rank(self):
        result = rank_and_visualize([row("V003", a=None, b=20), row("V002", a=100, b=20), row("V001", a=100, b=20)], self.criteria)
        self.assertEqual(result["visualizationStatus"], "identical_evaluations")
        self.assertIsNone(result["scatter"])
        self.assertTrue(all("rank" not in r for r in result["results"]))
        self.assertEqual(result["results"][-1]["employeeId"], "V003")
        single = rank_and_visualize([row("V001", a=100), row("V002", a=100)], [{"id": "a"}])
        self.assertEqual(single["visualizationStatus"], "identical_evaluations")
        self.assertTrue(all("rank" not in r for r in single["results"]))

    def test_small_population_does_not_reselect_perfectly_correlated_axes(self):
        result = rank_and_visualize([row("V001", a=0, b=0, c=50), row("V002", a=100, b=90, c=40)], self.criteria + [{"id": "c"}])
        self.assertEqual(result["scatter"]["yCriterionId"], "b")
        self.assertTrue(any("5명 미만" in note for note in result["notes"]))

    def test_positive_redundancy_uses_next_axis_negative_relation_is_kept(self):
        criteria = self.criteria + [{"id": "c"}]
        redundant = [row(f"V{i}", a=a, b=b, c=c) for i, (a, b, c) in enumerate(
            [(0, 0, 20), (25, 20, 70), (50, 40, 30), (75, 60, 60), (100, 80, 40)])]
        result = rank_and_visualize(redundant, criteria)
        self.assertEqual(result["scatter"]["xCriterionId"], "a")
        self.assertEqual(result["scatter"]["yCriterionId"], "c")
        self.assertTrue(any("차순위" in note for note in result["notes"]))
        negative = [row(f"V{i}", a=a, b=100-a, c=c) for i, (a, c) in enumerate([(0, 20), (25, 70), (50, 30), (75, 60), (100, 40)])]
        result = rank_and_visualize(negative, criteria)
        self.assertEqual(result["scatter"]["yCriterionId"], "b")
        self.assertEqual(result["axisCorrelation"], -1)

    def test_no_alternative_keeps_axes_and_limit_is_after_statistics(self):
        candidates = [row(f"V{i}", a=i*20, b=i*15) for i in range(5)]
        result = rank_and_visualize(candidates, self.criteria, limit=2)
        self.assertEqual(len(result["results"]), 2)
        # Every evaluated candidate stays on the plot; only the displayed ones are highlighted.
        self.assertEqual(len(result["scatter"]["points"]), 5)
        self.assertEqual([p["employeeId"] for p in result["scatter"]["points"] if p["recommended"]], ["V4", "V3"])
        self.assertTrue(all(s["count"] == 5 for s in result["axisStats"]))
        self.assertEqual(result["results"][0]["employeeId"], "V4")
        self.assertTrue(any("대체할" in note for note in result["notes"]))

    def test_zero_one_candidate_and_zero_one_criterion(self):
        self.assertEqual(rank_and_visualize([], self.criteria)["visualizationStatus"], "no_candidates")
        self.assertEqual(rank_and_visualize([row("V1", a=10)], self.criteria)["visualizationStatus"], "single_candidate")
        self.assertEqual(rank_and_visualize([row("V1"), row("V2")], [])["visualizationStatus"], "no_criteria")
        result = rank_and_visualize([row("V1", a=10), row("V2", a=90), row("V3", a=None)], [{"id": "a"}])
        self.assertEqual([r["employeeId"] for r in result["results"]], ["V2", "V1", "V3"])
        self.assertIsNone(result["scatter"])
        self.assertEqual(result["visualizationStatus"], "single_criterion")

    def test_only_one_complete_candidate_and_malformed_score(self):
        result = rank_and_visualize([row("V1", a=10, b=20), row("V2", a=None, b=20)], self.criteria)
        self.assertEqual(result["visualizationStatus"], "insufficient_evaluations")
        for score in (-1, 101, math.inf, True):
            with self.assertRaises(ValueError):
                rank_and_visualize([row("V1", a=score, b=20), row("V2", a=10, b=20)], self.criteria)


if __name__ == "__main__":
    unittest.main()


class NoulTest(unittest.TestCase):
    """The original plan: each parsed requirement gets a Jev Noul fit probability, shown in %."""

    def test_each_requirement_is_one_noul_question_and_becomes_a_percent(self):
        from prototype.evaluation import evaluate_noul
        calls = []
        def client(state, questions):
            calls.append(questions)
            eid = json.loads(state)["employeeId"]
            return {"answers": {"noul_0": {"type": "noul", "noul": .9 if eid == "V001" else .2},
                                "noul_1": {"type": "noul", "noul": .5}}, "usage": {"input_tokens": 10}}
        criteria = [criterion("pay", "experience_richness"), criterion("kafka", "experience_exists")]
        result = evaluate_noul(Catalog(), ["V001", "V002"], criteria, "추천", client)
        self.assertEqual(len(calls), 2)
        self.assertEqual({q["type"] for q in calls[0].values()}, {"noul"})
        rows = {r["employeeId"]: r["evaluations"] for r in result["candidates"]}
        self.assertEqual([e["score"] for e in rows["V001"]], [90.0, 50.0])
        self.assertEqual(rows["V002"][0]["method"], "jev_noul")
        self.assertTrue(all(c["unit"] == "percent" for c in result["criteria"]))
        self.assertEqual(result["usage"]["input_tokens"], 20)

    def test_missing_or_invalid_noul_is_failed_not_zero(self):
        from prototype.evaluation import evaluate_noul
        for answer in ({}, {"noul_0": {"noul": 1.5}}, {"noul_0": {"noul": True}}):
            result = evaluate_noul(Catalog(), ["V001"], [criterion()], "추천", lambda *_: {"answers": answer})
            evaluation = result["candidates"][0]["evaluations"][0]
            self.assertEqual(evaluation["status"], "failed")
            self.assertIsNone(evaluation["score"])

    def test_noul_respects_the_jev_limit(self):
        from prototype.evaluation import evaluate_noul
        seen = []
        def client(state, questions):
            seen.append(json.loads(state)["employeeId"])
            return {"answers": {"noul_0": {"noul": .5}}}
        result = evaluate_noul(Catalog(), ["V001", "V002", "V003"], [criterion()], "추천", client, jev_limit=2)
        self.assertEqual(sorted(seen), ["V001", "V002"])
        self.assertEqual(result["candidates"][2]["evaluations"][0]["status"], "failed")

    def test_noul_question_names_the_item_even_if_the_requirement_is_terse(self):
        from prototype.evaluation import evaluate_noul
        asked = []
        def client(state, questions):
            asked.append(questions["noul_0"]["instructions"])
            return {"answers": {"noul_0": {"noul": .5}}}
        item = {"id": "pay", "label": "Java 기반 결제 시스템 설계 경험이 풍부", "requirement": "풍부한 경험", "rubricId": "experience_richness"}
        evaluate_noul(Catalog(), ["V001"], [item], "추천", client)
        self.assertIn("「Java 기반 결제 시스템 설계 경험이 풍부: 풍부한 경험」", asked[0])
