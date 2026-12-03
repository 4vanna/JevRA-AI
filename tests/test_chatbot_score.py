"""조건별 Jev 적합도 순위 (src/chatbot/score.py). Jev 호출은 막고 정해 둔 확률로"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "src", d) for d in ("chatbot", "normalize", "preprocess")]
import score as S  # noqa: E402

P = {"A": {"c0": .9, "c1": .9}, "B": {"c0": .9, "c1": .1}, "C": {"c0": .9, "c1": .5}}   # c0 은 모두 같음 → 축 아님


def fake_judge(c, req, cands, calls):
    return {x["employeeId"]: {"value": P[x["employeeId"]][c["key"]]} for x in cands}


class ScoreTest(unittest.TestCase):
    def req(self, intent="employee_search"):
        q = {"intent": intent, "filters": {"skillIds": ["S001"]}, "target": {},
             "resolved": [{"text": "Java", "field": "skillIds", "standardIds": ["S001"], "status": "linked"},
                          {"text": "결제 시스템 설계", "field": "projectIds", "standardIds": ["P1", "P2"], "status": "linked", "vague": True}]}
        return {"question": "Java로 결제 시스템 설계", "askedAt": "2026-12-04", "query": q,
                "details": [{"employeeId": e, "projects": [], "skills": []} for e in "BAC"]}

    def test_axes_and_order(self):
        with mock.patch.object(S, "judge_condition", side_effect=fake_judge):
            out = S.score(self.req())
        self.assertEqual([(c["kind"], c["label"]) for c in out["conditions"]], [("기술", "Java"), ("요구", "결제 시스템 설계")])   # 모호한 조건 = 요구 하나
        self.assertEqual([a["key"] for a in out["axes"]], ["c1"])                 # 차이 없는 조건은 축이 아님
        self.assertEqual([r["employeeId"] for r in out["ranked"]], ["A", "C", "B"])   # 축 값(P(적합)) 높은 순
        self.assertEqual(out["ranked"][0]["axisRaw"], {"c1": .9})

    def test_no_rank_intents(self):
        self.assertEqual(S.score(self.req("project_review"))["ranked"], [])     # 집계 목적은 Jev 안 부름


if __name__ == "__main__":
    unittest.main()
