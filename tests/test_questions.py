"""질문 평가셋 생성기 (LLM 없이)

    python -m unittest tests/test_questions.py
"""
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "generator"))
import questions as Q  # noqa: E402


class QuestionSetTest(unittest.TestCase):
    def test_josa(self):
        self.assertEqual(Q.josa("박종윤", "은"), "은")
        self.assertEqual(Q.josa("김서아", "은"), "는")
        self.assertEqual(Q.josa("Java", "랑"), "랑")
        self.assertEqual(Q.josa("PM", "로"), "로")
        self.assertEqual(Q.josa("기술지원 엔지니어", "로"), "로")       # 받침 없음
        self.assertEqual(Q.josa("BA담당", "로"), "으로")

    def test_to_query(self):
        """생성기 조건 → 수정안 v2 query 칸"""
        q = Q.to_query("PM_A_AVAILABLE", {"skill": ["S070"], "role": ["R01"], "period": {"from": "2027-05", "to": "2027-05"},
                                          "available": True, "member_name": ["박종윤"], "top_n": 10})
        self.assertEqual(q["intent"], "available_staff")
        self.assertEqual(q["filters"]["memberSkillIds"], ["MS127"])          # Spring Framework ↔ Spring
        self.assertIn("availability", q["filters"])                          # 투입 가능 기간 (프로젝트 기간 아님)
        self.assertEqual((q["target"]["employeeName"], q["limit"]), ("박종윤", 10))
        sim = Q.to_query("PM_B_SIMILAR", {"project": ["P0021"], "similar": True})
        self.assertEqual((sim["target"], sim["filters"]), ({"similarToProjectId": "P0021"}, {}))

    def test_build_dev(self):
        qs, names = Q.build("dev")
        Q.paraphrase(qs, use_llm=False)
        self.assertEqual(len(qs), 150)
        self.assertEqual(Q.check(qs, Q._standard()), [])          # 분기↔type, 표기가 질문에 있음, ID가 standard에 있음
        follow = [q for q in qs if "follow" in q["tags"]]
        self.assertTrue(follow and all(q["history"][-1].get("query") for q in follow))     # 앞 턴 query가 실려 옴
        for q in follow:                                           # 정답 = 앞 조건 + 새 조건
            prev = q["history"][-1]["query"]["filters"]
            for k, v in prev.items():
                if isinstance(v, list):
                    self.assertTrue(set(v) <= set(q["gold"]["query"]["filters"][k]))
        pending = [q for q in qs if "pending" in q["tags"]]
        self.assertTrue(pending and all(q["pending"]["clarify"] and q["gold"]["type"] == "query" for q in pending))
        generic = [q for q in qs if "generic" in q["tags"]]
        self.assertTrue(any(len(x["standardIds"]) > 1 for q in generic for x in q["gold"]["resolved"]))   # 금융 → D07, D08
        self.assertTrue(any("borderline" in q["tags"] for q in qs))
        main = [q for q in qs if q["scenario"] in Q.INTENTS and set(q["tags"]) <= {"multi"}]
        self.assertEqual(len({sum(q["scenario"] == i for q in main) for i in Q.INTENTS}), 1)   # 시나리오마다 같은 개수
        again, _ = Q.build("dev")                                  # 같은 seed → 같은 평가셋
        self.assertEqual([q["template"] for q in qs], [q["template"] for q in again])


if __name__ == "__main__":
    unittest.main()
