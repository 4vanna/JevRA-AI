"""Jev 클라이언트: 캐시·대체 모델·실패 처리 (네트워크 없이 urlopen을 바꿔 끼운다)

    python -m unittest tests/test_judge_client.py
"""
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "preprocess"))
sys.path.insert(0, os.path.join(ROOT, "src", "normalize"))
import alias  # noqa: E402
import judge  # noqa: E402

ANSWER = {"answers": {"q0": {"choice": "R01", "probabilities": {"R01": 0.9, "R02": 0.1}, "confidence": 0.9}},
          "usage": {"input_tokens": 100, "output_tokens": 0}}


def ok(body=ANSWER):
    return mock.MagicMock(__enter__=lambda s: io.BytesIO(json.dumps(body).encode()), __exit__=lambda *a: False)


class Base(unittest.TestCase):
    """임시 캐시·별칭 파일, 가짜 키, sleep 없음"""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        alias._table.cache_clear()
        self.addCleanup(alias._table.cache_clear)
        for p in (mock.patch.object(judge, "CACHE_DIR", tmp.name),
                  mock.patch.object(alias, "ALIAS_PATH", os.path.join(tmp.name, "aliases.jsonl")),
                  mock.patch.object(judge, "api_key", lambda *a: "test-key"),
                  mock.patch.object(judge, "REUSE", False),          # 호출·별칭 동작만 본다
                  mock.patch("time.sleep")):
            p.start()
            self.addCleanup(p.stop)



class JudgeClientTest(Base):
    def test_cache_hit_skips_api(self):
        with mock.patch("urllib.request.urlopen", return_value=ok()) as urlopen:
            first = judge.call("문맥", {"q0": {"type": "choice"}})
            second = judge.call("문맥", {"q0": {"type": "choice"}})
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(first["usage"]["input_tokens"], 100)
        self.assertEqual(second["usage"], {})
        self.assertEqual(second["answers"], first["answers"])

    def test_fallback_to_gemini(self):
        gemini = {**ANSWER, "usage": {"total_input_tokens": 70, "total_output_tokens": 0}}

        def urlopen(req, timeout):
            if "typesafe" in req.full_url:
                raise urllib.error.URLError("down")
            self.sent = req
            return ok(gemini)

        with mock.patch("urllib.request.urlopen", side_effect=urlopen):
            resp = judge.call("문맥", {"q0": {"type": "choice"}})
        self.assertEqual(resp["model"], "gemini_decision")
        self.assertEqual(resp["usage"]["input_tokens"], 70)
        self.assertEqual(json.loads(self.sent.data)["input"], "문맥")
        self.assertEqual(self.sent.get_header("X-goog-api-key"), "test-key")

    def test_all_fail_goes_to_hr_review(self):
        m = {"mention_id": "V001:1:role:0", "type": "ROLE", "raw": "테스트 담당", "key": "테스트담당",
             "attrs": {}, "context": {}}
        with mock.patch.object(judge, "resolve", return_value={"decision": None, "candidates": [("R01", 0.5)]}), \
             mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            results, _ = judge.judge_row([m])
        self.assertEqual(results[0]["decision"], "HR_REVIEW:UNDECIDABLE")
        self.assertEqual(results[0]["by"], "error")


class T1SecondOpinionTest(Base):
    """T1이 기술 아님이어도 2차가 특정 기술을 고르면 EXCLUDED 대신 HR (NugGet), 2차도 못 고르면 EXCLUDED"""
    SKILL = {"mention_id": "V001:1:skills:0", "type": "SKILL", "raw": "NugGet", "key": "nugget",
             "attrs": {}, "context": {}}

    def run_with(self, second_choice):
        def fake(state, questions, **_):
            if "q0_t1" in questions:              # 1차: 종류 + T1
                return {"model": "jev", "usage": {}, "answers": {
                    "q0": {"choice": "DevOps·빌드·배포", "probabilities": {"DevOps·빌드·배포": 0.7}, "confidence": 0.7},
                    "q0_t1": {"choice": "NOT_SKILL", "probabilities": {"NOT_SKILL": 0.9}, "confidence": 0.9}}}
            return {"model": "jev", "usage": {}, "answers": {
                "q0": {"choice": second_choice, "probabilities": {second_choice: 0.8}, "confidence": 0.8}}}
        with mock.patch.object(judge, "resolve", return_value={"decision": None, "candidates": [("S327", 0.5)]}), \
             mock.patch.object(judge, "call", fake):
            return judge.judge_row([self.SKILL], use_alias=False)[0][0]

    def test_conflict_goes_to_hr(self):
        self.assertEqual(self.run_with("S327")["decision"], "HR_REVIEW:UNDECIDABLE")

    def test_both_not_skill_excluded(self):
        self.assertEqual(self.run_with("EXCLUDED")["decision"], "EXCLUDED")
        self.assertEqual(self.run_with("HR_REVIEW:NEW")["decision"], "EXCLUDED")


def mention(kind="ROLE", key="테스트담당", start="2024-01", clients=(), mid="V001:1:x:0"):
    return {"mention_id": mid, "type": kind, "raw": key, "key": key, "attrs": {},
            "context": {"start": start, "clients": list(clients)}}


def answer(choice, confidence):
    return {"answers": {"q0": {"choice": choice, "probabilities": {choice: confidence}, "confidence": confidence}},
            "usage": {"input_tokens": 100, "output_tokens": 0}}


NO_RULE = {"decision": None, "candidates": [("R01", 0.5)]}


