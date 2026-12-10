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
import backend  # noqa: E402
import evaluate  # noqa: E402
from test_chatbot_query import ASKED, R, respond  # noqa: E402   ASKED = 2026-11-25

JAVA = [R("Java", "skillIds", ["S001"])]


class MonthTest(unittest.TestCase):
    """N월은 기본 투입 시점, 지난 일 표현이 있으면 수행 시기"""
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
        out, _ = respond("5월에 진행한 프로젝트에서 Java 쓴 사람", resolved=JAVA)
        self.assertEqual(out["filters"]["period"], {"from": "2026-05", "to": "2026-05"})

    def test_staffing_month_stays_availability(self):
        for intent in ("available_staff", "short_term_support", "employee_search"):
            with self.subTest(intent=intent):
                out, _ = respond("5월에 투입 가능한 Java 개발자", resolved=JAVA, intent=intent)
                self.assertEqual(out["filters"]["availability"], {"from": "2027-05", "to": "2027-05"})
                self.assertNotIn("period", out["filters"])

    def test_invalid_month_is_dropped(self):
        out, _ = respond("2027년 13월에 투입 가능한 Java 개발자", resolved=JAVA, intent="available_staff")
        self.assertEqual((out["type"], out["about"]), ("clarify", "time"))
        self.assertNotIn("availability", out["pending"]["filters"])

    def test_performance_month_keeps_inherited_availability(self):
        for text in ("2023년 5월에 진행한 프로젝트 경험도", "5월에 진행한 프로젝트 경험도"):
            for source in ("history", "pending"):
                with self.subTest(text=text, source=source):
                    base = {"intent": "available_staff", "filters": {"availability": {"from": "2026-12", "to": "2026-12"}}, "target": {}}
                    kwargs = {"pending": base} if source == "pending" else {"history": [{"role": "assistant", "query": base}]}
                    out, _ = respond(text, resolved=JAVA, intent="available_staff", **kwargs)
                    self.assertEqual(out["type"], "query")
                    self.assertEqual(out["filters"]["availability"], base["filters"]["availability"])
                    self.assertEqual(out["filters"]["period"]["from"], "2023-05" if "2023" in text else "2026-05")

    def test_multiple_months_are_classified_separately(self):
        for text in ("2023년 5월에 진행한 프로젝트 하고 다음 달 투입 가능한 Java",
                     "다음 달 투입 가능한 Java 중 2023년 5월에 진행한 프로젝트 경험자"):
            with self.subTest(text=text):
                out, _ = respond(text, resolved=JAVA, intent="available_staff")
                self.assertEqual(out["filters"]["period"], {"from": "2023-05", "to": "2023-05"})
                self.assertEqual(out["filters"]["availability"], {"from": "2026-12", "to": "2026-12"})

    def test_year_modifier_does_not_add_period(self):
        out, _ = respond("올해 12월에 투입 가능한 Java", resolved=JAVA, intent="available_staff")
        self.assertEqual(out["filters"]["availability"]["from"], "2026-12")
        self.assertNotIn("period", out["filters"])

    def test_month_is_classified_before_purpose_choice(self):
        out, _ = respond("5월에 진행한 Java 프로젝트", branch="CLARIFY_PURPOSE", resolved=JAVA)
        chosen = Q.respond({"pending": out["pending"], "option": {"intent": "employee_search"}})
        self.assertEqual(chosen["filters"]["period"]["from"], "2026-05")
        self.assertNotIn("availability", chosen["filters"])

    def test_named_clarify_target_classifies_month(self):
        out, _ = respond("5월에 진행한 프로젝트의 김민수", branch="CLARIFY_TARGET", name="김민수")
        self.assertEqual(out["type"], "query")
        self.assertEqual(out["filters"]["period"]["from"], "2026-05")
        self.assertNotIn("availability", out["filters"])

    def test_free_time_is_availability_even_for_employee_search(self):
        out, _ = respond("5월에 시간 되는 Java 개발자", resolved=JAVA, intent="employee_search")
        self.assertEqual(out["filters"]["availability"]["from"], "2027-05")
        self.assertNotIn("period", out["filters"])

    def test_performance_words_use_latest_month(self):
        for word in ("진행한", "했던", "한", "끝난", "종료된", "수행한", "참여했던", "마친"):
            with self.subTest(word=word):
                out, _ = respond(f"12월에 {word} 프로젝트에서 Java 쓴 사람", resolved=JAVA)
                self.assertEqual(out["filters"]["period"]["from"], "2025-12")
                self.assertNotIn("availability", out["filters"])

    def test_separated_year_modifier_applies_to_month(self):
        out, _ = respond("작년에 3월에 끝난 프로젝트에서 Java 쓴 사람", resolved=JAVA)
        self.assertEqual(out["filters"]["period"], {"from": "2025-03", "to": "2025-03"})
        self.assertNotIn("availability", out["filters"])


