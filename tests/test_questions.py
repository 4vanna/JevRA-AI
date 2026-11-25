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

    def test_build_dev(self):
        qs, names = Q.build("dev")
        Q.paraphrase(qs, use_llm=False)
        self.assertEqual(len(qs), 150)
        self.assertEqual(Q.check(qs, Q._standard()), [])          # 연결 표기가 질문에 있고, ID가 standard에 있음
        self.assertTrue(all(q["gold"]["branch"] in Q.BRANCHES for q in qs))
        follow = [q for q in qs if "follow" in q["tags"]]
        self.assertTrue(follow and all(q["gold"]["branch"] == "CLEAR" for q in follow))
        pending = [q for q in qs if "pending" in q["tags"]]
        self.assertTrue(pending and all(q["pending"] and q["gold"]["intent"] for q in pending))
        for q in pending:                                          # 정답 조건 = 되물은 질문 조건 + 답 조건
            for k, v in q["pending"]["conditions"].items():
                self.assertTrue(set(v) <= set(q["gold"]["conditions"][k]))
        self.assertTrue(any("borderline" in q["tags"] for q in qs))
        self.assertTrue(any("multi" in q["tags"] for q in qs))
        main = [q for q in qs if not q["tags"] or q["tags"] == ["multi"]]      # 시나리오 기본 질문은 시나리오마다 같은 개수
        self.assertEqual(len({sum(q["scenario"] == i for q in main) for i in Q.INTENTS}), 1)
        again, _ = Q.build("dev")                                  # 같은 seed → 같은 평가셋
        self.assertEqual([q["template"] for q in qs], [q["template"] for q in again])


if __name__ == "__main__":
    unittest.main()
