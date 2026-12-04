"""⑤-5 연결 확인 (query.link_conditions · linked_or_ask · choose). LLM②·Jev 는 가짜로 바꿔 끼운다.

    cd ai && python -m unittest tests.test_link_check
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "chatbot"))
import query  # noqa: E402
from llm import LLMError  # noqa: E402

REQ = {"question": "결제 시스템 설계 경험 있는 Java 개발자", "askedAt": "2026-12-04"}
COND = {"field": "projectIds", "text": "결제 시스템 설계", "alias": "", "marked": False, "keywords": ["결제"]}


def link(pick):
    """pick: pick_ids 대신 (예외면 LLM 실패)"""
    with mock.patch.object(query, "jev_candidates", return_value={}), mock.patch.object(query, "pick_ids", side_effect=pick):
        return query.link_conditions(REQ["question"], [COND])[0]


def row(text, status, suggestions=()):
    return {"text": text, "field": "projectIds", "standardIds": ["S001"] if status == "linked" else [], "status": status,
            "suggestions": [{"standardId": f"P{i}", "field": "projectIds", "name": f"후보{i}"} for i in suggestions]}


def q(*rows):
    return {"type": "query", "intent": "employee_search", "filters": {}, "target": {}, "resolved": list(rows), "limit": 20}


class LinkTest(unittest.TestCase):
    def test_undecided_keeps_top3_candidates(self):
        r = link(LLMError("실패"))[0]
        self.assertEqual(r["status"], "unresolved")
        self.assertTrue(0 < len(r["suggestions"]) <= query.CANDIDATE_TOP)
        self.assertTrue(all(s["field"] and s["name"] for s in r["suggestions"]))

    def test_llm_says_none_means_no_candidates(self):
        r = link(lambda question, todo: {0: {"i": 0, "status": "none", "ids": []}})[0]
        self.assertEqual((r["status"], r["suggestions"]), ("unresolved", []))


class CheckTest(unittest.TestCase):
    def test_candidates_ask_with_3_options_skip_and_other(self):
        out = query.linked_or_ask(REQ, q(row("Java", "linked"), row("결제", "unresolved", [1, 2, 3])))
        self.assertEqual((out["type"], out["about"]), ("clarify", "candidate"))
        labels = [o["label"] for o in out["options"]]
        self.assertEqual(labels, ["후보1", "후보2", "후보3", "「결제」 빼고 찾기", query.OTHER["label"]])
        self.assertEqual(out["pending"]["intent"], "employee_search")

    def test_no_candidates_continue_with_rest(self):
        given = q(row("Java", "linked"), row("결제", "unresolved"))
        self.assertIs(query.linked_or_ask(REQ, given), given)

    def test_nothing_linked_is_not_found(self):
        out = query.linked_or_ask(REQ, q(row("결제", "unresolved")))
        self.assertEqual((out["type"], out["reason"]), ("notice", "NOT_FOUND"))

    def test_all_linked_passes(self):
        given = q(row("Java", "linked"))
        self.assertIs(query.linked_or_ask(REQ, given), given)

    def test_pick_candidate_adds_condition(self):
        ask = query.linked_or_ask(REQ, q(row("Java", "linked"), row("결제", "unresolved", [1])))
        out = query.respond({**REQ, "pending": ask["pending"], "option": ask["options"][0]})
        self.assertEqual(out["type"], "query")
        self.assertEqual(out["filters"]["projectIds"], ["P1"])

    def test_skip_only_condition_is_not_found(self):
        ask = query.linked_or_ask(REQ, q(row("결제", "unresolved", [1])))
        out = query.respond({**REQ, "pending": ask["pending"], "option": {"label": "「결제」 빼고 찾기"}})
        self.assertEqual(out["reason"], "NOT_FOUND")

    def test_skip_keeps_other_conditions(self):
        ask = query.linked_or_ask(REQ, q(row("Java", "linked"), row("결제", "unresolved", [1])))
        out = query.respond({**REQ, "pending": ask["pending"], "option": {"label": "「결제」 빼고 찾기"}})
        self.assertEqual(out["type"], "query")


if __name__ == "__main__":
    unittest.main()
