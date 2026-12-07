"""비교 도구 (src/chatbot/compare.py). 서버·LLM 호출 없음: 비교 데이터는 backend 가짜 데이터(FAKE_CAPABILITIES)를 바꿔 끼운다

    python -m unittest tests.test_agent_compare
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "chatbot"))
import agent  # noqa: E402
import backend  # noqa: E402
import compare  # noqa: E402

NAMES = {"S001": "Java", "S002": "Python", "MS132": "Java", "MS160": "Java", "MS200": "Python",
         "SS01": "Application PM", "SS02": "Infra PM"}


def cap(career, ms=None, ss=None):
    return {"careerYears": career, "memberSkills": ms or {}, "skillsets": ss or {}}


V014 = cap(7, {"MS132": 3}, {"SS01": {"level": 3, "years": 4}})
DATA = {"V014": V014,
        "V020": cap(5, {"MS132": 1}, {"SS01": {"level": 2, "years": 3}}),
        "V021": cap(9, {"MS132": 2}, {"SS02": {"level": 4, "years": 6}}),
        "V022": cap(3, {"MS200": 2})}                                       # Java 없음 → 비교 집단 밖
JAVA = {"skillIds": ["S001"], "memberSkillIds": ["MS132", "MS160"], "skillsetIds": [], "names": ["Java"]}


def run(focus, me=V014, others=None):
    data = {**(DATA if others is None else others), "V014": me}
    with mock.patch.dict(backend.FAKE_CAPABILITIES, data, clear=True), mock.patch.object(agent, "names", return_value=NAMES):
        return compare.run({"focus": focus}, {"search_people": {"candidates": [{"employeeId": "V014", "projects": []}]}})


class CompareTest(unittest.TestCase):
    def test_v014_java_vs_average(self):
        out = run(JAVA)
        self.assertTrue(agent.SHAPE["table"](out["table"]))
        t = out["table"]
        self.assertEqual([m["label"] for m in t["metrics"]], ["Java 숙련도", "총 경력(년)"])
        self.assertEqual(t["people"], [{"employeeId": "V014", "values": {"level": 3, "years": 7}}])
        self.assertEqual(t["average"], {"level": 1.5, "years": 7})              # V020·V021 (본인·Java 없는 V022 빼고)
        self.assertEqual(out["basis"], {"type": "memberSkill", "id": "MS132", "name": "Java", "peers": 2})
        self.assertEqual([(p["employeeId"], p["self"]) for p in out["points"]], [("V014", True), ("V020", False), ("V021", False)])

    def test_member_skill_nobody_has_is_skipped(self):
        out = run({**JAVA, "memberSkillIds": ["MS999", "MS132"]})
        self.assertEqual(out["basis"]["id"], "MS132")

    def test_asked_skillset(self):
        out = run({"skillsetIds": ["SS01"]})
        self.assertEqual(out["basis"]["id"], "SS01")
        self.assertEqual(out["table"]["average"], {"level": 2, "years": 3})
        self.assertEqual(out["table"]["metrics"][1]["label"], "직무별 경력(년)")

    def test_no_focus_uses_longest_skillset(self):
        out = run({}, me=cap(7, {}, {"SS01": {"level": 3, "years": 4}, "SS02": {"level": 2, "years": 5}}))
        self.assertEqual(out["basis"]["id"], "SS02")
        self.assertEqual(out["table"]["people"][0]["values"], {"level": 2, "years": 5})
        self.assertEqual(out["table"]["average"], {"level": 4, "years": 6})     # V021

    def test_nobody_else_has_basis_gives_none_average(self):
        out = run({"skillsetIds": ["SS01"]}, others={})
        self.assertEqual(out["table"]["average"], {"level": None, "years": None})
        self.assertEqual(out["basis"]["peers"], 0)

    def test_no_basis_is_error_with_ask_options(self):
        with mock.patch("query.member_skill_ids", return_value={"S001": ["MS132", "MS160"], "S002": ["MS200"], "MS132": None}):
            out = run({}, me=cap(7, {"MS200": 1, "MS132": 3}))
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["ask"]["options"], [{"label": "Java", "field": "skillIds", "standardId": "S001"},
                                                 {"label": "Python", "field": "skillIds", "standardId": "S002"}])

    def test_no_target_is_error(self):
        self.assertEqual(compare.run({"focus": JAVA}, {"search_people": {"candidates": []}})["status"], "error")

    def test_backend_errors_keep_kind(self):
        """백엔드 오류 분류를 그대로 돌려준다 (재실행 여부는 #136)"""
        with mock.patch.dict(backend.FAKE_CAPABILITIES, {}, clear=True):
            out = compare.run({"focus": JAVA}, {"search_people": {"candidates": [{"employeeId": "V014"}]}})
        self.assertEqual((out["status"], out["kind"]), ("error", "missing"))
        with mock.patch.object(backend, "holders", side_effect=backend.BackendError("network", "시간 초과")):
            out = run(JAVA)
        self.assertEqual((out["status"], out["kind"]), ("error", "network"))


class AgentCompareTest(unittest.TestCase):
    def ask(self, me, filters):
        q = {"type": "query", "intent": "growth_check", "filters": filters, "target": {"employeeName": "V014"},
             "resolved": [], "expand": []}
        self.searched = []
        search = lambda args, prev: self.searched.append(args) or \
            {"status": "ok", "candidates": [{"employeeId": "V014", "projects": []}], "applied": args}
        with mock.patch.object(agent, "respond", return_value=q), mock.patch.object(agent, "names", return_value=NAMES), \
                mock.patch.dict(agent.TOOLS, {"search_people": search}), \
                mock.patch.dict(backend.FAKE_CAPABILITIES, {**DATA, "V014": me}, clear=True):
            return agent.run({"question": "V014 Java 평균 대비", "askedAt": "2026-12-04"})

    def test_growth_branch_end_to_end(self):
        """검색 결과에 비교 집단(peers) 없이 분기 ④가 비교표까지"""
        r = self.ask(V014, {"skillIds": ["S001"]})                           # route 가 S001 → 보유기술 MS132·MS160 로 focus
        self.assertIsNone(r["problem"])
        self.assertEqual(r["results"]["compare_people"]["table"]["average"]["level"], 1.5)
        self.assertEqual(self.searched[0], {"filters": {}, "target": {"employeeName": "V014"}})   # Java 는 검색 조건이 아님

    def test_no_basis_asks_without_retry(self):
        r = self.ask(cap(7), {})                                             # 사용자가 골라야 함: 재실행 없이 멈춤 (이어서 실행은 #137)
        self.assertEqual(r["type"], "notice")
        self.assertEqual((r["problem"]["tool"], r["problem"]["kind"], r["repairs"]), ("compare_people", "ask", 0))
        self.assertNotIn("reason", r)

    def test_target_not_in_backend_is_missing_without_retry(self):
        """백엔드에 대상 역량이 없음(missing) → 재실행 없이 NOT_FOUND 안내"""
        with mock.patch.object(backend, "capabilities", side_effect=backend.BackendError("missing", "구성원 없음")):
            r = self.ask(V014, {"skillIds": ["S001"]})
        self.assertEqual((r["problem"]["cause"], r["repairs"], r["reason"]), ("missing", 0, "NOT_FOUND"))


if __name__ == "__main__":
    unittest.main()
