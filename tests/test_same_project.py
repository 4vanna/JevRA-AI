"""JEV-289: sameProject false는 조건 없음. LLM·BE 호출 없음"""
import copy
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "chatbot"))
import agent  # noqa: E402
import query as Q  # noqa: E402


class SameProjectTest(unittest.TestCase):
    FILTERS = {"roleIds": ["R11"], "personSkills": [["S033", "S034"]], "minCareerYears": 3,
               "careerScope": "total", "anyOf": [{"skillIds": ["S033", "S034"]}]}

    def build(self, source=None, base_value=None, **parsed):
        base = {"intent": "employee_search", "filters": {**self.FILTERS, "sameProject": base_value}, "target": {}}
        req = {"question": "같은 프로젝트 아니어도 돼", "askedAt": "2026-12-10"}
        if source == "pending":
            req["pending"] = base
        elif source == "history":
            req["history"] = [{"role": "assistant", "query": base}]
        before = copy.deepcopy(req)
        with mock.patch.object(Q, "link_conditions", return_value=([], None)):
            out = Q.build_query(req, {"intent": "employee_search", "conditions": [], **parsed})
        self.assertEqual(req, before)
        return out["filters"]

    def test_false_is_omitted(self):
        self.assertNotIn("sameProject", self.build(sameProject=False))

    def test_true_is_kept(self):
        self.assertIs(self.build(sameProject=True)["sameProject"], True)

    def test_false_clears_inherited_true(self):
        for source in ("pending", "history"):
            with self.subTest(source=source):
                self.assertEqual(self.build(source, True, sameProject=False), self.FILTERS)

    def test_unspecified_keeps_inherited_true(self):
        for source in ("pending", "history"):
            for parsed in ({}, {"sameProject": None}):
                with self.subTest(source=source, parsed=parsed):
                    self.assertEqual(self.build(source, True, **parsed), {**self.FILTERS, "sameProject": True})

    def test_false_and_absent_are_equal_on_both_sides(self):
        for want in ({}, {"sameProject": False}):
            for got in ({}, {"sameProject": False}):
                with self.subTest(want=want, got=got):
                    args = {"filters": {**self.FILTERS, **want}, "target": {}}
                    out = {"status": "ok", "candidates": [], "applied": {"filters": {**self.FILTERS, **got}}, "unapplied": []}
                    before = copy.deepcopy((args, out))
                    self.assertTrue(agent._same_conditions(args, out))
                    self.assertIsNone(agent.check({"tool": "search_people", "args": args}, out))
                    self.assertEqual((args, out), before)

    def test_inherited_false_matches_applied_without_same_project(self):
        for source in ("pending", "history"):
            with self.subTest(source=source):
                filters = self.build(source, False)
                self.assertIs(filters["sameProject"], False)
                self.assertTrue(agent._same_conditions({"filters": filters}, {"applied": {"filters": self.FILTERS}}))

    def test_true_still_requires_same_project(self):
        for other in ({}, {"sameProject": False}):
            for want, got in (({"sameProject": True}, other), (other, {"sameProject": True})):
                with self.subTest(want=want, got=got):
                    self.assertFalse(agent._same_conditions({"filters": want}, {"applied": {"filters": got}}))
        self.assertTrue(agent._same_conditions({"filters": {"sameProject": True}},
                                              {"applied": {"filters": {"sameProject": True}}}))

    def test_other_filters_and_target_still_mismatch(self):
        for field in self.FILTERS:
            with self.subTest(field=field):
                got = {k: v for k, v in self.FILTERS.items() if k != field}
                self.assertFalse(agent._same_conditions({"filters": {**self.FILTERS, "sameProject": False}},
                                                       {"applied": {"filters": got}}))
        self.assertFalse(agent._same_conditions({"filters": {"sameProject": False}, "target": {"employeeId": "V001"}},
                                               {"applied": {"filters": {}}}))

    def test_unapplied_fields_are_still_skipped(self):
        args = {"filters": {"sameProject": False, "roleIds": ["R11"], "minCareerYears": 3}}
        out = {"applied": {"filters": {"roleIds": ["R11"]}}, "unapplied": [{"field": "minCareerYears"}]}
        self.assertTrue(agent._same_conditions(args, out))


if __name__ == "__main__":
    unittest.main()
