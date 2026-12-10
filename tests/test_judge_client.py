"""Jev 클라이언트: 캐시·대체 모델·실패 처리 (네트워크 없이 urlopen을 바꿔 끼운다)

    python -m unittest tests/test_judge_client.py
"""
import io
import copy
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


ROLE_Q = {"q0": {"type": "choice", "instructions": "역할을 고른다", "criteria": {"R01": "역할", "R02": "다른 역할"}}}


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

    def test_fallback_to_openai_decision(self):
        openai = {"answers": [{"type": "choice", "name": "q0", "choice": "R01", "confidence": 0.9,
                               "probabilities": [{"value": "R01", "probability": 0.9}, {"value": "R02", "probability": 0.1}]}],
                  "usage": {"input_tokens": 70, "output_tokens": 0}}

        def urlopen(req, timeout):
            if "typesafe" in req.full_url:
                raise urllib.error.URLError("down")
            self.sent = req
            return ok(openai)

        with mock.patch("urllib.request.urlopen", side_effect=urlopen):
            resp = judge.call("문맥", ROLE_Q)
        self.assertEqual(resp["model"], "openai_decision")
        self.assertEqual(resp["answers"], ANSWER["answers"])                  # OpenAI 답도 Jev 응답 모양으로
        self.assertEqual(resp["usage"]["input_tokens"], 70)
        self.assertEqual(json.loads(self.sent.data)["input"], "문맥")
        self.assertEqual(self.sent.get_header("Authorization"), "Bearer test-key")

    def test_all_fail_goes_to_hr_review(self):
        m = {"mention_id": "V001:1:role:0", "type": "ROLE", "raw": "테스트 담당", "key": "테스트담당",
             "attrs": {}, "context": {}}
        with mock.patch.object(judge, "resolve", return_value={"decision": None, "candidates": [("R01", 0.5)]}), \
             mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            results, _ = judge.judge_row([m])
        self.assertEqual(results[0]["decision"], "HR_REVIEW:UNDECIDABLE")
        self.assertEqual(results[0]["by"], "error")

    def test_invalid_response_uses_fallback_and_does_not_cache_bad_answer(self):
        openai = {"answers": [{"type": "choice", "name": "q0", "choice": "R01", "confidence": 0.9,
                               "probabilities": [{"value": "R01", "probability": 0.9}, {"value": "R02", "probability": 0.1}]}]}
        with mock.patch("urllib.request.urlopen", side_effect=[ok({"answers": {}}), ok(openai)]) as urlopen:
            out = judge.call("문맥", ROLE_Q, retries=0)
        self.assertEqual((out["model"], urlopen.call_count), ("openai_decision", 2))
        files = [name for name in os.listdir(judge.CACHE_DIR) if name.endswith(".json")]
        self.assertEqual(len(files), 1)
        with open(os.path.join(judge.CACHE_DIR, files[0]), encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["answers"], ANSWER["answers"])

    def test_invalid_response_from_both_models_goes_to_hr(self):
        with mock.patch.object(judge, "resolve", return_value=NO_RULE), \
                mock.patch("urllib.request.urlopen", return_value=ok({"answers": {}})):
            results, _ = judge.judge_row([mention()], use_alias=False)
        self.assertEqual((results[0]["by"], results[0]["decision"]), ("error", "HR_REVIEW:UNDECIDABLE"))
        self.assertEqual(os.listdir(judge.CACHE_DIR), [])

    def test_response_contract_rejects_bad_choice_and_probabilities(self):
        questions = {"q0": {"type": "choice", "criteria": {"R01": "역할", "R02": "다른 역할"}}}
        changes = [{"choice": "R99"}, {"probabilities": {}}, {"probabilities": {"R01": 1, "R99": 0}},
                   {"probabilities": {"R01": -0.1}}, {"probabilities": {"R01": float("nan")}},
                   {"probabilities": {"R01": True}}, {"confidence": 1.1}, {"confidence": None},
                   {"confidence": float("inf")}, {"confidence": 10 ** 400}, {"type": "noul"}]
        for change in changes:
            body = copy.deepcopy(ANSWER)
            body["answers"]["q0"].update(change)
            with self.subTest(change=change), mock.patch("urllib.request.urlopen", return_value=ok(body)), \
                    self.assertRaises(judge.JevError):
                judge._post("jev", {"questions": questions}, 0)

    def test_missing_response_structure_is_rejected(self):
        for body in (None, [], {}, {"answers": []}, {"answers": {"q0": None}}, {**ANSWER, "usage": None}):
            with self.subTest(body=body), mock.patch("urllib.request.urlopen", return_value=ok(body)), \
                    self.assertRaises(judge.JevError):
                judge._post("jev", {"questions": {"q0": {"type": "choice"}}}, 0)

    def test_gemini_decision_usage_with_modality_list_is_normalized(self):
        body = {**ANSWER, "usage": {"total_tokens": 6146, "total_input_tokens": 6146, "total_output_tokens": 0,
                                    "input_tokens_by_modality": [{"modality": "text", "tokens": 6146}]}}
        with mock.patch("urllib.request.urlopen", return_value=ok(body)):
            resp = judge._post("gemini_decision", {"questions": {"q0": {"type": "choice"}}}, 0)
        self.assertEqual(resp["usage"], {"input_tokens": 6146, "output_tokens": 0})

    def test_empty_context_is_filled_only_for_models_that_reject_it(self):
        sent = {}
        def urlopen(req, timeout):
            sent[json.loads(req.data)["model"]] = json.loads(req.data)
            return ok()
        with mock.patch("urllib.request.urlopen", urlopen):
            judge._post("gemini_decision", {"model": "gemini-decision-1", "input": "", "questions": {"q0": {"type": "choice"}}}, 0)
            judge._post("jev", {"model": "jev", "state": "", "questions": {"q0": {"type": "choice"}}}, 0)
        self.assertEqual(sent["gemini-decision-1"]["input"], "(행 문맥 없음)")      # Gemini Decision은 빈 input을 HTTP 400으로 거절
        self.assertEqual(sent["jev"]["state"], "")                                  # Jev 요청은 그대로 (캐시·답 안 바뀜)

    def test_comparison_adapters_return_jev_shape(self):
        questions = {"q0": {"type": "choice", "instructions": "역할을 고른다", "criteria": {"R01": "역할", "R02": "다른 역할",
                                                                         "HR_REVIEW:UNDECIDABLE": "판단 불가"}}}   # 실제 질문처럼 HR 라벨 포함
        chat = lambda choice: {"choices": [{"message": {"content": json.dumps(
            {"answers": {"q0": {"choice": choice, "probabilities": [{"key": "R01", "p": 0.7}, {"key": "R99", "p": 0.3}]}}})}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 7}}
        with mock.patch("urllib.request.urlopen", return_value=ok(chat("R01"))):
            resp = judge._post("gpt", {"questions": questions, "state": "행"}, 0)
        self.assertEqual(resp["answers"]["q0"], {"choice": "R01", "probabilities": {"R01": 0.7}, "confidence": 0.7})
        self.assertEqual(resp["usage"], {"input_tokens": 50, "output_tokens": 7})
        with mock.patch("urllib.request.urlopen", return_value=ok(chat("R99"))):      # 보기 밖 → 확률 높은 보기
            self.assertEqual(judge._post("gpt", {"questions": questions, "state": "행"}, 0)["answers"]["q0"]["choice"], "R01")

        refusal = {"answers": [{"name": "q0", "type": "refusal"}], "usage": {"input_tokens": 40, "output_tokens": 0}}
        with mock.patch("urllib.request.urlopen", return_value=ok(refusal)):        # 거절 → 판단 불가로 HR
            resp = judge._post("openai_decision", {"questions": questions, "input": "행"}, 0)
        self.assertEqual(resp["answers"]["q0"]["choice"], "HR_REVIEW:UNDECIDABLE")
        kind = {"q0": {"type": "choice", "instructions": "기술 종류", "criteria": {"언어": "프로그래밍 언어", "DB": "데이터베이스"}}}
        with mock.patch("urllib.request.urlopen", return_value=ok(refusal)):        # 보기에 HR 라벨이 없는 기술 종류 질문도 거절이면 판단 불가 (요청 전체 실패 아님)
            resp = judge._cached("openai_decision", "행", kind, 0)                  # 실제 경로: 응답 검사가 _post 밖에서 한 번 더
        self.assertEqual(resp["answers"]["q0"]["choice"], "HR_REVIEW:UNDECIDABLE")

    def test_noul_is_validated(self):
        questions = {"n0": {"type": "noul"}}
        for value in (None, True, "0.5", -0.1, 1.1, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(judge.JevError):
                judge._validate_response({"answers": {"n0": {"noul": value}}}, questions)
        for value in (0, 0.5, 1):
            judge._validate_response({"answers": {"n0": {"noul": value}}}, questions)

    def test_corrupt_or_invalid_cached_response_is_refetched(self):
        questions = {"q0": {"type": "choice"}}
        for bad_cache in ('{"answers": {}}', '{"answers":'):
            with mock.patch("urllib.request.urlopen", return_value=ok()) as urlopen:
                judge._cached("jev", "문맥", questions, 0)
                calls_before = urlopen.call_count
                path = next(os.path.join(judge.CACHE_DIR, p) for p in os.listdir(judge.CACHE_DIR) if p.endswith(".json"))
                with open(path, "w", encoding="utf-8") as stream:
                    stream.write(bad_cache)
                out = judge._cached("jev", "문맥", questions, 0)
                self.assertEqual(urlopen.call_count, calls_before + 1)
                self.assertEqual(out["answers"], ANSWER["answers"])
                cached = judge._cached("jev", "문맥", questions, 0)
                self.assertEqual(cached["usage"], {})
                self.assertEqual(urlopen.call_count, calls_before + 1)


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
        """별칭 저장 기준 = 출력의 AUTO 기준 (고객사 0.8, 나머지 0.7, 미측정 모델은 저장 안 함)"""
        p = {"mention_id": "V001:1:project:0", "type": "PROJECT", "raw": "x", "key": "x", "attrs": {}, "context": {}}
        self.assertTrue(alias.save(p, "P0001", "jev", 0.75))
        self.assertFalse(alias.save({**p, "type": "CLIENT"}, "C02", "jev", 0.75))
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


if __name__ == "__main__":
    unittest.main()
