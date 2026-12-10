"""JEV-274: 코드 리뷰에서 나온 챗봇 동작 문제 (#191). 외부 호출 없음

    python -m unittest tests/test_review_chatbot_behavior.py
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src", "chatbot"))
import query as Q  # noqa: E402
import score  # noqa: E402
from test_chatbot_query import ASKED, R, respond  # noqa: E402   ASKED = 2026-11-25

JAVA = [R("Java", "skillIds", ["S001"])]


class MonthTest(unittest.TestCase):
    """1. "N월"은 투입 시점, 지난 달이거나 투입과 관계없는 목적이면 수행 시기"""
    def month(self, text, past=False):
        r = Q.resolve_month(text, ASKED, past)
        return r and r["from"]

    def test_resolve_month(self):
        for text, past, expected in (("5월", False, "2027-05"), ("5월", True, "2026-05"), ("12월", True, "2025-12"),
                                     ("작년 3월", False, "2025-03"), ("올해 3월", False, "2026-03"), ("내년 3월", False, "2027-03"),
                                     ("2023년 5월", False, "2023-05"), ("13월", False, None), ("2027년 13월", False, None)):
            with self.subTest(text=text, past=past):
                self.assertEqual(self.month(text, past), expected)

    def test_project_timing_is_period(self):
        out, _ = respond("2023년 5월에 진행한 프로젝트에서 Java 쓴 사람", resolved=JAVA)
        self.assertNotIn("availability", out["filters"])
        self.assertEqual(out["filters"]["period"], {"from": "2023-05", "to": "2023-05"})

    def test_bare_month_for_search_is_latest_past_month(self):
        out, _ = respond("작년 3월에 끝난 프로젝트에서 Java 쓴 사람", resolved=JAVA, status="ended")
        self.assertEqual(out["filters"]["period"], {"from": "2025-03", "to": "2025-03"})

    def test_staffing_month_stays_availability(self):
        for intent in Q.TIME_INTENTS:
            with self.subTest(intent=intent):
                out, _ = respond("5월에 투입 가능한 Java 개발자", resolved=JAVA, intent=intent)
                self.assertEqual(out["filters"]["availability"], {"from": "2027-05", "to": "2027-05"})
                self.assertNotIn("period", out["filters"])

    def test_invalid_month_is_dropped(self):
        out, _ = respond("2027년 13월에 투입 가능한 Java 개발자", resolved=JAVA, intent="available_staff")
        self.assertNotIn("availability", out.get("filters") or {})


class BackendProjectLinksTest(unittest.TestCase):
    """3. 평가도 검색과 같은 BE 참여 기록의 고객사·도메인을 쓴다 (없을 때만 표준 목록)"""
    DETAIL = {"employeeId": "V001", "projects": [
        {"projectId": "P0001", "clientIds": ["C99"], "domainIds": [], "start": "2024-01", "end": "2024-06"},
        {"projectId": "P0002", "start": "2024-07", "end": "2024-12"}]}

    def test_candidate_keeps_be_links_and_evidence_prefers_them(self):
        c = score.candidate(self.DETAIL, "2026-12-09")
        self.assertEqual((c["projects"][0]["clientIds"], c["projects"][0]["domainIds"]), (["C99"], []))
        self.assertNotIn("clientIds", c["projects"][1])
        links = ({"P0001": ["C01"], "P0002": ["C02"]}, {"P0001": ["D01"], "P0002": ["D02"]})
        with mock.patch.object(score, "project_links", return_value=links):
            ev = score.evidence(c, {"filters": {}}, "2026-12-09")
        self.assertEqual([(p["clientIds"], p["domainIds"]) for p in ev], [(["C99"], []), (["C02"], ["D02"])])


if __name__ == "__main__":
    unittest.main()
