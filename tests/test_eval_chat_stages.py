"""챗봇 실험 채점·기록 (#187). 네트워크 없음

    python -m unittest tests/test_eval_chat_stages.py
"""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from eval.chat_stages import stage_marks, tools_of
from eval.questions import clarify_pr, score
from src.chatbot import llm


GOLD = {"type": "query", "tools": ["search_people", "evaluate_candidates", "get_career_evidence"],
        "query": {"intent": "employee_search", "filters": {"skillIds": ["S001"], "minCareerYears": 5}, "target": {}, "limit": 20}}


def pred(**f):
    return {"type": "query", "intent": "employee_search", "filters": {"skillIds": ["S001"], "minCareerYears": 5, **f},
            "target": {}, "limit": 20, "resolved": []}


class ChatStagesTest(unittest.TestCase):
    def test_clarify_precision_recall(self):
        tp, asked, should = clarify_pr([("clarify", "clarify"), ("query", "clarify"), ("clarify", "query"), ("query", "query")])
        self.assertEqual((tp, asked, should), (1, 2, 2))

    def test_stage_marks_split_parse_and_link(self):
        ok = pred()
        self.assertEqual(stage_marks(GOLD, ok, score(GOLD, ok)), {"type": True, "parse": True, "link": True})
        wrong_id = pred(skillIds=["S002"])          # 칸 구성·값은 맞고 ID만 틀림 → ID 연결 단계
        self.assertEqual(stage_marks(GOLD, wrong_id, score(GOLD, wrong_id)), {"type": True, "parse": True, "link": False})
        wrong_year = pred(minCareerYears=3)         # ID 아닌 칸 값이 틀림 → 조건 해석 단계
        self.assertEqual(stage_marks(GOLD, wrong_year, score(GOLD, wrong_year))["parse"], False)
        self.assertEqual(stage_marks(GOLD, {"type": "clarify"}, score(GOLD, {"type": "clarify"}))["type"], False)

    def test_tools_follow_branch(self):
        self.assertEqual(tools_of(pred(), "Java 개발자 찾아줘"), GOLD["tools"])
        self.assertEqual(tools_of({**pred(), "intent": "skill_distribution"}, "기술 구성"), ["search_people", "aggregate_capabilities"])
        self.assertEqual(tools_of({"type": "clarify"}, "누구?"), [])

    def test_llm_trace_off_by_default_and_cache_flag(self):
        self.assertTrue(llm.USE_CACHE)
        self.assertIsNone(llm.TRACE.get())
        with tempfile.TemporaryDirectory() as d, patch.object(llm, "CACHE", d), \
                patch.object(llm, "config", return_value=("k", "m", "http://x")):
            import hashlib
            path = os.path.join(d, hashlib.sha256(b"m\ns\nu").hexdigest()[:32] + ".json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"a": 1}, f)
            self.assertEqual(llm.llm_json("s", "u"), {"a": 1})        # 기본: 캐시 그대로, 기록 없음
            trace = []
            token = llm.TRACE.set(trace)
            try:
                llm.llm_json("s", "u")
                self.assertEqual(trace, [{"model": "m", "cached": True, "in": 0, "out": 0, "sec": 0.0}])
                with patch.object(llm, "USE_CACHE", False), patch("urllib.request.urlopen", side_effect=TimeoutError):
                    with self.assertRaises(llm.LLMError):                # 캐시 끔: 캐시가 있어도 새로 부른다
                        llm.llm_json("s", "u", retries=0)
            finally:
                llm.TRACE.reset(token)


if __name__ == "__main__":
    unittest.main()
