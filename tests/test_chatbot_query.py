"""챗봇 응답 만들기 (LLM·Jev 없이: 둘 다 가짜로 바꿔 끼움)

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

    def test_career(self):
        self.assertEqual([Q._career(q) for q in ("10년 차 이상 개발자", "경력 5년 이상", "2020년 이상", "3년 차")], [10, 5, None, None])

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

    def test_exact_project(self):
        with mock.patch.object(Q, "judge_row", return_value=([], {})) as jr:
            r = Q._judge("끝난 디지털대성 학습 콘텐츠 검색 고도화 기술", [("projectIds", "디지털대성 학습 콘텐츠 검색 고도화")])
        self.assertEqual(r[0]["standardIds"], ["P0970"])               # 이름이 정확히 같은 프로젝트 하나 → 바로 확정
        jr.assert_not_called()
        with mock.patch.object(Q, "judge_row", return_value=([], {})) as jr:
            Q._judge("NEW ITO 사업 1차", [("projectIds", "NEW ITO 사업 1차")])
        jr.assert_called_once()                                        # 정확히 같은 이름이 없으면 판정으로

    def test_no_reuse(self):
        """다른 질문의 Jev 답을 쓰지 않는다 (질문마다 따로, 실행 순서와 무관)"""
        with mock.patch.object(Q, "judge_row", return_value=([], {})) as jr:
            Q._judge("자바 하는 사람", [("skillIds", "자바")])
        self.assertIs(jr.call_args.kwargs["reuse"], False)


class ClientPickTest(unittest.TestCase):
    """확정 못 한 고객사는 챗봇 전용 Jev 질문(고객사·도메인 보기)으로 한 번 더"""
    def link(self, items, answers):
        unresolved = lambda question, its: [{"text": t, "field": f, "standardIds": [], "status": "unresolved", "confidence": 0.6,
                                             "suggestions": [], "hrReason": "LOW_CONFIDENCE"} for f, t in its]
        jev = {"answers": {f"c{i}": {"choice": c, "confidence": p, "probabilities": {}} for i, (c, p) in enumerate(answers)}}
        with mock.patch.object(Q, "_judge", side_effect=unresolved), mock.patch.object(Q, "jev_call", return_value=jev) as call:
            return Q.link("질문", items), call

    def test_client_and_domain(self):
        out, call = self.link([("clientIds", "쇼박"), ("projectIds", "텔레콤 프로젝트")], [("C60", 0.98), ("D01", 0.9)])
        self.assertEqual([(r["field"], r["standardIds"], r["status"]) for r in out],
                         [("clientIds", ["C60"], "linked"), ("domainIds", ["D01"], "linked")])   # '○○ 프로젝트'의 ○○가 업종이면 도메인
        self.assertEqual(out[1]["text"], "텔레콤 프로젝트")                                     # 표기는 질문 그대로
        self.assertIn('"텔레콤"', call.call_args[0][1]["c1"]["instructions"])                   # '프로젝트'는 떼고 묻는다

    def test_low_confidence_and_long_project(self):
        out, call = self.link([("clientIds", "NvrCorp"), ("projectIds", "가나물산 스마트 물류 구축 프로젝트")], [("C09", 0.32)])
        self.assertEqual(out[0]["status"], "unresolved")                                       # 확신 낮으면 그대로
        self.assertEqual(list(call.call_args[0][1]), ["c0"])                                    # 긴 프로젝트 이름은 고객사로 다시 묻지 않음

    def test_role(self):
        unresolved = lambda question, its: [{"text": t, "field": f, "standardIds": [], "status": "unresolved", "confidence": 0.5,
                                             "suggestions": [], "hrReason": "LOW_CONFIDENCE"} for f, t in its]
        jev = {"answers": {"r0": {"choice": "R23", "confidence": 0.95}, "r1": {"choice": "R01", "confidence": 0.4}}}
        with mock.patch.object(Q, "_judge", side_effect=unresolved), mock.patch.object(Q, "jev_call", return_value=jev):
            out = Q.link("질문", [("roleIds", "제안서 작성"), ("roleIds", "팀원")])
        self.assertEqual([(r["standardIds"], r["status"]) for r in out], [(["R23"], "linked"), ([], "unresolved")])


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
        q = run({"intent": "employee_search", "conditions": [{"field": "clientIds", "text": "가나물산"}]},
                "그중에 가나물산 경험 있는 사람만", history)
        self.assertEqual(q["intent"], "available_staff")                  # '그 밖에' 답이면 이전 목적 유지

        pending = {"intent": None, "filters": {"skillIds": ["S001"]}, "target": {}, "clarify": "목적?", "clarifyCount": 1}
        q = run({"intent": "training_targets", "conditions": []}, "교육 대상 찾는 거야", pending=pending)
        self.assertEqual(q["intent"], "training_targets")
        self.assertEqual(q["filters"], {"skillIds": ["S001"], "memberSkillIds": ["MS001"]})


def respond(choice, answer, question, pending=None):
    """Jev 분기 답을 choice로 고정하고 respond 실행. LLM을 불렀는지도 돌려준다."""
    jev = {"answers": {"branch": {"choice": choice, "confidence": 0.9, "probabilities": {choice: 0.95}}}, "model": "jev"}
    with mock.patch.object(Q, "jev_call", return_value=jev), \
            mock.patch.object(Q, "llm_json", return_value=answer) as llm, mock.patch.object(Q, "link", side_effect=fake_link), \
            mock.patch.object(Q, "member_skill_ids", return_value={"S001": ["MS001"]}):
        out = Q.respond({"question": question, "askedAt": ASKED, "history": [], "pending": pending})
    return out, llm.called


class RespondTest(unittest.TestCase):
    SKILL = {"intent": None, "conditions": [{"field": "skillIds", "text": "자바"}]}

    def test_out_of_scope_without_llm(self):
        out, llm = respond("OUT_OF_SCOPE", self.SKILL, "자바 하는 사람 연봉 얼마야?")
        self.assertEqual(out, {"type": "notice", "reason": "OUT_OF_SCOPE"})
        self.assertFalse(llm)                                            # 범위 밖은 LLM을 부르지 않는다

    def test_invalid_input(self):
        self.assertEqual(respond("QUERY", self.SKILL, "   ")[0], {"type": "notice", "reason": "INVALID_INPUT"})
        self.assertEqual(respond("QUERY", self.SKILL, "가" * 501)[0]["reason"], "INVALID_INPUT")
        self.assertEqual(respond("QUERY", self.SKILL, " 가 ")[0]["reason"], "INVALID_INPUT")         # 너무 짧은 입력

    def test_hiring_out_of_scope(self):
        self.assertNotIn("hiring_needs", Q.INTENTS)                                          # 채용은 MVP 범위 밖 → 분기가 OUT_OF_SCOPE
        self.assertIn("채용", Q.BRANCH["OUT_OF_SCOPE"])

    def test_query(self):
        out, llm = respond("QUERY", {**self.SKILL, "intent": "training_targets"}, "자바 교육 필요한 사람")
        self.assertEqual((out["type"], out["intent"], out["filters"]["skillIds"]), ("query", "training_targets", ["S001"]))
        self.assertTrue(llm)

    def test_clarify_keeps_conditions(self):
        out, _ = respond("CLARIFY_PURPOSE", self.SKILL, "자바 하는 사람?")
        self.assertEqual((out["type"], out["about"]), ("clarify", "purpose"))
        self.assertEqual(out["pending"]["filters"], {"skillIds": ["S001"], "memberSkillIds": ["MS001"]})
        self.assertEqual(out["pending"]["clarifyCount"], 1)
        self.assertTrue(out["options"])

    def test_named_target_is_query(self):
        client = {"intent": "project_review", "conditions": [{"field": "clientIds", "text": "가나물산"}]}
        self.assertEqual(respond("CLARIFY_TARGET", client, "가나물산 프로젝트 끝난 거 기술")[0]["type"], "query")
        self.assertEqual(respond("CLARIFY_TARGET", self.SKILL, "그 프로젝트 자바")[0]["type"], "clarify")

    def test_too_many_clarify(self):
        pending = {"intent": None, "filters": {}, "target": {}, "clarify": "purpose", "clarifyCount": 2}
        self.assertEqual(respond("CLARIFY_PURPOSE", self.SKILL, "글쎄", pending)[0], {"type": "notice", "reason": "TOO_MANY_CLARIFY"})

    def test_temporary_error(self):
        with mock.patch.object(Q, "jev_call", side_effect=Q.JevError("down")):
            out = Q.respond({"question": "자바 하는 사람", "askedAt": ASKED})
        self.assertEqual(out, {"type": "notice", "reason": "TEMPORARY_ERROR"})


def linked(status, suggestions=()):
    """표준 항목 연결 결과를 정해 두고 respond (분기 QUERY)"""
    def link(question, items):
        return [{"text": t, "field": f, "standardIds": ["S001"] if status[i] == "linked" else [], "status": status[i],
                 "confidence": 0.6, "suggestions": list(suggestions) if status[i] == "unresolved" else [], "hrReason": None}
                for i, (f, t) in enumerate(items)]
    return link


class LinkBranchTest(unittest.TestCase):
    """흐름도 '표준 항목 연결': 후보 있음 → 선택 되묻기, 연결 항목 없음 → NOT_FOUND, 일부만 못 찾음 → 검색"""
    TWO = {"intent": "available_staff", "conditions": [{"field": "skillIds", "text": "자바"}, {"field": "projectIds", "text": "NEW ITO 사업 1차"}]}
    SUGG = [{"standardId": "P1903", "name": "NEW 2011년 ITO 사업 1차", "probability": 0.45},
            {"standardId": "P1483", "name": "NEW 2016년 ITO 사업 1차", "probability": 0.44}]

    def run_link(self, answer, link, pending=None):
        jev = {"answers": {"branch": {"choice": "QUERY", "confidence": 0.9, "probabilities": {}}}}
        with mock.patch.object(Q, "jev_call", return_value=jev), mock.patch.object(Q, "llm_json", return_value=answer), \
                mock.patch.object(Q, "link", side_effect=link), mock.patch.object(Q, "member_skill_ids", return_value={}):
            return Q.respond({"question": "5월 자바 NEW ITO 사업 1차 해본 사람", "askedAt": ASKED, "history": [], "pending": pending})

    def test_candidate(self):
        out = self.run_link(self.TWO, linked(["linked", "unresolved"], self.SUGG))
        self.assertEqual((out["type"], out["about"]), ("clarify", "candidate"))
        self.assertEqual([o["standardId"] for o in out["options"]], ["P1903", "P1483"])
        self.assertIn('"NEW ITO 사업 1차"', out["question"])
        self.assertEqual(out["pending"]["intent"], "available_staff")                     # 목적은 이미 앎
        self.assertEqual(out["pending"]["filters"], {"skillIds": ["S001"]})
        out = self.run_link(self.TWO, linked(["linked", "unresolved"], [{"standardId": "S001", "name": "Java", "probability": 0.5}]))
        self.assertEqual(out["type"], "query")                                             # 이미 조건에 있는 후보는 묻지 않음

    def test_not_found_and_partial(self):
        out = self.run_link(self.TWO, linked(["unresolved", "unresolved"]))
        self.assertEqual(out, {"type": "notice", "reason": "NOT_FOUND"})
        out = self.run_link(self.TWO, linked(["linked", "unresolved"]))
        self.assertEqual((out["type"], out["filters"]), ("query", {"skillIds": ["S001"]}))   # 못 찾은 건 resolved에만

    def test_llm_question(self):
        jev = {"answers": {"branch": {"choice": "CLARIFY_PURPOSE", "confidence": 0.9, "probabilities": {}}}}
        answers = [{"intent": None, "conditions": []}, {"question": "어떤 일로 찾으시나요?"}]
        with mock.patch.object(Q, "jev_call", return_value=jev), mock.patch.object(Q, "llm_json", side_effect=answers):
            out = Q.respond({"question": "자바 하는 사람", "askedAt": ASKED})
        self.assertEqual(out["question"], "어떤 일로 찾으시나요?")
        self.assertTrue(out["options"])                                                    # 보기는 정해 둔 목적 4개


if __name__ == "__main__":
    unittest.main()
