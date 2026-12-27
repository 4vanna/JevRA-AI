"""#215: 마지막 코드 리뷰 - 실패 처리·결과 오류·표준 갱신 검증·챗봇 예외·성능 (외부 API 없이)."""
import http.client
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src import standards
from src.chatbot import agent, evaluate, query as Q, score
from src.normalize import alias, candidates, judge
from src.preprocess import preprocess
from tests.test_judge_client import ROLE_Q, Base, ok


class JudgeFailureTest(Base):
    def test_connection_drop_is_retried(self):
        with mock.patch("urllib.request.urlopen", side_effect=[http.client.RemoteDisconnected("끊김"),
                                                               http.client.IncompleteRead(b""), ok()]) as urlopen:
            out = judge.call("문맥", ROLE_Q)
        self.assertEqual((out["answers"]["q0"]["choice"], urlopen.call_count), ("R01", 3))

    def test_cache_write_failure_keeps_answer(self):
        with mock.patch("urllib.request.urlopen", return_value=ok()), \
                mock.patch.object(judge, "write_json_files", side_effect=OSError("disk full")), \
                self.assertLogs("jevra.judge", level="WARNING"):
            self.assertEqual(judge.call("문맥", ROLE_Q)["answers"]["q0"]["choice"], "R01")


class AvailabilityTest(unittest.TestCase):
    def test_future_project_blocks_window(self):
        future = [{"start": "2027-01", "end": "2027-06"}]
        self.assertTrue(score.busy_in(future, "2027-02", "2027-02"))           # 시작 전 프로젝트도 그 기간엔 바쁨
        self.assertFalse(score.busy_in(future, "2026-12", "2026-12"))
        self.assertIsNone(score.busy_in([{"start": "2026-01", "end": None}], "2027-02", "2027-02"))   # 종료 미정 = 모름
        self.assertTrue(score.busy_in([{"start": "2026-01", "end": None}, {"start": "2027-01", "end": "2027-03"}],
                                      "2027-02", "2027-02"))                    # 확실히 겹치는 것이 있으면 바쁨

    def test_available_from_skips_back_to_back_projects(self):
        c = lambda ps: score.candidate({"projects": ps}, "2026-12-11")["availableFrom"]
        self.assertEqual(c([{"start": "2026-01", "end": "2026-12"}, {"start": "2027-01", "end": "2027-03"}]), "2027-04")
        self.assertEqual(c([{"start": "2027-01", "end": "2027-06"}]), "2026-12")   # 지금은 비어 있음

    def test_score_uses_overlap(self):
        q = {"filters": {"availability": {"from": "2027-02", "to": "2027-02"}}}
        cands = [score.candidate({"projects": ps}, "2026-12-11") for ps in
                 ([{"start": "2027-01", "end": "2027-06"}], [], [{"start": "2026-01", "end": None}])]
        rows = [{"scores": {}, "detail": {}} for _ in cands]
        evaluate.fill({"key": "c0", "kind": "투입 가능", "field": "availability"}, q, "2026-12-11", [{}] * 3, cands, rows, [])
        self.assertEqual([r["scores"]["c0"] for r in rows], [0.0, 1.0, None])


class PreprocessTest(unittest.TestCase):
    def test_period_compared_at_common_precision(self):
        d = preprocess.preprocess_date
        self.assertEqual(preprocess.check_period(d("2024-03-15"), d("2024-03")), [])
        self.assertEqual(preprocess.check_period(d("2024-05"), d("2024")), [])
        self.assertEqual(preprocess.check_period(d("2024-05"), d("2023-12")), ["시작일이 종료일보다 늦음"])

    def test_years_of_experience_is_not_description(self):
        items = preprocess.preprocess_roles("10년차 PM")
        self.assertEqual([(i.get("role_core"), i.get("is_description")) for i in items], [("PM", False)])
        self.assertTrue(preprocess.preprocess_roles("2018년 SKT 사업 수행")[0]["is_description"])

    def test_activity_without_scope_keeps_period(self):
        a = preprocess.preprocess_activity("F", {"meta": "강의 · 2026-04-10~2026-04-11", "title": "t", "line": 1, "description": []})
        self.assertEqual((a["activity_type"], a["start_date"]["value"], a["end_date"]["value"]), ("강의", "2026-04-10", "2026-04-11"))
        a = preprocess.preprocess_activity("F", {"meta": "사내 · 2026-04-10~2026-04-11", "title": "t", "line": 1, "description": []})
        self.assertEqual((a["scope"], a["activity_type"], a["start_date"]["value"]), ("사내", None, "2026-04-10"))


class RelevanceTest(unittest.TestCase):
    def test_second_stage_unrelated_is_not_related(self):
        self.assertAlmostEqual(Q._relevance(0.6, {"choice": "무관", "probabilities": {"무관": 0.9}}), 0.1)
        self.assertEqual(Q._relevance(0.6, {"choice": "HR_REVIEW:UNDECIDABLE", "probabilities": {}}), 0.0)
        self.assertEqual(Q._relevance(0.6, {"probabilities": {"관련": 0.8}}), 0.8)
        self.assertEqual(Q._relevance(0.6, None), 0.6)                       # 2단계 호출 실패 → 1단계 점수


