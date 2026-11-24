"""파이프라인 흐름 (네트워크 없이 Jev 호출을 가짜 답으로 바꿔 끝까지 돌린다)

    python -m unittest tests/test_pipeline.py
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))
import pipeline  # noqa: E402
import decide  # noqa: E402
import judge  # noqa: E402

PROFILE = os.path.join(ROOT, "data", "generated", "V072.md")


def fake_call(conf):
    """보기 중 첫 번째를 conf 확신도로 고르는 가짜 Jev"""
    def call(state, questions, **_):
        return {"model": "jev", "usage": {}, "answers": {
            q: {"choice": next(iter(x["criteria"])), "confidence": conf,
                "probabilities": {next(iter(x["criteria"])): conf}} for q, x in questions.items()}}
    return call


class PipelineTest(unittest.TestCase):
    def setUp(self):
        judge._reused.clear()          # 테스트끼리 가짜 답이 재사용되지 않게

    def run_with(self, conf):
        with mock.patch.object(judge, "call", fake_call(conf)), mock.patch.object(decide, "call", fake_call(conf)):
            return pipeline.run(PROFILE, use_alias=False)

    def test_all_mentions_have_output(self):
        s = self.run_with(0.95)
        ids = {m["mention_id"] for m in s["pre"]["mentions"]}
        self.assertEqual({o["mention_id"] for o in s["output"]["mentions"]}, ids)
        self.assertEqual(sum(s["output"]["summary"].values()), len(ids))
        self.assertFalse(s.get("again"))                    # 확신도 높음 → 재질의 없이 출력

    def test_mid_confidence_goes_to_hr(self):
        s = self.run_with(0.6)                               # 재질의 끔(기본) → 중간 구간은 바로 HR + 제안
        self.assertFalse(s.get("again"))
        hr = [o for o in s["output"]["mentions"] if o["status"] == "HR"]
        self.assertTrue(any(o["hr_reason"] == "LOW_CONFIDENCE" and o["suggestions"] for o in hr))

    def test_retry_path(self):
        with mock.patch.object(decide, "RETRY", True), mock.patch.object(judge, "REUSE", False):
            s = self.run_with(0.6)                           # 중간 구간 → 재질의 노드를 거친다
        self.assertTrue(s["again"])
        statuses = {o["status"] for o in s["output"]["mentions"]}
        self.assertTrue(statuses <= {"AUTO", "EXCLUDED", "HR"})


if __name__ == "__main__":
    unittest.main()
