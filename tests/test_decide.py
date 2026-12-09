"""판정 후 분기·출력 (네트워크 없이)

    python -m unittest tests/test_decide.py
"""
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "preprocess"))
sys.path.insert(0, os.path.join(ROOT, "src", "normalize"))
import decide  # noqa: E402

M = {"mention_id": "V1:10:client:0", "row_id": "V1:10", "type": "CLIENT", "source_field": "client", "fragment_index": 0, "raw": "SKT"}


def res(decision, conf, by="jev", probs=None, kind="CLIENT"):
    return {"mention_id": M["mention_id"], "type": kind, "decision": decision, "by": by, "confidence": conf,
            "probabilities": probs or {decision: conf}, "reason": "-"}


class DecideTest(unittest.TestCase):
    """실제 config/models.yml 기준값 (jev: auto 0.8, 프로젝트 0.7, review 0.5 / gemini_decision: 미측정)"""
    def setUp(self):
        self.addCleanup(setattr, decide, "RETRY", decide.RETRY)
        decide.RETRY = True                 # 재질의 분기까지 확인 (기본은 끔)

    def test_route(self):
        self.assertEqual(decide.route(res("C02", 1.0, by="rule")), "AUTO")
        self.assertEqual(decide.route(res("C02", 0.85)), "AUTO")
        self.assertEqual(decide.route(res("C02", 0.6)), "RETRY")
        self.assertEqual(decide.route(res("C02", 0.4)), "HR")
        self.assertEqual(decide.route(res("HR_REVIEW:NEW", 0.95)), "HR")
        self.assertEqual(decide.route(res("HR_REVIEW:UNDECIDABLE", 0.0, by="error")), "HR")
        self.assertEqual(decide.route(res("P0001", 0.75, kind="PROJECT")), "AUTO")    # 프로젝트만 기준 0.7
        self.assertEqual(decide.route(res("P0001", 0.65, kind="PROJECT")), "RETRY")
        self.assertEqual(decide.route(res("C02", 0.95, by="gemini_decision")), "RETRY")  # 기준 미측정 모델 → 자동 확정 안 함
        decide.RETRY = False
        self.assertEqual(decide.route(res("C02", 0.95, by="gemini_decision")), "HR")
        self.assertEqual(decide.route(res("C02", 0.75)), "HR")                    # 재질의 끔 → 중간 구간은 HR

    def test_thresholds_from_config(self):
        self.assertEqual(decide.thresholds("PROJECT"), (0.7, 0.5))
        self.assertEqual(decide.thresholds("ROLE"), (0.7, 0.5))
        self.assertEqual(decide.thresholds("CLIENT"), (0.8, 0.5))
        self.assertEqual(decide.thresholds("PROJECT", "gemini_decision"), (None, 0.5))   # review는 기본 모델 값

    def test_output(self):
        o = decide.output(M, res("C02", 0.9), None)
        self.assertEqual((o["status"], o["standard_id"], o["hr_reason"]), ("AUTO", "C02", None))
        self.assertEqual(decide.output(M, res("EXCLUDED", 0.9), None)["status"], "EXCLUDED")
        o = decide.output(M, res("C80", 0.95), None)                     # Jev가 자사를 골라도 제외
        self.assertEqual((o["status"], o["standard_id"], o["model_version"]), ("EXCLUDED", None, "jev-1.13.0"))
        # 재질의로 기준값을 넘으면 자동 반영, 못 넘으면 HR + 1순위 제안
        r = res("C02", 0.6, probs={"C02": 0.6, "C03": 0.3})
        o = decide.output(M, r, {"choice": "C02", "confidence": 0.85})
        self.assertEqual((o["status"], o["by"]), ("AUTO", "jev-retry"))
        o = decide.output(M, r, {"choice": "C02", "confidence": 0.7})
        self.assertEqual((o["status"], o["hr_reason"]), ("HR", "LOW_CONFIDENCE"))
        self.assertEqual([s["standard_id"] for s in o["suggestions"]], ["C02", "C03"])
        # review 미만은 제안 없이, HR 라벨은 사유로
        self.assertEqual(decide.output(M, res("C02", 0.3), None)["suggestions"], [])
        self.assertEqual(decide.output(M, res("HR_REVIEW:NEW", 0.9), None)["hr_reason"], "NEW")


if __name__ == "__main__":
    unittest.main()
