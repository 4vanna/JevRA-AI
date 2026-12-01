"""챗봇 응답 만들기 (Jev·LLM 없이: 첫 Jev 요청·낱말 라벨·연결·되묻는 문장을 가짜로 바꿔 끼움)

    python -m unittest tests/test_chatbot_query.py
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "chatbot"))
import query as Q  # noqa: E402

mock.patch.object(Q.llm_parse, "picks", side_effect=Q.LLMError("테스트")).start()   # LLM 표기 추출은 RouteTest에서만, 나머지는 Jev 낱말 라벨 경로

ASKED = "2026-11-25"


def R(text, field, ids=(), status=None, suggestions=()):
    """resolved 한 건. ids가 있으면 linked"""
    return {"text": text, "field": field, "standardIds": list(ids), "status": status or ("linked" if ids else "unresolved"),
            "confidence": 1.0 if ids else 0.6, "suggestions": list(suggestions), "hrReason": None if ids else "LOW_CONFIDENCE"}


def respond(question, branch="QUERY", resolved=(), intent="employee_search", name=None, history=None, pending=None, llm=None):
    """첫 Jev 답(분기·intent)과 조건 연결 결과를 정해 두고 respond. llm: 되묻는 문장 LLM 답 (None이면 호출 실패)"""
    first = {"branch": {"choice": branch, "confidence": 0.9}, "intent": {"choice": intent, "confidence": 0.9}}
    with mock.patch.object(Q, "ask", return_value=first) as ask, mock.patch.object(Q, "pick", return_value={}), \
            mock.patch.object(Q, "conditions", return_value=([dict(r) for r in resolved], name)), \
            mock.patch.object(Q, "member_skill_ids", return_value={"S001": ["MS001"]}), \
            mock.patch.object(Q, "llm_json", **({"return_value": llm} if llm else {"side_effect": Q.LLMError("no key")})):
        out = Q.respond({"question": question, "askedAt": ASKED, "history": history or [], "pending": pending})
    return out, ask


JAVA = [R("자바", "skillIds", ["S001"])]
MAY = {"from": "2027-05", "to": "2027-05"}


class RouteTest(unittest.TestCase):
    """LLM 표기 → 연결. 못 뽑았거나 연결에 실패하면 그 질문만 Jev 낱말 라벨로 다시"""
    REQ = {"question": "PM으로 들어간 사람", "askedAt": ASKED, "history": []}
    BASE = {"intent": None, "filters": {}, "target": {}}

    def run_route(self, llm_result):
        with mock.patch.object(Q.llm_parse, "picks", return_value={"work": [("PM", 1.0)]}), \
                mock.patch.object(Q, "pick", return_value={}) as pick, \
                mock.patch.object(Q, "conditions", side_effect=[llm_result, (JAVA, None)]):
            return Q.resolve_conditions(self.REQ, self.BASE, [], {}), pick

    def test_llm_linked_kept(self):
        out, pick = self.run_route(([R("PM", "roleIds", ["R01"])], None))
        self.assertEqual(out[0][0]["standardIds"], ["R01"])
        pick.assert_not_called()

    def test_unresolved_falls_back_to_jev(self):
        out, pick = self.run_route(([R("PM", "roleIds")], None))          # 연결 실패 → Jev 낱말 라벨
        self.assertEqual(out, (JAVA, None))
        pick.assert_called_once()

    def test_nothing_extracted_falls_back(self):
        out, pick = self.run_route(([], None))
        self.assertEqual(out, (JAVA, None))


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


class SpanRuleTest(unittest.TestCase):
    """조각 자르기·정리 규칙"""
    def test_spans_and_josa(self):
        self.assertIn("자바", Q.spans("자바를 쓰는 사람"))                       # 조사를 뗀 조각도
        self.assertEqual(Q.strip_josa("가나물산에서"), "가나물산")

    def test_clean(self):
        self.assertEqual(Q.clean("자바 경험"), "자바")                            # 끝 일반어는 뗌
        self.assertIsNone(Q.clean("팀원 중에서"))                                 # 일반어뿐
        self.assertIsNone(Q.clean("자바를 쓰는 PM"))                              # 중간 단어에 조사 (구 경계를 넘음)

    def test_job_vs_role(self):
        q = "5월에 투입 가능한 개발자"
        self.assertEqual(Q.kinds_for("개발자", [("work", 0.9)], q)[0][0], "jobIds")           # 꾸밈말 없는 직군은 직무
        self.assertEqual(Q.kinds_for("데이터 엔지니어", [("work", 0.9)], q)[0][0], "roleIds")
        self.assertEqual(Q.modified("아키텍트", "시스템 아키텍트 해본 사람"), "시스템 아키텍트")   # 꾸밈말 → 역할로 합침
        self.assertIsNone(Q.modified("개발자", "10년 차 이상 개발자"))
        self.assertIsNone(Q.modified("개발자", "15년차 개발자 찾아줘"))                   # 수량 낱말은 꾸밈말이 아님

    def test_skill_before_job(self):
        """기술 + 직군 ("자바 개발자"): 낱말 라벨이 자바(기술)·개발자(일)로 나누면 개발자는 꾸밈말 없는 직무"""
        picked = {"skillIds": [("자바", 0.9)], "work": [("개발자", 0.9)]}
        echo = lambda q, items: [R(t, k[0][0], ["X"]) for t, k in items]
        with mock.patch.object(Q, "link", side_effect=echo), mock.patch.object(Q, "project_link", return_value=None), \
                mock.patch.object(Q, "marker_links", return_value=[]):
            resolved, _ = Q.conditions("5월에 투입 가능한 자바 개발자", picked)
        self.assertEqual(sorted((r["text"], r["field"]) for r in resolved), [("개발자", "jobIds"), ("자바", "skillIds")])
        self.assertIsNone(Q.modified("개발자", "자바 개발자 찾아줘", {"자바"}))       # 다른 종류로 고른 말은 꾸밈말 아님
        with mock.patch.object(Q, "judge_row") as jr:
            self.assertEqual(Q._judge("개발자 찾아줘", [("jobIds", "개발자")])[0]["standardIds"], ["J05"])
        jr.assert_not_called()                                              # 꾸밈말 없는 직군은 판정 없이 직무

    def test_client_dictionary(self):
        """Jev가 놓친 고객사도 표준 고객사 이름과 정확히 같으면 조건으로 ("경기도에서" → 경기도)"""
        echo = lambda q, items: [R(s, k[0][0], ["X"]) for s, k in items]
        with mock.patch.object(Q, "link", side_effect=echo), mock.patch.object(Q, "project_link", return_value=None), \
                mock.patch.object(Q, "marker_links", return_value=[]):
            resolved, _ = Q.conditions("경기도에서 SQLite 써본 사람", {"skillIds": [("SQLite", 0.9)]})
        self.assertIn(("경기도", "clientIds"), [(r["text"], r["field"]) for r in resolved])

    def test_person_name(self):
        self.assertEqual(Q.person_name("박우", "박우도의 성과를 평균 대비 확인"), "박우도")    # 조사는 한 번만 (끝 글자 '도' 살림)
        self.assertEqual(Q.person_name("최서", "최서도가 평균보다 잘해?"), "최서도")
        self.assertEqual(Q.person_name("조진하 연차", "조진하 연차에 비해 어때?"), "조진하")    # 첫 낱말만
        self.assertEqual(Q.person_name("그 권아도", "그 권아도의 성과는?"), "권아도")          # 지시어 빼고
        self.assertEqual(Q.person_name("김민호", "김민호에게 맡길까"), "김민호")
        self.assertIsNone(Q.person_name("AA", "AA로 TypeScript 써본 사람"))                  # 한글 이름이 아님
        self.assertEqual(Q.person_name("유경", "유경은 연차 대비 어때?"), "유경은")          # ponytail: 3글자 낱말은 그대로


def P(**probs):
    """낱말 하나의 Jev 답 (보기별 확률). 나머지 확률은 O"""
    return {"choice": max(probs, key=probs.get), "probabilities": {**probs, "O": 1 - sum(probs.values())}}


class PickTest(unittest.TestCase):
    """낱말 라벨 → 조각"""
    def pick(self, q, labels):
        ws = Q.words(q)
        self.assertEqual(len(ws), len(labels))
        return dict(Q.pick(q, ws, {f"t{i}": a for i, a in enumerate(labels) if a}))

    def test_group(self):
        q = "정지연이 공공 Domain 스킬셋 기준으로 평균보다 잘하고 있어?"
        got = self.pick(q, [P(**{"B-employeeName": 0.9}), P(**{"B-work": 0.8}), P(**{"I-work": 0.7}), None, None, None, None, None])
        self.assertEqual(got, {"employeeName": [("정지연", 1.0)], "work": [("공공 Domain", 1.0)]})   # 조사 떼고, 이어지는 낱말은 묶음

    def test_two_of_a_kind(self):
        got = self.pick("자바랑 파이썬 하는 사람", [P(**{"B-skillIds": 0.9}), P(**{"B-skillIds": 0.9}), None, None])
        self.assertEqual(got, {"skillIds": [("자바", 1.0), ("파이썬", 1.0)]})       # 같은 종류 둘도 한 번에

    def test_marker_and_punct(self):
        q = "Cloud/Infra Engineering 직무, Middleware, Database Eng. 스킬셋"
        w = lambda t: P(**{f"{t}-work": 0.9})
        got = self.pick(q, [w("B"), w("I"), w("I"), w("B"), w("I"), w("I"), None])
        self.assertEqual(got, {"work": [("Cloud/Infra Engineering", 1.0), ("Middleware, Database Eng", 1.0)]})   # 표시어는 떼고, 이름 속 쉼표는 그대로
        d = lambda t: P(**{f"{t}-domainIds": 0.9})
        self.assertEqual(self.pick("금융 도메인 인력 기술 구성", [d("B"), d("I"), None, None, None]), {"domainIds": [("금융", 1.0)]})   # 종류 이름도 뗌

    def test_unsure_name(self):
        """낯선 이름: O가 1순위여도 O가 아닐 확률이 IN_NAME 이상이면 이름. 종류 확률이 KIND_MIN 이상이면 모두 후보"""
        got = self.pick("6월부터 Mspp 할 사람", [None, P(**{"B-work": 0.2, "B-skillIds": 0.15, "B-employeeName": 0.1}), None, None])
        self.assertEqual(sorted(got), ["employeeName", "skillIds", "work"])
        self.assertEqual(self.pick("6월부터 Mspp 할 사람", [None, P(**{"B-skillIds": 0.3}), None, None]), {})   # 0.3 < IN_NAME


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

    def test_exact_project(self):
        with mock.patch.object(Q, "judge_row", return_value=([], {})) as jr:
            r = Q._judge("끝난 디지털대성 학습 콘텐츠 검색 고도화 기술", [("projectIds", "디지털대성 학습 콘텐츠 검색 고도화")])
        self.assertEqual(r[0]["standardIds"], ["P0970"])               # 이름이 정확히 같은 프로젝트 하나 → 바로 확정
        jr.assert_not_called()

    def test_no_reuse(self):
        """다른 질문의 Jev 답을 쓰지 않는다 (질문마다 따로, 실행 순서와 무관)"""
        with mock.patch.object(Q, "judge_row", return_value=([], {})) as jr:
            Q._judge("자바 하는 사람", [("skillIds", "자바")])
        self.assertIs(jr.call_args.kwargs["reuse"], False)


class BuildQueryTest(unittest.TestCase):
    """규칙으로 채우는 칸과 이전 조건 합치기"""
    def test_rules(self):
        out, _ = respond("5월에 투입 가능한 자바 되는 사람 10명, 10년 차 이상", resolved=JAVA, intent="available_staff")
        self.assertEqual(out["filters"], {"skillIds": ["S001"], "memberSkillIds": ["MS001"], "availability": {"from": "2027-05", "to": "2027-05"},
                                          "minCareerYears": 10, "careerScope": "total"})
        self.assertEqual((out["intent"], out["limit"]), ("available_staff", 10))
        out, _ = respond("15년차 개발자 찾아줘", resolved=[R("개발자", "jobIds", ["J05"])])
        self.assertEqual((out["filters"]["minCareerYears"], out["filters"]["jobIds"]), (15, ["J05"]))   # "N년차"도 N년 이상
        self.assertNotIn("minCareerYears", respond("2015년 프로젝트 해본 사람", resolved=JAVA)[0]["filters"])
        out, _ = respond("가나 물류 구축 끝난 뒤 팀원 기술", resolved=[R("가나 물류 구축", "projectIds", ["P0001"])], intent="project_review")
        self.assertEqual(out["filters"], {"projectIds": ["P0001"], "projectStatus": "ended"})

    def test_intent_rules(self):
        out, _ = respond("가나물산 경험 있는 사람", resolved=[R("가나물산", "clientIds", ["C01"])])
        self.assertEqual(out["intent"], "similar_experience")            # 고객사 경험으로 찾기
        out, _ = respond("다음 달 자바 되는 사람", resolved=JAVA)
        self.assertEqual(out["intent"], "available_staff")               # 시점이 있으면 투입 가능 인력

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
                                          "target": {}, "limit": 20, "clarify": "purpose", "clarifyCount": 1})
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

    def test_purpose_options_from_jev(self):
        """목적 보기: Jev 목적 확률 상위 (0.1 이상) + 질문 조건 이름, 모자라면 정해 둔 보기"""
        first = {"branch": {"choice": "CLARIFY_PURPOSE", "confidence": 0.9},
                 "intent": {"choice": "employee_search", "confidence": 0.5,
                            "probabilities": {"employee_search": 0.5, "skill_distribution": 0.3, "growth_check": 0.05}}}
        with mock.patch.object(Q, "llm_json", side_effect=Q.LLMError("x")):
            out = Q.clarify({"question": "자바 하는 사람?", "askedAt": ASKED}, {"intent": "employee_search", "filters": {}, "target": {}, "resolved": JAVA},
                            "purpose", first=first)
        self.assertEqual([o.get("intent") for o in out["options"]], ["employee_search", "skill_distribution", "available_staff", None])
        self.assertEqual(out["options"][0]["label"], "자바: 조건에 맞는 사람 찾기")

    def test_time_options_and_choose(self):
        """시점 보기 → 고르면 Jev 없이 바로 검색 (목적·조건은 pending 그대로)"""
        out, _ = respond("자바 투입 가능한 사람", resolved=JAVA, intent="available_staff")
        self.assertEqual([o["label"] for o in out["options"]][:2], ["2026년 11월 (이번 달)", "2026년 12월 (다음 달)"])
        with mock.patch.object(Q, "ask") as ask:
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
        self.assertEqual((out["type"], out["about"]), ("clarify", "candidate"))
        self.assertEqual([o.get("standardId") for o in out["options"]], ["P1903", "P1483", None])   # 후보 + 기타
        self.assertEqual(out["pending"]["intent"], "available_staff")    # 목적은 이미 앎
        out, _ = respond("자바 Java8 해본 사람", resolved=JAVA + [R("Java8", "skillIds", suggestions=[{"standardId": "S001", "name": "Java", "probability": 0.5}])])
        self.assertEqual(out["type"], "query")                            # 이미 조건에 있는 후보는 묻지 않음
        out, _ = respond("없는기술 해본 사람", resolved=[R("없는기술", "skillIds")])
        self.assertEqual(out, {"type": "notice", "reason": "NOT_FOUND"})
        out, _ = respond("자바 없는기술 해본 사람", resolved=JAVA + [R("없는기술", "skillIds")])
        self.assertEqual((out["type"], out["filters"]["skillIds"]), ("query", ["S001"]))   # 못 찾은 건 resolved에만

    def test_temporary_error(self):
        with mock.patch.object(Q, "jev_call", side_effect=Q.JevError("down")):
            out = Q.respond({"question": "자바 하는 사람", "askedAt": ASKED})
        self.assertEqual(out, {"type": "notice", "reason": "TEMPORARY_ERROR"})


if __name__ == "__main__":
    unittest.main()