class StandardTest(unittest.TestCase):
    def test_team_years_validated(self):
        base = {"client": [{"id": "C1", "client": "x"}]}
        with self.assertRaises(standards.StandardsError):
            standards.validate({**base, "team": [{"id": "T1", "team": "a", "from_year": None, "to_year": "2020"}]})
        standards.validate({**base, "team": [{"id": "T1", "team": "a", "from_year": None, "to_year": None}]})

    def test_saved_json_with_control_chars_loads(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "standard.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"client": [{"id": "C1", "client": "가\x85나￾"}]}, f, ensure_ascii=False)
            with mock.patch.object(preprocess, "STANDARD_PATH", path):
                preprocess._standard.cache_clear()
                try:
                    self.assertEqual(preprocess._standard()["client"][0]["name"], "가\x85나￾")
                finally:
                    preprocess._standard.cache_clear()

    def test_ids_found_by_name(self):
        std = {"client": [{"id": "C999", "name": "SK AX"}], "job": [{"id": "J77", "name": "Software Development"}]}
        candidates.own_client.cache_clear()
        self.addCleanup(candidates.own_client.cache_clear)
        with mock.patch.object(candidates, "_standard", return_value=std):
            self.assertEqual(candidates.own_client(), "C999")
        with mock.patch.object(Q, "_standard", return_value=std), mock.patch.object(Q, "generic_ids", return_value=[]):
            self.assertEqual(Q.rule_ids("jobIds", "개발자", "개발자 찾아줘", only=True), ("jobIds", ["J77"]))

    def test_rows_built_once_per_type(self):
        candidates._rows.cache_clear()
        cid = candidates._standard()["role"][0]["id"]
        candidates.record("ROLE", cid)
        candidates.record("ROLE", cid)
        self.assertEqual(candidates._rows.cache_info().misses, 1)


class ChatbotTest(unittest.TestCase):
    def test_resume_with_null_fields_and_unlabeled_option(self):
        req = {"pending": {"resume": {"query": {"intent": "employee_search", "filters": None, "target": None, "resolved": None}},
                           "clarify": "basis"},
               "option": {"field": "skillsetIds", "standardId": "SS01"}}
        q = agent.resume(req)["query"]
        self.assertEqual(q["filters"]["skillsetIds"], ["SS01"])
        self.assertTrue(q["resolved"][-1]["name"])                           # 라벨 없으면 표준 이름

    def test_no_result_message_skips_nameless_conditions(self):
        s = {"problem": None, "route": {}, "repairs": 0, "req": {"question": "x"},
             "query": {"resolved": [{"status": "linked", "field": "skillIds", "text": None, "name": None},
                                    {"status": "linked", "field": "skillIds", "text": "자바", "name": "Java"}]},
             "steps": [{"tool": "search_people"}], "results": [{"status": "ok", "candidates": []}]}
        self.assertIn("조건: Java", agent.answer(s)["response"]["message"])

    def test_ask_back_keeps_comparison_basis(self):
        q = {"intent": "growth_check", "filters": {}, "target": {"employeeName": "V001"}, "comparisonBasis": "skillset"}
        s = {"req": {"pending": None}, "query": q, "problem": {"step": 0},
             "results": [{"ask": {"about": "basis", "question": "?", "options": []}}]}
        self.assertEqual(agent.ask_back(s)["pending"]["comparisonBasis"], "skillset")

    def test_employee_id_hint_only_when_present(self):
        def parse(question, answer):
            req = {"question": question, "askedAt": "2026-12-11", "history": []}
            with mock.patch.object(Q, "llm_json", return_value=answer) as ask:
                return Q.parse(req, Q._base(req)), ask.call_args[0][0]
        out, system = parse("V100 GPU 써본 사람", {"conditions": [{"field": "skillIds", "text": "V100 GPU"}]})
        self.assertIn(Q.EMPLOYEE_HINT, system)
        self.assertEqual([(c["field"], c["text"]) for c in out["conditions"]], [("skillIds", "V100 GPU")])   # 사람으로 바꾸지 않음
        self.assertNotIn(Q.EMPLOYEE_HINT, parse("자바 개발자", {})[1])

    def test_top_is_one_value(self):
        self.assertIs(agent.TOP, score.TOP)


class AliasAppendTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "aliases.jsonl")
        for p in (mock.patch.object(alias, "ALIAS_PATH", self.path),
                  mock.patch.object(alias, "BE_ALIAS_PATH", os.path.join(tmp.name, "be.json")),
                  mock.patch.object(alias, "auto_threshold", return_value=0.5)):
            p.start()
            self.addCleanup(p.stop)
        alias._table.cache_clear()
        self.addCleanup(alias._table.cache_clear)
        self.role = candidates._standard()["role"][0]["id"]

    def mention(self, key):
        return {"type": "ROLE", "key": key, "raw": key, "context": {}, "mention_id": f"F:{key}"}

    def test_model_save_appends_without_rewrite(self):
        Path(self.path).write_text('{"type": "ROLE", "key": "깨진', encoding="utf-8")     # 이전 쓰기가 끊긴 줄
        with mock.patch.object(alias, "write_bytes_files", side_effect=AssertionError("전체 다시 쓰기 금지")):
            self.assertTrue(alias.save(self.mention("하나"), self.role, "jev", 0.9))
            self.assertTrue(alias.save(self.mention("둘"), self.role, "jev", 0.9))
        lines = Path(self.path).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(alias.lookup(self.mention("둘"))["decision"], self.role)      # 캐시 표에 바로 들어감
        alias._table.cache_clear()
        self.assertEqual(alias.lookup(self.mention("하나"))["decision"], self.role)    # 다시 읽어도 (끊긴 줄은 건너뜀)


if __name__ == "__main__":
    unittest.main()
