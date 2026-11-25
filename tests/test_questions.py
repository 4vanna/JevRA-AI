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
        follow = [q for q in qs if q["history"]]
        self.assertTrue(follow and all(q["gold"]["branch"] == "CLEAR" for q in follow))
        again, _ = Q.build("dev")                                  # 같은 seed → 같은 평가셋
        self.assertEqual([q["template"] for q in qs], [q["template"] for q in again])


if __name__ == "__main__":
    unittest.main()
