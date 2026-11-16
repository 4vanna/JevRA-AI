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
import judge  # noqa: E402

ANSWER = {"answers": {"q0": {"choice": "R01", "probabilities": {"R01": 0.9, "R02": 0.1}, "confidence": 0.9}},
          "usage": {"input_tokens": 100, "output_tokens": 0}}


def ok(body=ANSWER):
    return mock.MagicMock(__enter__=lambda s: io.BytesIO(json.dumps(body).encode()), __exit__=lambda *a: False)


class JudgeClientTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in (mock.patch.object(judge, "CACHE_DIR", tmp.name),
                  mock.patch.object(judge, "api_key", lambda *a: "test-key"),
                  mock.patch("time.sleep")):
            p.start()
            self.addCleanup(p.stop)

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


if __name__ == "__main__":
    unittest.main()