class AliasTest(Base):

    def test_save_uses_type_threshold(self):
        """별칭 저장 기준 = 출력의 AUTO 기준 (프로젝트 0.7, 나머지 0.8, 미측정 모델은 저장 안 함)"""
        p = {"mention_id": "V001:1:project:0", "type": "PROJECT", "raw": "x", "key": "x", "attrs": {}, "context": {}}
        self.assertTrue(alias.save(p, "P0001", "jev", 0.75))
        self.assertFalse(alias.save({**p, "type": "ROLE"}, "R01", "jev", 0.75))
        self.assertFalse(alias.save(p, "P0001", "gemini_decision", 0.99))
    def test_reuse_without_api(self):
        with mock.patch.object(judge, "resolve", return_value=NO_RULE), \
             mock.patch("urllib.request.urlopen", return_value=ok(answer("R01", 0.95))) as urlopen:
            judge.judge_row([mention(start="2024-01")])
            # 다른 행(문맥 state가 달라 캐시 미적중)이어도 같은 표기면 별칭으로 끝난다
            results, _ = judge.judge_row([mention(start="2025-06", mid="V002:9:x:0")])
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual((results[0]["decision"], results[0]["by"]), ("R01", "alias"))

    def test_low_confidence_not_saved(self):
        with mock.patch.object(judge, "resolve", return_value=NO_RULE), \
             mock.patch("urllib.request.urlopen", return_value=ok(answer("R01", 0.5))) as urlopen:
            judge.judge_row([mention(start="2024-01")])
            judge.judge_row([mention(start="2025-06")])
        self.assertEqual(urlopen.call_count, 2)

    def test_project_client_change_rejudges(self):
        nr = {"decision": None, "candidates": [("P0001", 0.5)]}
        with mock.patch.object(judge, "resolve", return_value=nr), \
             mock.patch("urllib.request.urlopen", return_value=ok(answer("P0001", 0.95))) as urlopen:
            judge.judge_row([mention("PROJECT", "차세대", clients=["SK"])])
            results, _ = judge.judge_row([mention("PROJECT", "차세대", clients=["SK텔레콤"])])
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(results[0]["by"], "jev")

    def test_hr_beats_rule(self):
        m = mention()
        alias.save_hr(m, "R02")
        with mock.patch.object(judge, "resolve", return_value={"decision": "R01", "rule": "키 일치", "candidates": []}):
            results, _ = judge.judge_row([m])
        self.assertEqual((results[0]["decision"], results[0]["by"]), ("R02", "alias"))

    def test_off_for_eval(self):
        alias.save_hr(mention(), "R02")
        with mock.patch.object(judge, "resolve", return_value={"decision": "R01", "rule": "키 일치", "candidates": []}):
            results, _ = judge.judge_row([mention()], use_alias=False)
        self.assertEqual(results[0]["by"], "rule")


class OpenAIDecisionTest(Base):
    """format: openai — 요청·응답을 Jev 형식으로 바꾸고, 거절(refusal)은 그 질문만 HR 검토 (#107)"""
    def setUp(self):
        super().setUp()
        for p in (mock.patch.dict(judge.models(), {"default": "openai_decision", "fallback": None}),
                  mock.patch.object(judge, "LATENCY", judge.collections.defaultdict(list)),
                  mock.patch.object(judge, "REFUSALS", judge.collections.Counter())):
            p.start()
            self.addCleanup(p.stop)

    def post(self, body):
        def urlopen(req, timeout):
            self.sent = json.loads(req.data)
            return ok(body)
        return mock.patch("urllib.request.urlopen", side_effect=urlopen)

    def test_request_and_response_converted(self):
        body = {"model": "gpt-6-luna", "answers": [
            {"type": "choice", "name": "q0", "choice": "R01", "confidence": 0.9,
             "probabilities": [{"value": "R01", "probability": 0.9}, {"value": "R02", "probability": 0.1}]}],
            "usage": {"input_tokens": 80, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 0}}
        with self.post(body):
            resp = judge.call("문맥", {"q0": {"type": "choice", "instructions": "고른다",
                                             "criteria": {"R01": "역할 1", "R02": ""}}})
        self.assertEqual(self.sent["input"], "문맥")
        self.assertEqual(self.sent["questions"], [{"type": "choice", "name": "q0", "instructions": "고른다",
                                                   "choices": [{"value": "R01", "description": "역할 1"},
                                                               {"value": "R02"}]}])
        self.assertEqual(resp["answers"]["q0"]["probabilities"], {"R01": 0.9, "R02": 0.1})
        self.assertEqual(resp["usage"], {"input_tokens": 80, "output_tokens": 0})
        self.assertEqual(len(judge.LATENCY["openai_decision"]), 1)

    def test_refusal_only_that_question_to_hr(self):
        body = {"answers": [{"type": "refusal", "name": "q0"},
                            {"type": "choice", "name": "q1", "choice": "R01", "confidence": 0.95,
                             "probabilities": [{"value": "R01", "probability": 0.95}]}],
                "usage": {"input_tokens": 50, "output_tokens": 0}}
        with mock.patch.object(judge, "resolve", return_value=NO_RULE), self.post(body):
            results, _ = judge.judge_row([mention(mid="V001:1:x:0"), mention(key="다른담당", mid="V001:1:x:1")],
                                         use_alias=False)
        by_id = {r["mention_id"]: r for r in results}
        self.assertEqual(by_id["V001:1:x:0"]["decision"], "HR_REVIEW:UNDECIDABLE")
        self.assertEqual(by_id["V001:1:x:0"]["confidence"], 0.0)
        self.assertEqual(by_id["V001:1:x:0"]["reason"], "모델 거절 → HR 검토")
        self.assertEqual(by_id["V001:1:x:1"]["decision"], "R01")
        self.assertEqual(judge.REFUSALS["openai_decision"], 1)


if __name__ == "__main__":
    unittest.main()
