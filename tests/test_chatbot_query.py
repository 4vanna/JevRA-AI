"""챗봇 응답 만들기 (Jev 없이: 조각 선택 Jev와 연결은 가짜로 바꿔 끼움)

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
# 표기 → (칸, ID). 칸이 맞을 때만 연결
TABLE = {"자바": ("skillIds", "S001"), "PM": ("roleIds", "R01"), "가나물산": ("clientIds", "C01"),
         "물류 구축": ("projectIds", "P0001"), "금융": ("skillsetIds", "SS20")}


def fake_judge(question, items):
    out = []
    for f, t in items:
        ok = TABLE.get(t, (None,))[0] == f
        out.append({"text": t, "field": f, "standardIds": [TABLE[t][1]] if ok else [], "status": "linked" if ok else "unresolved",
                    "confidence": 1.0 if ok else 0.4, "suggestions": [], "hrReason": None if ok else "LOW_CONFIDENCE"})
    return out


def fake_jev(picks, intent="employee_search", branch="QUERY", conf=None):
    """종류 → 고를 표기 목록. 선택지에 남아 있는 첫 표기를 고른다 (두 번째 요청에서는 이미 고른 것이 빠짐)."""
    def call(state, qs, kind=None):
        ans = {}
        for k, q in qs.items():
            if k in ("branch", "intent"):
                c = branch if k == "branch" else intent
            else:
                opts = {v: o for o, v in q["criteria"].items()}
                c = next((opts[t] for t in picks.get(k, []) if t in opts), "NONE")
            ans[k] = {"choice": c, "confidence": (conf or {}).get(k, 0.9), "probabilities": {}}
        return {"answers": ans, "model": "jev"}
    return call


def run(picks, question, history=None, pending=None, project=None, **kw):
    with mock.patch.object(Q, "jev_call", side_effect=fake_jev(picks, **kw)), mock.patch.object(Q, "_judge", side_effect=fake_judge), \
            mock.patch.object(Q, "project_span", return_value=project), \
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


class SpanTest(unittest.TestCase):
    def test_spans(self):
        sp = Q.spans("자바를 쓴 사람")
        self.assertIn("자바를", sp)
        self.assertIn("자바", sp)                    # 조사 뗀 형태
        self.assertIn("자바를 쓴 사람", sp)

    def test_clean(self):
        self.assertEqual(Q.clean("데이터 엔지니어 경험"), "데이터 엔지니어")   # 끝 일반어
        self.assertEqual(Q.clean("2023년 물류"), "물류")                       # 앞 연도 낱말
        self.assertIsNone(Q.clean("자바를 쓴 사람"))                           # 중간 단어에 조사 → 구 경계를 넘음
        self.assertIsNone(Q.clean("중에서"))

    def test_kinds(self):
        self.assertEqual(Q.kinds_for("데이터", [("work", 0.9)], "데이터 직무 사람"), [("jobIds", True), ("roleIds", False)])
        self.assertEqual(Q.kinds_for("개발자", [("work", 0.9)], "개발자 중에")[0], ("jobIds", True))
        self.assertEqual(Q.kinds_for("백엔드 개발자", [("work", 0.9)], "백엔드 개발자 찾아줘"), [("roleIds", True)])
        self.assertEqual(Q.kinds_for("가나물산", [("clientIds", 0.9)], "가나물산 경험"),       # 헷갈리기 쉬운 종류는 뒤에
                         [("clientIds", True), ("skillIds", False), ("domainIds", False)])


class BuildQueryTest(unittest.TestCase):
    def test_conditions(self):
        q = run({"skillIds": ["자바"], "work": ["PM"], "clientIds": ["없는회사"]},
                "5월에 투입 가능한 자바 되는 PM 중 없는회사 경험자 10명", intent="available_staff")
        self.assertEqual((q["type"], q["intent"], q["limit"]), ("query", "available_staff", 10))
        self.assertEqual(q["filters"], {"skillIds": ["S001"], "memberSkillIds": ["MS001"], "roleIds": ["R01"],
                                        "availability": {"from": "2027-05", "to": "2027-05"}})
        status = {r["text"]: r["status"] for r in q["resolved"]}
        self.assertEqual(status, {"자바": "linked", "PM": "linked", "없는회사": "unresolved"})   # 확신 낮은 연결은 resolved에만

    def test_rules(self):
        q = run({}, "작년에 끝난 프로젝트에서 5년 차 이상 상위 5명")
        self.assertEqual(q["filters"], {"period": {"from": "2025-01", "to": "2025-12"}, "projectStatus": "ended",
                                        "minCareerYears": 5, "careerScope": "total"})
        self.assertEqual(q["limit"], 5)
        self.assertEqual(run({}, "다음 달 들어갈 사람")["intent"], "available_staff")   # 투입 시점 → 투입 가능 인력

    def test_people(self):
        q = run({"employeeName": ["홍길동"]}, "홍길동 연차 대비 어때?", intent="growth_check")
        self.assertEqual(q["target"], {"employeeName": "홍길동"})
        self.assertEqual(q["filters"], {})
        # 이름으로도 골랐지만 고객사로 확실히 연결되면 고객사 (고객사 경험 → 비슷한 경험)
        q = run({"employeeName": ["가나물산"], "clientIds": ["가나물산"]}, "가나물산에서 일해본 사람", conf={"employeeName": 0.95})
        self.assertEqual((q["target"], q["filters"], q["intent"]), ({}, {"clientIds": ["C01"]}, "similar_experience"))

    def test_marker(self):
        q = run({"domainIds": ["금융"]}, "금융 스킬셋 중 교육 급한 사람", intent="training_targets")
        self.assertEqual(q["filters"], {"skillsetIds": ["SS20"]})          # "○○ 스킬셋"은 스킬셋

    def test_similar_and_client_in_project(self):
        q = run({"clientIds": ["가나물산"]}, "가나물산 물류 구축이랑 비슷한 거 해본 사람", project="물류 구축", intent="similar_experience")
        self.assertEqual(q["target"], {"similarToProjectId": "P0001"})
        self.assertEqual(q["filters"], {})                                 # 프로젝트 이름 속 고객사는 조건 아님
        self.assertEqual({r["text"]: r["status"] for r in q["resolved"]}, {"가나물산": "excluded", "물류 구축": "linked"})

    def test_follow_and_pending(self):
        history = [{"role": "user", "text": "5월에 투입 가능한 PM"},
                   {"role": "assistant", "text": "찾았어요",
                    "query": {"intent": "available_staff", "filters": {"roleIds": ["R01"]}, "target": {}}}]
        q = run({"skillIds": ["자바"]}, "그중에 자바 되는 사람만", history, intent="available_staff")
        self.assertEqual(q["filters"], {"roleIds": ["R01"], "skillIds": ["S001"], "memberSkillIds": ["MS001"]})
        self.assertEqual(history[1]["query"]["filters"], {"roleIds": ["R01"]})   # 이전 query는 그대로

        pending = {"intent": None, "filters": {"skillIds": ["S001"]}, "target": {}, "clarify": "목적?", "clarifyCount": 1}
        q = run({}, "교육 대상 찾는 거야", pending=pending, intent="training_targets")
        self.assertEqual(q["intent"], "training_targets")
        self.assertEqual(q["filters"], {"skillIds": ["S001"], "memberSkillIds": ["MS001"]})


def respond(branch, question, picks=None, pending=None):
    """첫 Jev 요청의 분기 답을 branch로 고정하고 respond 실행. Jev 요청 수도 돌려준다."""
    with mock.patch.object(Q, "jev_call", side_effect=fake_jev(picks or {"skillIds": ["자바"]}, branch=branch)) as jev, \
            mock.patch.object(Q, "_judge", side_effect=fake_judge), mock.patch.object(Q, "project_span", return_value=None), \
            mock.patch.object(Q, "member_skill_ids", return_value={"S001": ["MS001"]}):
        out = Q.respond({"question": question, "askedAt": ASKED, "history": [], "pending": pending})
    return out, jev.call_count


class RespondTest(unittest.TestCase):
    def test_out_of_scope(self):
        out, calls = respond("OUT_OF_SCOPE", "자바 하는 사람 연봉 얼마야?")
        self.assertEqual(out, {"type": "notice", "reason": "OUT_OF_SCOPE"})
        self.assertEqual(calls, 1)                                       # 범위 밖은 첫 요청으로 끝

    def test_invalid_input(self):
        self.assertEqual(respond("QUERY", "   ")[0], {"type": "notice", "reason": "INVALID_INPUT"})
        self.assertEqual(respond("QUERY", "가" * 501)[0]["reason"], "INVALID_INPUT")

    def test_query(self):
        out, calls = respond("QUERY", "자바 교육 필요한 사람")
        self.assertEqual((out["type"], out["filters"]["skillIds"]), ("query", ["S001"]))
        self.assertEqual(calls, 2)                                       # 첫 요청 + 두 번째 조건 찾기

    def test_clarify_keeps_conditions(self):
        out, _ = respond("CLARIFY_PURPOSE", "자바 하는 사람?")
        self.assertEqual((out["type"], out["about"]), ("clarify", "purpose"))
        self.assertEqual(out["pending"]["filters"], {"skillIds": ["S001"], "memberSkillIds": ["MS001"]})
        self.assertEqual(out["pending"]["clarifyCount"], 1)
        self.assertTrue(out["options"])

    def test_too_many_clarify(self):
        pending = {"intent": None, "filters": {}, "target": {}, "clarify": "purpose", "clarifyCount": 2}
        self.assertEqual(respond("CLARIFY_PURPOSE", "글쎄", pending=pending)[0], {"type": "notice", "reason": "TOO_MANY_CLARIFY"})

    def test_temporary_error(self):
        with mock.patch.object(Q, "jev_call", side_effect=Q.JevError("down")):
            out = Q.respond({"question": "자바 하는 사람", "askedAt": ASKED})
        self.assertEqual(out, {"type": "notice", "reason": "TEMPORARY_ERROR"})


if __name__ == "__main__":
    unittest.main()
