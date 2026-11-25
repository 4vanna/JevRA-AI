"""챗봇 질의 만들기 (LLM·Jev 없이: 둘 다 가짜로 바꿔 끼움)

    python -m unittest tests/test_chatbot_query.py
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "chatbot"))
import query as Q  # noqa: E402

ASKED = "2026-11-25"


def fake_link(question, items):
    """표준 연결 대신: 표기 → 정해 둔 ID (없으면 unresolved)"""
    table = {"자바": "S001", "PM": "R01", "가나물산": "C01", "물류 구축": "P0001"}
    return [{"text": t, "field": f, "standardIds": [table[t]] if t in table else [],
             "status": "linked" if t in table else "unresolved", "confidence": 1.0 if t in table else 0.4,
             "suggestions": [], "hrReason": None if t in table else "LOW_CONFIDENCE"} for f, t in items]


def run(answer, question, history=None, pending=None, link=fake_link):
    with mock.patch.object(Q, "llm_json", return_value=answer), mock.patch.object(Q, "link", side_effect=link), \
            mock.patch.object(Q, "member_skill_ids", return_value={"S001": ["MS001"]}):
        return Q.build_query({"question": question, "askedAt": ASKED, "history": history or [], "pending": pending})


class PeriodTest(unittest.TestCase):
    def test_month(self):
        self.assertEqual(Q.resolve_month("다음 달", ASKED), {"from": "2026-12", "to": "2026-12"})
        self.assertEqual(Q.resolve_month("이번 달", ASKED), {"from": "2026-11", "to": "2026-11"})
        self.assertEqual(Q.resolve_month("5월", ASKED), {"from": "2027-05", "to": "2027-05"})       # 지난 달 → 내년
        self.assertEqual(Q.resolve_month("12월", ASKED), {"from": "2026-12", "to": "2026-12"})
        self.assertEqual(Q.resolve_month("다음 달", "2026-12-03"), {"from": "2027-01", "to": "2027-01"})
        self.assertEqual(Q.resolve_month("2028년 3월", ASKED), {"from": "2028-03", "to": "2028-03"})
        self.assertIsNone(Q.resolve_month("곧", ASKED))

    def test_period(self):
        self.assertEqual(Q.resolve_period("작년", ASKED), {"from": "2025-01", "to": "2025-12"})
        self.assertEqual(Q.resolve_period("2022년", ASKED), {"from": "2022-01", "to": "2022-12"})
        self.assertEqual(Q.resolve_period("최근 3년", ASKED), {"from": "2023-11", "to": "2026-11"})


class LinkRuleTest(unittest.TestCase):
    def test_generic(self):
        self.assertEqual(Q.generic_ids("DOMAIN", "금융", "금융 쪽 사람"), ["D07", "D08"])
        self.assertEqual(Q.generic_ids("DOMAIN", "금융", "1금융권 쪽 사람"), ["D07"])          # 앞뒤 글자로 좁힘
        self.assertEqual(Q.generic_ids("DOMAIN", "제조", "제조 대외 쪽"), ["D05"])
        self.assertEqual(Q.generic_ids("DOMAIN", "제조", "제조 프로젝트"), ["D02", "D04", "D05"])
        self.assertEqual(Q.generic_ids("DOMAIN", "통신", "통신 쪽"), [])                          # 표준 이름 그대로
        self.assertEqual(Q.generic_ids("SKILL", "금융", "금융"), [])                              # 도메인만

    def test_member_skill(self):
        self.assertEqual(Q.member_skill_ids().get("S070"), ["MS127"])      # Spring Framework ↔ Spring

    def test_in_project(self):
        q = "[가나물산] 물류 구축 끝나고 팀원들 기술"
        self.assertTrue(Q._in_project(q, "가나물산", "물류 구축"))
        self.assertTrue(Q._in_project("물류 구축(가나물산) 끝나고", "가나물산", "물류 구축"))
        self.assertFalse(Q._in_project("가나물산에서 PM 해본 물류 구축", "가나물산", "PM"))


class BuildQueryTest(unittest.TestCase):
    def test_conditions(self):
        q = run({"intent": "available_staff", "conditions": [{"field": "skillIds", "text": "자바"},
                                                             {"field": "roleIds", "text": "PM"},
                                                             {"field": "clientIds", "text": "없는회사"},
                                                             {"field": "skillIds", "text": "파이썬"}],   # 질문에 없음 → 버림
                 "availability": "5월", "limit": 10},
                "5월에 투입 가능한 자바 되는 PM 중 없는회사 경험자 10명")
        self.assertEqual(q["type"], "query")
        self.assertEqual(q["intent"], "available_staff")
        self.assertEqual(q["filters"], {"skillIds": ["S001"], "memberSkillIds": ["MS001"], "roleIds": ["R01"],
                                        "availability": {"from": "2027-05", "to": "2027-05"}})
        self.assertEqual(q["limit"], 10)
        self.assertEqual([r["text"] for r in q["resolved"]], ["자바", "PM", "없는회사"])
        self.assertEqual(q["resolved"][2]["status"], "unresolved")       # 확신 낮은 연결은 조건 대신 resolved에만

    def test_defaults_and_people(self):
        q = run({"intent": None, "conditions": [{"field": "employeeName", "text": "홍길동"}], "minCareerYears": 5},
                "홍길동 5년 차 이상이야?")
        self.assertEqual(q["intent"], "employee_search")
        self.assertEqual(q["target"], {"employeeName": "홍길동"})
        self.assertEqual(q["filters"], {"minCareerYears": 5, "careerScope": "total"})
        self.assertEqual(q["limit"], 20)

    def test_field_by_word(self):
        q = run({"intent": "training_targets", "conditions": [{"field": "domainIds", "text": "금융"}]},
                "금융 스킬셋 중 교육 급한 사람", link=lambda question, items: [
                    {"text": t, "field": f, "standardIds": ["SS20"], "status": "linked", "confidence": 1.0,
                     "suggestions": [], "hrReason": None} for f, t in items])
        self.assertEqual(q["filters"], {"skillsetIds": ["SS20"]})

    def test_similar_and_client_in_project(self):
        q = run({"intent": "similar_experience", "conditions": [{"field": "projectIds", "text": "물류 구축"},
                                                                {"field": "clientIds", "text": "가나물산"}]},
                "[가나물산] 물류 구축이랑 비슷한 거 해본 사람")
        self.assertEqual(q["target"], {"similarToProjectId": "P0001"})
        self.assertEqual(q["filters"], {})                                 # 프로젝트 이름 속 고객사는 조건 아님

    def test_client_means_similar(self):
        q = run({"intent": "employee_search", "conditions": [{"field": "clientIds", "text": "가나물산"}]},
                "가나물산에서 일해본 사람")
        self.assertEqual(q["intent"], "similar_experience")

    def test_follow_and_pending(self):
        history = [{"role": "user", "text": "5월에 투입 가능한 PM"},
                   {"role": "assistant", "text": "찾았어요",
                    "query": {"intent": "available_staff", "filters": {"roleIds": ["R01"]}, "target": {}}}]
        q = run({"intent": None, "conditions": [{"field": "skillIds", "text": "자바"}]}, "그중에 자바 되는 사람만", history)
        self.assertEqual(q["intent"], "available_staff")
        self.assertEqual(q["filters"], {"roleIds": ["R01"], "skillIds": ["S001"], "memberSkillIds": ["MS001"]})
        self.assertEqual(history[1]["query"]["filters"], {"roleIds": ["R01"]})   # 이전 query는 그대로

        pending = {"intent": None, "filters": {"skillIds": ["S001"]}, "target": {}, "clarify": "목적?", "clarifyCount": 1}
        q = run({"intent": "training_targets", "conditions": []}, "교육 대상 찾는 거야", pending=pending)
        self.assertEqual(q["intent"], "training_targets")
        self.assertEqual(q["filters"], {"skillIds": ["S001"], "memberSkillIds": ["MS001"]})


if __name__ == "__main__":
    unittest.main()