class BackendProjectLinksTest(unittest.TestCase):
    """3. 평가도 검색과 같은 BE 참여 기록의 고객사·도메인을 쓴다 (없을 때만 표준 목록)"""
    DETAIL = {"employeeId": "V001", "participations": [
        {"projectId": "P0001", "clients": [{"clientId": "C99"}], "domains": [], "startMonth": "2024-01", "endMonth": "2024-06"},
        {"projectId": "P0002", "startMonth": "2024-07", "endMonth": "2024-12"}]}

    def test_candidate_keeps_be_links_and_evidence_prefers_them(self):
        c = score.candidate(backend._person(self.DETAIL), ASKED)
        self.assertEqual((c["projects"][0]["clientIds"], c["projects"][0]["domainIds"]), (["C99"], []))
        self.assertNotIn("clientIds", c["projects"][1])
        links = ({"P0001": ["C01"], "P0002": ["C02"]}, {"P0001": ["D01"], "P0002": ["D02"]})
        with mock.patch.object(score, "project_links", return_value=links):
            ev = score.evidence(c, {"filters": {}}, "2026-12-09")
        self.assertEqual([(p["clientIds"], p["domainIds"]) for p in ev], [(["C99"], []), (["C02"], ["D02"])])

    def test_similar_reference_uses_record_then_standard(self):
        links = ({"REF": ["C01"]}, {"REF": ["D01"]})
        p = {"projectId": "OTHER", "clientIds": ["C99"], "domainIds": ["D99"]}
        cond = {"field": "similarToProjectId", "ids": ["REF"]}
        for fields, expected in (({"clientIds": ["C99"], "domainIds": ["D99"]}, 1),
                                 ({"clientIds": [], "domainIds": []}, 0), ({}, 0)):
            with self.subTest(fields=fields), mock.patch.object(score, "project_links", return_value=links), \
                    mock.patch.object(evaluate, "project_links", return_value=links):
                records = [{"projectId": "REF", **fields}]
                ref = score.project_reference("REF", records)
                self.assertEqual(score._hits(p, {}, "REF", ref), expected)
                self.assertEqual(evaluate.related([p], cond, records), expected)
                if not fields:
                    self.assertEqual(ref, {"clientIds": ["C01"], "domainIds": ["D01"]})

    def test_evaluate_finds_reference_in_other_candidates_before_period_filter(self):
        people = [{"employeeId": "V001", "projects": [{"projectId": "OTHER", "clientIds": ["C99"], "domainIds": [],
                                                        "start": "2024-01", "end": "2024-06"}]},
                  {"employeeId": "V002", "projects": [{"projectId": "REF", "clientIds": ["C99"], "domainIds": [],
                                                        "start": "2020-01", "end": "2020-06"}]}]
        q = {"target": {"similarToProjectId": "REF"}, "filters": {"period": {"from": "2024-01", "to": "2024-12"}}}
        with mock.patch.object(score, "project_links", return_value=({}, {})), \
                mock.patch.object(evaluate, "project_links", return_value=({}, {})):
            out = evaluate.run({"query": q, "askedAt": ASKED}, {"search_people": {"candidates": people}})
        rows = {r["employeeId"]: r for r in out["ranked"]["rows"]}
        self.assertEqual(rows["V001"]["detail"]["c0"]["rows"], 1)
        self.assertEqual(rows["V002"]["detail"]["c0"]["rows"], 0)

    def test_score_passes_shared_reference_to_candidate_text(self):
        q = {"target": {"similarToProjectId": "REF"}, "filters": {}}
        ref = {"clientIds": ["C99"], "domainIds": []}
        cands = [{"employeeId": "V001", "projects": []},
                 {"employeeId": "V002", "projects": [{"projectId": "REF", **ref}]}]
        with mock.patch.object(score, "project_links", return_value=({}, {})), \
                mock.patch.object(score, "candidate_text", return_value="근거") as text, \
                mock.patch.object(score, "_jev", return_value={"answers": {}}):
            score.judge_condition({"key": "c0", "label": "비슷한 경험"}, {"query": q, "askedAt": ASKED}, cands, [])
        self.assertEqual([call.args[3] for call in text.call_args_list], [ref, ref])


if __name__ == "__main__":
    unittest.main()
