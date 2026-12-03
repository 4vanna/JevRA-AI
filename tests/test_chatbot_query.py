"""챗봇 응답 만들기 (LLM 없이: 질문 해석·ID 고르기·되묻는 문장을 가짜로 바꿔 끼움)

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


def R(text, field, ids=(), status=None, suggestions=()):
    """resolved 한 건. ids가 있으면 linked"""
    return {"text": text, "field": field, "standardIds": list(ids), "status": status or ("linked" if ids else "unresolved"),
            "confidence": 1.0 if ids else 0.6, "suggestions": list(suggestions), "hrReason": None if ids else "LOW_CONFIDENCE"}


def respond(question, branch="QUERY", resolved=(), intent="employee_search", name=None, history=None, pending=None, llm=None, **parsed_extra):
    """질문 해석(분기·intent)과 조건 연결 결과를 정해 두고 respond. llm: 되묻는 문장 LLM 답 (None이면 호출 실패)
    parsed_extra: 질문 해석이 함께 뽑는 칸 (career·projectStatus·scope·expand)"""
    parsed = {"branch": branch, "intent": intent, "conditions": [], **parsed_extra}
    with mock.patch.object(Q, "parse", return_value=parsed) as ask, \
            mock.patch.object(Q, "link_conditions", return_value=([dict(r) for r in resolved], name)), \
            mock.patch.object(Q, "member_skill_ids", return_value={"S001": ["MS001"]}), \
            mock.patch.object(Q, "llm_json", **({"return_value": llm} if llm else {"side_effect": Q.LLMError("no key")})):
        out = Q.respond({"question": question, "askedAt": ASKED, "history": history or [], "pending": pending})
    return out, ask


JAVA = [R("자바", "skillIds", ["S001"])]
MAY = {"from": "2027-05", "to": "2027-05"}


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


class LinkTest(unittest.TestCase):
    """질문 해석 결과 거르기, 규칙 확정, LLM ID 고르기 결과 반영"""
    def parse(self, q, conds, **kw):
        with mock.patch.object(Q, "llm_json", return_value={"branch": "QUERY", "intent": "employee_search", "conditions": conds, **kw}):
            return Q.parse({"question": q, "askedAt": ASKED}, {"intent": None, "filters": {}, "target": {}})

    def test_parse_filters(self):
        got = self.parse("공공 도메인 스킬셋 있는 자바 사람", [{"field": "domainIds", "text": "공공"}, {"field": "skillIds", "text": "자바"},
                                                     {"field": "skillIds", "text": "파이썬"}, {"field": "roleIds", "text": "사람"}])
        self.assertEqual([(c["field"], c["text"], c["marked"]) for c in got["conditions"]],
                         [("skillsetIds", "공공", True), ("skillIds", "자바", False)])   # 표시 단어가 종류를 정함, 질문에 없는 표기·일반어는 버림
        got = self.parse("자바 사람", [], branch="?", intent="?")
        self.assertEqual((got["branch"], got["intent"]), ("QUERY", "employee_search"))           # 모르는 값은 기본값

    def test_parse_requirement_and_extras(self):
        got = self.parse("Java기반 결제 시스템 설계 경험 풍부한 시니어, 끝난 프로젝트 기술 보여줘",
                         [{"field": "skillIds", "text": "Java"}, {"field": "projectIds", "text": "결제 시스템 설계", "keywords": ["결제", "Java", "없는말"]}],
                         expand=["skill", "?"], scope="?", projectStatus="ended", career={"min": 15, "max": None})
        req = got["conditions"][1]
        self.assertEqual((req["text"], req["keywords"]), ("결제 시스템 설계", ["결제"]))   # 경험 요구도 조건, 핵심 낱말은 질문에 있고 다른 조건이 아닌 것만
        self.assertEqual((got["expand"], got["scope"], got["projectStatus"], got["career"]), (["skill"], None, "ended", {"min": 15, "max": None}))
        got = self.parse("V181 연차 대비 어때", [])
        self.assertEqual([(c["field"], c["text"]) for c in got["conditions"]], [("employeeName", "V181")])   # 사번도 사람

    def test_rules(self):
        self.assertEqual(Q.rule_ids("jobIds", "개발자", "개발자 찾아줘"), ("jobIds", ["J05"]))            # 꾸밈말 없는 직군
        self.assertEqual(Q.rule_ids("domainIds", "금융", "금융 쪽 사람"), ("domainIds", ["D07", "D08"]))   # 일반 표현은 모두
        self.assertEqual(Q.rule_ids("skillIds", "SA", "SA 해본 사람"), ("roleIds", ["R05"]))            # 종류를 잘못 골라도 다른 표 규칙으로

    def link(self, q, conds, links=None, error=False, jev=None):
        conds = [{"alias": "", "marked": False, **c} for c in conds]
        kw = {"side_effect": Q.LLMError("x")} if error else {"return_value": links or {}}
        with mock.patch.object(Q, "pick_ids", **kw) as pick, mock.patch.object(Q, "jev_candidates", return_value=jev or {}):
            return Q.link_conditions(q, conds), pick

    def test_link_by_llm(self):
        (out, _), pick = self.link("가나물산 경험", [{"field": "clientIds", "text": "가나물산"}], {0: {"status": "linked", "ids": ["C01", "X"]}})
        cands = pick.call_args.args[1][0][1]
        self.assertIn("C01", cands)                                           # 모든 표에서 글자 비슷한 후보
        (out, _), _ = self.link("가나물산 경험", [{"field": "clientIds", "text": "가나물산"}], {0: {"status": "linked", "ids": ["X"]}})
        self.assertEqual(out[0]["status"], "unresolved")                      # 후보에 없는 ID는 버림

    def test_small_table_full_list(self):
        """LLM이 고른 표가 작으면 후보를 자르지 않음 (한글 이름은 영문 표준 이름과 글자가 안 겹침)"""
        (_, _), pick = self.link("소프트웨어 아키텍쳐 스킬셋 평균 대비", [{"field": "skillsetIds", "text": "소프트웨어 아키텍쳐", "marked": True}])
        self.assertIn("SS10", pick.call_args.args[1][0][1])

    def test_link_results(self):
        q, c = "Spring 쓰는 사람", [{"field": "skillIds", "text": "Sprin"}]
        (out, _), pick = self.link(q, c, {0: {"status": "same", "ids": ["S070"]}})
        self.assertEqual((out[0]["status"], out[0]["standardIds"], out[0]["field"], out[0]["vague"]), ("linked", ["S070"], "skillIds", False))
        ids = [i for i, f in pick.call_args.args[1][0][1].items() if f == "skillIds"][:2]
        (out, _), _ = self.link(q, c, {0: {"status": "related", "ids": ids}})
        self.assertEqual((out[0]["status"], out[0]["standardIds"], out[0]["vague"], out[0]["related"]), ("linked", ids, True, True))   # 관련된 것 여러 개 = 모호한 조건 하나
        (out, _), _ = self.link(q, c, {0: {"status": "none", "ids": []}})
        self.assertEqual((out[0]["status"], out[0]["suggestions"]), ("unresolved", []))
        (out, _), _ = self.link(q, c, error=True)
        self.assertEqual(out[0]["status"], "unresolved")                        # 고르기 실패 → 못 찾음 (되묻기)

    def test_link_jev_related(self):
        q, c = "택배 배송 추적 해본 사람", [{"field": "projectIds", "text": "택배 배송 추적"}]
        (out, _), _ = self.link(q, c, {0: {"status": "none", "ids": []}}, jev={"P0001": 0.8, "P0002": 0.2})
        self.assertEqual((out[0]["status"], out[0]["standardIds"], out[0]["related"]), ("linked", ["P0001"], True))   # LLM 이 못 골라도 Jev 가 확신하면 관련

    def test_link_rules_first(self):
        (out, name), pick = self.link("가나 경기도 공공 프로젝트 해본 박우도", [{"field": "projectIds", "text": "경기도 공공 프로젝트"},
                                                                    {"field": "employeeName", "text": "박우도"}])
        pick.assert_not_called()                                               # 규칙으로 끝나면 LLM 고르기 없음
        self.assertEqual([(r["text"], r["field"]) for r in out], [("경기도", "clientIds"), ("공공", "domainIds")])   # 고객사·도메인 + 프로젝트는 나눔
        self.assertEqual(name, "박우도")

    def test_person_name(self):
        self.assertEqual(Q.person_name("박우", "박우도의 성과를 평균 대비 확인"), "박우도")    # 조사는 한 번만 (끝 글자 '도' 살림)
        self.assertEqual(Q.person_name("최서", "최서도가 평균보다 잘해?"), "최서도")
        self.assertEqual(Q.person_name("조진하 연차", "조진하 연차에 비해 어때?"), "조진하")    # 첫 낱말만
        self.assertEqual(Q.person_name("그 권아도", "그 권아도의 성과는?"), "권아도")          # 지시어 빼고
        self.assertEqual(Q.person_name("김민호", "김민호에게 맡길까"), "김민호")
        self.assertIsNone(Q.person_name("AA", "AA로 TypeScript 써본 사람"))                  # 한글 이름이 아님
        self.assertEqual(Q.person_name("유경", "유경은 연차 대비 어때?"), "유경은")          # ponytail: 3글자 낱말은 그대로


class LinkRuleTest(unittest.TestCase):
    def test_generic(self):
        self.assertEqual(Q.generic_ids("DOMAIN", "금융", "금융 쪽 사람"), ["D07", "D08"])
        self.assertEqual(Q.generic_ids("DOMAIN", "금융", "1금융권 쪽 사람"), ["D07"])          # 앞뒤 글자로 좁힘
        self.assertEqual(Q.generic_ids("DOMAIN", "제조", "제조 대외 쪽"), ["D05"])
        self.assertEqual(Q.generic_ids("DOMAIN", "통신", "통신 쪽"), [])                          # 표준 이름 그대로
        self.assertEqual(Q.generic_ids("SKILL", "금융", "금융"), [])                              # 도메인만

    def test_member_skill(self):
        self.assertEqual(Q.member_skill_ids().get("S070"), ["MS127"])      # Spring Framework ↔ Spring

    def test_in_project(self):
        self.assertTrue(Q._in_project("[가나물산] 물류 구축 끝나고 팀원들 기술", "가나물산", "물류 구축"))
        self.assertTrue(Q._in_project("물류 구축(가나물산) 끝나고", "가나물산", "물류 구축"))
        self.assertFalse(Q._in_project("가나물산에서 PM 해본 물류 구축", "가나물산", "PM"))

class BuildQueryTest(unittest.TestCase):
    """규칙으로 채우는 칸과 이전 조건 합치기"""
    def test_rules(self):
        out, _ = respond("5월에 투입 가능한 자바 되는 사람 10명, 10년 차 이상", resolved=JAVA, intent="available_staff", career={"min": 10, "max": None})
        self.assertEqual(out["filters"], {"skillIds": ["S001"], "memberSkillIds": ["MS001"], "availability": {"from": "2027-05", "to": "2027-05"},
                                          "minCareerYears": 10, "careerScope": "total"})
        self.assertEqual((out["intent"], out["limit"]), ("available_staff", 10))
        out, _ = respond("시니어 개발자 찾아줘", resolved=[R("개발자", "jobIds", ["J05"])], career={"min": 15, "max": None})
        self.assertEqual((out["filters"]["minCareerYears"], out["filters"]["jobIds"]), (15, ["J05"]))   # 경력은 질문 해석(LLM)이 년 범위로
        out, _ = respond("주니어 개발자", resolved=[R("개발자", "jobIds", ["J05"])], career={"min": None, "max": 7})
        self.assertEqual((out["filters"].get("minCareerYears"), out["filters"]["maxCareerYears"]), (None, 7))
        self.assertNotIn("minCareerYears", respond("2015년 프로젝트 해본 사람", resolved=JAVA)[0]["filters"])
        for q in ("가나 '13년 차세대 구축이랑 비슷한 경험", "가나 2001년 차세대 시스템 구축 해본 사람"):
            self.assertNotIn("minCareerYears", respond(q, resolved=JAVA)[0]["filters"])     # 프로젝트 이름 속 "차세대"는 연차가 아님
        out, _ = respond("가나 물류 구축 끝난 뒤 팀원 기술", resolved=[R("가나 물류 구축", "projectIds", ["P0001"])], intent="project_review",
                         projectStatus="ended", expand=["skill"])
        self.assertEqual(out["filters"], {"projectIds": ["P0001"], "projectStatus": "ended"})   # 상태는 질문 해석(LLM)
        self.assertEqual(out["expand"], ["skill"])

    def test_intent_rules(self):
        out, _ = respond("가나물산 경험 있는 사람", resolved=[R("가나물산", "clientIds", ["C01"])])
        self.assertEqual(out["intent"], "employee_search")               # 목적은 질문 해석(LLM) 그대로 (고객사 경험도 사람 찾기)
        out, _ = respond("우리 팀에서 다음 달 지원 보낼 사람", resolved=JAVA, intent="short_term_support")
        self.assertEqual((out["intent"], out["filters"]["scope"]), ("short_term_support", "my_team"))   # 단기 지원은 팀원 안에서

    def test_similar_and_client_in_project(self):
        out, _ = respond("[가나물산] 물류 구축이랑 비슷한 거 해본 사람",
                         resolved=[R("물류 구축", "projectIds", ["P0001"]), R("가나물산", "clientIds", ["C01"])])
        self.assertEqual(out["target"], {"similarToProjectId": "P0001"})
        self.assertEqual(out["filters"], {})                              # 프로젝트 이름 속 고객사는 조건 아님

    def test_person(self):
        out, _ = respond("홍길동 연차 대비 어때?", name="홍길동", intent="growth_check")
        self.assertEqual((out["target"], out["intent"]), ({"employeeName": "홍길동"}, "growth_check"))

    def test_follow_and_pending(self):
        history = [{"role": "user", "text": "5월에 투입 가능한 PM"},
                   {"role": "assistant", "text": "찾았어요", "query": {"intent": "available_staff", "filters": {"roleIds": ["R01"], "availability": MAY}, "target": {}}}]
        out, _ = respond("그중에 자바 되는 사람만", resolved=JAVA, intent="available_staff", history=history)
        self.assertEqual(out["filters"], {"roleIds": ["R01"], "availability": MAY, "skillIds": ["S001"], "memberSkillIds": ["MS001"]})
        self.assertEqual(history[1]["query"]["filters"], {"roleIds": ["R01"], "availability": MAY})   # 이전 query는 그대로
        self.assertEqual(respond("그중에 자바 되는 사람만", resolved=JAVA, intent="employee_search", history=history)[0]["intent"],
                         "available_staff")                                     # 목적을 바꾸는 말이 없으면 앞 목적
        self.assertEqual(respond("그중에 가나 물류 구축이랑 비슷한 경험", resolved=JAVA, intent="similar_experience", history=history)[0]["intent"],
                         "similar_experience")                                  # "비슷" → 목적 바뀜
        pending = {"intent": None, "filters": {"skillIds": ["S001"]}, "target": {}, "clarify": "purpose", "clarifyCount": 1}
        out, _ = respond("비슷한 경험 찾는 거야", intent="similar_experience", pending=pending)
        self.assertEqual((out["intent"], out["filters"]["skillIds"]), ("similar_experience", ["S001"]))


class RespondTest(unittest.TestCase):
    def test_invalid_input(self):
        for q in ("   ", "가" * 501, " 가 "):                              # 빈 입력, 500자 초과, 2자 미만
            out, ask = respond(q)
            self.assertEqual(out, {"type": "notice", "reason": "INVALID_INPUT"})
            ask.assert_not_called()

    def test_out_of_scope(self):
        out, _ = respond("자바 하는 사람 연봉 얼마야?", branch="OUT_OF_SCOPE", resolved=JAVA)
        self.assertEqual(out, {"type": "notice", "reason": "OUT_OF_SCOPE"})
        for intent, word in (("hiring_needs", "채용"), ("training_targets", "교육")):   # 채용·교육은 MVP 범위 밖 → 분기가 OUT_OF_SCOPE
            self.assertNotIn(intent, Q.INTENTS)
            self.assertIn(word, Q.BRANCH["OUT_OF_SCOPE"])

    def test_clarify(self):
        out, _ = respond("자바 하는 사람?", branch="CLARIFY_PURPOSE", resolved=JAVA)
        self.assertEqual((out["type"], out["about"], out["question"]), ("clarify", "purpose", Q.CLARIFY["purpose"][0]))
        self.assertEqual(out["pending"], {"intent": None, "filters": {"skillIds": ["S001"], "memberSkillIds": ["MS001"]},
                                          "target": {}, "limit": 20, "clarify": "purpose", "clarifyCount": 1, "resolved": JAVA})
        self.assertTrue(out["options"])
        pending = {**out["pending"], "clarifyCount": 2}
        self.assertEqual(respond("글쎄", branch="CLARIFY_PURPOSE", pending=pending)[0], {"type": "notice", "reason": "TOO_MANY_CLARIFY"})

    def test_clarify_question_by_llm(self):
        out, _ = respond("자바 하는 사람?", branch="CLARIFY_PURPOSE", resolved=JAVA, llm={"question": "어떤 일로 찾으시나요?"})
        self.assertEqual(out["question"], "어떤 일로 찾으시나요?")      # 되묻는 문장은 LLM, 실패하면 정해 둔 문구 (test_clarify)
        self.assertEqual(out["options"][-1], Q.OTHER)                     # 보기 끝은 항상 기타

    def test_required_slot(self):
        """목적별 필수 칸이 비면 검색 대신 되묻기 (목적은 남김)"""
        out, _ = respond("V001 경력 정체인가", intent="growth_check")
        self.assertEqual((out["type"], out["about"], out["pending"]["intent"]), ("clarify", "target", "growth_check"))
        out, _ = respond("다음주에 투입 가능한 사람", intent="available_staff")
        self.assertEqual((out["type"], out["about"]), ("clarify", "time"))
        self.assertEqual(respond("3월에 투입 가능한 사람", intent="available_staff")[0]["type"], "query")
        self.assertEqual(respond("박우도 경력 정체인가", intent="growth_check", name="박우도")[0]["type"], "query")

    def test_purpose_options(self):
        """목적 보기: 정해 둔 목적 + 질문 조건 이름 + 기타"""
        with mock.patch.object(Q, "llm_json", side_effect=Q.LLMError("x")):
            out = Q.clarify({"question": "자바 하는 사람?", "askedAt": ASKED}, {"intent": "employee_search", "filters": {}, "target": {}, "resolved": JAVA},
                            "purpose")
        self.assertEqual([o.get("intent") for o in out["options"]], ["available_staff", "short_term_support", "similar_experience", None])
        self.assertEqual(out["options"][0]["label"], "자바: 투입 가능한 사람 찾기")

    def test_time_options_and_choose(self):
        """시점 보기 → 고르면 Jev 없이 바로 검색 (목적·조건은 pending 그대로)"""
        out, _ = respond("자바 투입 가능한 사람", resolved=JAVA, intent="available_staff")
        self.assertEqual([o["label"] for o in out["options"]][:2], ["2026년 11월 (이번 달)", "2026년 12월 (다음 달)"])
        with mock.patch.object(Q, "parse") as ask:
            got = Q.respond({"question": "2026년 12월 (다음 달)", "askedAt": ASKED, "pending": out["pending"], "option": out["options"][1]})
        ask.assert_not_called()
        self.assertEqual(Q.respond({"question": "x", "askedAt": ASKED, "pending": {**out["pending"], "limit": 3},
                                    "option": out["options"][1]})["limit"], 3)          # "3명"은 되묻기를 거쳐도 남음
        self.assertEqual((got["type"], got["intent"], got["filters"]["availability"], got["filters"]["skillIds"]),
                         ("query", "available_staff", {"from": "2026-12", "to": "2026-12"}, ["S001"]))
        with mock.patch.object(Q, "member_skill_ids", return_value={}):
            got = Q.respond({"question": "Java", "askedAt": ASKED, "pending": {"intent": "employee_search", "filters": {}, "target": {}},
                             "option": {"label": "Java", "field": "skillIds", "standardId": "S001"}})
        self.assertEqual((got["filters"], got["resolved"][0]["standardIds"]), ({"skillIds": ["S001"]}, ["S001"]))

    def test_named_target_is_query(self):
        out, _ = respond("가나물산 프로젝트 끝난 거 기술", branch="CLARIFY_TARGET", resolved=[R("가나물산", "clientIds", ["C01"])])
        self.assertEqual(out["type"], "query")                            # 대상 이름을 확정했으면 되묻지 않음
        self.assertEqual(respond("그 프로젝트 자바", branch="CLARIFY_TARGET", resolved=JAVA)[0]["type"], "clarify")

    def test_candidate_not_found_partial(self):
        sugg = [{"standardId": "P1903", "name": "NEW 2011년 ITO 사업 1차", "probability": 0.45},
                {"standardId": "P1483", "name": "NEW 2016년 ITO 사업 1차", "probability": 0.44}]
        out, _ = respond("자바 NEW ITO 사업 1차 해본 사람", resolved=JAVA + [R("NEW ITO 사업 1차", "projectIds", suggestions=sugg)],
                         intent="available_staff")
        self.assertEqual((out["type"], out["about"]), ("clarify", "missing"))   # 같은 것도 관련된 것도 없는 조건만 되묻기
        self.assertEqual([o["label"] for o in out["options"]], ["「NEW ITO 사업 1차」 빼고 찾기", Q.OTHER["label"]])
        self.assertEqual((out["pending"]["intent"], [r["text"] for r in out["pending"]["resolved"]]), ("available_staff", ["자바"]))   # 목적·연결된 조건은 이어감
        out, _ = respond("자바 Java8 해본 사람", resolved=JAVA + [R("Java8", "skillIds"), R("Java8", "skillIds", ["S001"])])
        self.assertEqual(out["type"], "query")                            # 같은 표기가 다른 표에서 연결됐으면 묻지 않음
        skip = Q.choose({"question": "빼고 찾기", "askedAt": ASKED, "option": {"label": "「없는기술」 빼고 찾기"},
                         "pending": {"intent": "employee_search", "filters": {"skillIds": ["S001"]}, "target": {}, "resolved": JAVA}})
        self.assertEqual((skip["type"], skip["filters"], [r["text"] for r in skip["resolved"]]), ("query", {"skillIds": ["S001"]}, ["자바"]))   # 빼고 찾기 → 나머지로

    def test_temporary_error(self):
        with mock.patch.object(Q, "llm_json", side_effect=Q.LLMError("down")):
            out = Q.respond({"question": "자바 하는 사람", "askedAt": ASKED})
        self.assertEqual(out, {"type": "notice", "reason": "TEMPORARY_ERROR"})


if __name__ == "__main__":
    unittest.main()
