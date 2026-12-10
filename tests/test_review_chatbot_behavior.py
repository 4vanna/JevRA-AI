"""JEV-274: 코드 리뷰에서 나온 챗봇 동작 문제 (#191). 외부 호출 없음

    python -m unittest tests/test_review_chatbot_behavior.py
"""
import os
from itertools import permutations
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
    """N월은 LLM이 준 역할대로 투입 시점·수행 시기로 적용"""
    def month(self, text, past=False):
        r = Q.resolve_month(text, ASKED, past)
        return r and r["from"]

    def test_resolve_month(self):
        for text, past, expected in (("5월", False, "2027-05"), ("5월", True, "2026-05"), ("12월", True, "2025-12"),
                                     ("작년 3월", False, "2025-03"), ("올해 3월", False, "2026-03"), ("내년 3월", False, "2027-03"),
                                     ("2023년 5월", False, "2023-05"), ("13월", False, None), ("2027년 13월", False, None)):
            with self.subTest(text=text, past=past):
                self.assertEqual(self.month(text, past), expected)

    def parse(self, question, times=None, base=None, **answer):
        with mock.patch.object(Q, "llm_json", return_value={"branch": "QUERY", "intent": "employee_search",
                                                         "conditions": [], "times": times, **answer}) as llm:
            parsed = Q.parse({"question": question, "askedAt": ASKED}, base or {"intent": None, "filters": {}, "target": {}})
        return parsed, llm.call_args.args[0]

    def test_times_are_validated_against_month_expressions(self):
        parsed, _ = self.parse("2023년 5월 경력, 다음 달 투입", [
            {"text": "2023년5월", "role": "period"}, {"text": "다음달", "role": "availability"},
            {"text": "8월", "role": "period"}, None])
        self.assertEqual(parsed["times"], [{"text": "2023년 5월", "role": "period"},
                                          {"text": "다음 달", "role": "availability"}])
        filters = Q.time_filters("2023년 5월 경력, 다음 달 투입", ASKED, parsed["times"])
        self.assertEqual(filters, {"period": {"from": "2023-05", "to": "2023-05"},
                                   "availability": {"from": "2026-12", "to": "2026-12"}})

    def test_missing_or_invalid_role_defaults_to_availability(self):
        for times in (None, {}, [None, {}], [{"text": "5월", "role": "unknown"}],
                      [{"text": "12월", "role": "period"}]):
            with self.subTest(times=times):
                parsed, _ = self.parse("5월에 진행한 Java 프로젝트", times)
                self.assertEqual(parsed["times"], [{"text": "5월", "role": "availability"}])
                self.assertEqual(Q.time_filters("5월", ASKED, parsed["times"]),
                                 {"availability": {"from": "2027-05", "to": "2027-05"}})

    def test_invalid_month_is_removed_from_parsed_times(self):
        parsed, _ = self.parse("13월 Java", [{"text": "13월", "role": "period"}])
        self.assertEqual(parsed["times"], [])
        self.assertEqual(Q.time_filters("13월 Java", ASKED, parsed["times"]), {})

    def test_prompt_additions_are_conditional(self):
        for base, suffix in ((None, ""), ({"intent": "employee_search", "filters": {}, "target": {}}, Q.FOLLOWUP)):
            with self.subTest(base=base):
                _, prompt = self.parse("Java 개발자", base=base)
                self.assertEqual(prompt, Q.PARSE + suffix)
                _, prompt = self.parse("5월 Java 개발자", base=base)
                self.assertEqual(prompt, Q.PARSE + suffix + Q.TIMES)

    def test_project_timing_is_period(self):
        out, _ = respond("2023년 5월에 진행한 프로젝트에서 Java 쓴 사람", resolved=JAVA, times=[{"text": "2023년 5월", "role": "period"}])
        self.assertNotIn("availability", out["filters"])
        self.assertEqual(out["filters"]["period"], {"from": "2023-05", "to": "2023-05"})

    def test_bare_month_for_search_is_latest_past_month(self):
        out, _ = respond("5월에 진행한 프로젝트에서 Java 쓴 사람", resolved=JAVA, times=[{"text": "5월", "role": "period"}])
        self.assertEqual(out["filters"]["period"], {"from": "2026-05", "to": "2026-05"})

    def test_staffing_month_stays_availability(self):
        for intent in ("available_staff", "short_term_support", "employee_search"):
            with self.subTest(intent=intent):
                out, _ = respond("5월에 투입 가능한 Java 개발자", resolved=JAVA, intent=intent, times=[{"text": "5월", "role": "availability"}])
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
                    out, _ = respond(text, resolved=JAVA, intent="available_staff", times=[{"text": "2023년 5월" if "2023" in text else "5월", "role": "period"}], **kwargs)
                    self.assertEqual(out["type"], "query")
                    self.assertEqual(out["filters"]["availability"], base["filters"]["availability"])
                    self.assertEqual(out["filters"]["period"]["from"], "2023-05" if "2023" in text else "2026-05")

    def test_multiple_months_are_classified_separately(self):
        for text in ("2023년 5월에 진행한 프로젝트 하고 다음 달 투입 가능한 Java",
                     "다음 달 투입 가능한 Java 중 2023년 5월에 진행한 프로젝트 경험자"):
            with self.subTest(text=text):
                out, _ = respond(text, resolved=JAVA, intent="available_staff", times=[{"text": "2023년 5월", "role": "period"}, {"text": "다음 달", "role": "availability"}])
                self.assertEqual(out["filters"]["period"], {"from": "2023-05", "to": "2023-05"})
                self.assertEqual(out["filters"]["availability"], {"from": "2026-12", "to": "2026-12"})

    def test_year_modifier_does_not_add_period(self):
        out, _ = respond("올해 12월에 투입 가능한 Java", resolved=JAVA, intent="available_staff")
        self.assertEqual(out["filters"]["availability"]["from"], "2026-12")
        self.assertNotIn("period", out["filters"])

    def test_month_is_classified_before_purpose_choice(self):
        out, _ = respond("5월에 진행한 Java 프로젝트", branch="CLARIFY_PURPOSE", resolved=JAVA, times=[{"text": "5월", "role": "period"}])
        chosen = Q.respond({"pending": out["pending"], "option": {"intent": "employee_search"}})
        self.assertEqual(chosen["filters"]["period"]["from"], "2026-05")
        self.assertNotIn("availability", chosen["filters"])

    def test_named_clarify_target_classifies_month(self):
        out, _ = respond("5월에 진행한 프로젝트의 김민수", branch="CLARIFY_TARGET", name="김민수", times=[{"text": "5월", "role": "period"}])
        self.assertEqual(out["type"], "query")
        self.assertEqual(out["filters"]["period"]["from"], "2026-05")
        self.assertNotIn("availability", out["filters"])

    def test_free_time_is_availability_even_for_employee_search(self):
        out, _ = respond("5월에 시간 되는 Java 개발자", resolved=JAVA, intent="employee_search")
        self.assertEqual(out["filters"]["availability"]["from"], "2027-05")
        self.assertNotIn("period", out["filters"])

    def test_role_applies_regardless_of_wording(self):
        for role, field, month in (("period", "period", "2025-12"), ("availability", "availability", "2026-12")):
            with self.subTest(role=role):
                out, _ = respond("12월 Java 개발자", resolved=JAVA, times=[{"text": "12월", "role": role}])
                self.assertEqual(out["filters"][field]["from"], month)
                self.assertNotIn("availability" if field == "period" else "period", out["filters"])

    def test_separated_year_modifier_applies_to_month(self):
        out, _ = respond("작년에 3월에 끝난 프로젝트에서 Java 쓴 사람", resolved=JAVA,
                         times=[{"text": "작년에 3월", "role": "period"}])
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

    def test_reference_fields_do_not_depend_on_record_order(self):
        links = ({"REF": ["C01"]}, {"REF": ["D01"]})
        cases = [([{"projectId": "REF"}, {"projectId": "REF", "clientIds": [], "domainIds": ["D99"]}],
                  {"clientIds": [], "domainIds": ["D99"]}),
                 ([{"projectId": "REF", "clientIds": ["C99"]}, {"projectId": "REF", "domainIds": []}],
                  {"clientIds": ["C99"], "domainIds": []}),
                 ([{"projectId": "REF"}, {"projectId": "OTHER", "clientIds": ["C99"]}],
                  {"clientIds": ["C01"], "domainIds": ["D01"]}),
                 ([{"projectId": "REF", "clientIds": ["C99"]}, {"projectId": "REF", "clientIds": ["C98"]}],
                  {"clientIds": ["C98", "C99"], "domainIds": ["D01"]})]
        for records, expected in cases:
            for ordered in permutations(records):
                with self.subTest(records=ordered):
                    self.assertEqual(score.project_reference("REF", ordered, links), expected)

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
