"""Jev 클라이언트: 캐시·대체 모델·실패 처리 (네트워크 없이 urlopen을 바꿔 끼운다)

    python -m unittest tests/test_judge_client.py
"""
import io
import json
import os
import sys
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
