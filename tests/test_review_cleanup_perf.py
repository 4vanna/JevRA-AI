"""#193: 월 경계 일치·검색 결과 독립성·원문 동시 요청과 요청별 토큰을 검증한다."""
import copy
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

import main
from src.chatbot import aggregate
from src.chatbot import backend
from src.chatbot import evidence
from src.chatbot import score
from src.chatbot import search
from src.preprocess.parser import parse_markdown
from src.chatbot.project_period import project_status


class ProjectStatusTest(unittest.TestCase):
    def test_month_boundaries_match_search_aggregate_and_evaluation(self):
        records = [{"projectId": "ended", "start": "2026-01", "end": "2026-11"},
                   {"projectId": "same-month", "start": "2026-12-01", "end": "2026-12-10"},
                   {"projectId": "open-end", "start": "2026-12", "end": None},
                   {"projectId": "future", "start": "2027-01", "end": None},
                   {"projectId": "no-start", "start": None, "end": "2026-11"},
                   {"projectId": "unknown", "start": None, "end": None},
                   {"projectId": "last-day", "start": "2026-12-31", "end": "2026-12-31"}]
        expected = {"ended": {"ended"}, "ongoing": {"same-month", "open-end", "last-day"}}
        for status, ids in expected.items():
            with self.subTest(status=status), patch.object(score, "project_links", return_value=({}, {})):
                people = [{"employeeId": p["projectId"], "projects": [p]} for p in records]
                filters = {"projectStatus": status}
                result = search.search({"askedAt": "2026-12-10", "filters": filters}, people)
                self.assertEqual({p["employeeId"] for p in result["candidates"]}, ids)
                person = {"projects": records}
                self.assertEqual({p["projectId"] for p in aggregate._records(person, filters, "2026-12")}, ids)
                self.assertEqual({p["projectId"] for p in score.evidence(person, {"filters": filters}, "2026-12-10")}, ids)
                self.assertEqual({p["projectId"] for p in records if project_status(p, "2026-12-10") == status}, ids)


class SearchWorkTest(unittest.TestCase):
    def test_returned_candidates_are_independent_and_input_remains_unchanged(self):
        people = [{"employeeId": "V1", "projects": [{"projectId": "P1", "skillIds": ["S1"]}]},
                  {"employeeId": "V2", "projects": []}]
        args = {"filters": {"skillIds": ["S1"]}}
        before = copy.deepcopy((args, people))
        result = search.search(args, people)
        self.assertEqual([p["employeeId"] for p in result["candidates"]], ["V1"])
        result["candidates"][0]["projects"][0]["skillIds"].append("S2")
        result["applied"]["filters"]["skillIds"].append("S2")
        self.assertEqual((args, people), before)

    def test_run_validates_once_and_bad_args_do_not_reach_backend(self):
        with patch.object(search, "_validate", wraps=search._validate) as validate, \
                patch.object(backend, "search", return_value={"candidates": []}) as fetch:
            self.assertEqual(search.run({}, {})["status"], "ok")
            self.assertEqual(validate.call_count, 1)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(search.run({"filters": {"unexpected": True}}, {})["kind"], "request")
            self.assertEqual(fetch.call_count, 1)


class EvidenceConcurrencyTest(unittest.TestCase):
    def previous(self):
        return {"search_people": {"status": "ok", "candidates": [
                    {"employeeId": "V1", "projects": []}, {"employeeId": "V2", "projects": []}]},
                "evaluate_candidates": {"status": "ok", "ranked": {"rows": [
                    {"employeeId": "V1", "recommended": True}, {"employeeId": "V2", "recommended": True}]}}}

    def test_fetches_overlap_keep_token_and_return_recommendation_order(self):
        together = threading.Barrier(2)
        second_done = threading.Event()
        seen = {}

        def fetch(eid):
            seen[eid] = backend.TOKEN.get()
            together.wait(timeout=5)  # 순차 호출이면 실패한다.
            if eid == "V1":
                self.assertTrue(second_done.wait(timeout=5))
            else:
                second_done.set()
            return f"# 구성원 {eid}\n원문"

        token = backend.TOKEN.set("request-token")
        try:
            result = evidence.collect({}, self.previous(), standard={}, fetch_profile=fetch)
        finally:
            backend.TOKEN.reset(token)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(seen, {"V1": "request-token", "V2": "request-token"})
        self.assertEqual([p["employeeId"] for p in result["evidence"]], ["V1", "V2"])

    def test_missing_profile_and_network_failure_keep_existing_contract(self):
        def missing(eid):
            if eid == "V2":
                raise backend.BackendError("missing", "missing")
            return f"# 구성원 {eid}"

        result = evidence.collect({}, self.previous(), standard={}, fetch_profile=missing)
        self.assertEqual([p["profileStatus"] for p in result["evidence"]], ["available", "missing"])
        with patch.object(backend, "profile_md", side_effect=backend.BackendError("network", "offline")):
            result = evidence.collect({}, self.previous(), standard={})
        self.assertEqual((result["status"], result["kind"]), ("error", "network"))

    def test_header_reader_matches_parser_without_parsing_profile_tables(self):
        for text in ("# 구성원 V1\n| 표 | 값 |\n", "# JevRA 경력 템플릿\n",
                     "# 구성원 V1\n# 구성원 V2\n", "#\n구성원 V1", "# 구성원\nV1",
                     "#\t구성원\u2003V1\r\n", "본문\n# 구성원 V1\n"):
            with self.subTest(text=text):
                self.assertEqual(evidence._profile_id(text), parse_markdown(text, "test").person_id)


if __name__ == "__main__":
    unittest.main()
