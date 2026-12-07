"""비교 도구 (src/chatbot/compare.py). 서버·LLM 호출 없음

    python -m unittest tests.test_agent_compare
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "chatbot"))
import agent  # noqa: E402
import compare  # noqa: E402

NAMES = {"S001": "Java", "S002": "Python", "MS132": "Java", "MS160": "Java", "MS200": "Python",
         "SS01": "Application PM", "SS02": "Infra PM"}


def person(eid, career, ms=None, ss=None):
    return {"employeeId": eid, "careerYears": career, "memberSkills": ms or {}, "skillsets": ss or {}, "projects": []}


V014 = person("V014", 7, {"MS132": 3}, {"SS01": {"level": 3, "years": 4}})
PEERS = [person("V014", 7, {"MS132": 3}),                                   # 본인이 peers 에 섞여 와도 평균에서 뺌
         person("V020", 5, {"MS132": 1}, {"SS01": {"level": 2, "years": 3}}),
         person("V021", 9, {"MS132": 2}, {"SS02": {"level": 4, "years": 6}}),
         person("V022", 3, {"MS200": 2})]                                   # Java 없음 → 비교 집단 밖
JAVA = {"skillIds": ["S001"], "memberSkillIds": ["MS132", "MS160"], "skillsetIds": [], "names": ["Java"]}


def run(focus, me=V014, peers=PEERS):
    with mock.patch.object(agent, "names", return_value=NAMES):
        return compare.run({"focus": focus}, {"search_people": {"candidates": [me], "peers": peers}})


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

    def test_asked_skillset(self):
        out = run({"skillsetIds": ["SS01"]})
        self.assertEqual(out["basis"]["id"], "SS01")
        self.assertEqual(out["table"]["average"], {"level": 2, "years": 3})
        self.assertEqual(out["table"]["metrics"][1]["label"], "직무별 경력(년)")

    def test_no_focus_uses_longest_skillset(self):
        me = person("V014", 7, {}, {"SS01": {"level": 3, "years": 4}, "SS02": {"level": 2, "years": 5}})
        out = run({}, me=me)
        self.assertEqual(out["basis"]["id"], "SS02")
        self.assertEqual(out["table"]["people"][0]["values"], {"level": 2, "years": 5})

    def test_nobody_has_basis_gives_none_average(self):
        out = run({"skillsetIds": ["SS01"]}, peers=[])
        self.assertEqual(out["table"]["average"], {"level": None, "years": None})
        self.assertEqual(out["basis"]["peers"], 0)

    def test_no_basis_is_error_with_ask_options(self):
        me = person("V014", 7, {"MS200": 1, "MS132": 3})
        with mock.patch("query.member_skill_ids", return_value={"S001": ["MS132", "MS160"], "S002": ["MS200"], "MS132": None}):
            out = run({}, me=me)
        self.assertEqual(out["status"], "error")
        self.assertEqual(out["ask"]["options"], [{"label": "Java", "field": "skillIds", "standardId": "S001"},
                                          {"label": "Python", "field": "skillIds", "standardId": "S002"}])

    def test_missing_peers_is_error(self):
        with mock.patch.object(agent, "names", return_value=NAMES):
            out = compare.run({"focus": JAVA}, {"search_people": {"candidates": [V014]}})
        self.assertEqual(out["status"], "error")


class AgentCompareTest(unittest.TestCase):
    def ask(self, me, peers, filters):
        q = {"type": "query", "intent": "growth_check", "filters": filters, "target": {"employeeName": "V014"},
             "resolved": [], "expand": []}
        search = lambda args, prev: {"status": "ok", "candidates": [me], "peers": peers, "applied": args}
        with mock.patch.object(agent, "respond", return_value=q), mock.patch.object(agent, "names", return_value=NAMES), \
                mock.patch.dict(agent.TOOLS, {"search_people": search}):
            return agent.run({"question": "V014 Java 평균 대비", "askedAt": "2026-12-04"})

    def test_growth_branch_end_to_end(self):
        r = self.ask(V014, PEERS, {"skillIds": ["S001"]})                     # route 가 S001 → 보유기술 MS132·MS160 로 focus
        self.assertIsNone(r["problem"])
        self.assertEqual(r["results"]["compare_people"]["table"]["average"]["level"], 1.5)

    def test_no_basis_asks_without_retry(self):
        r = self.ask(person("V014", 7), PEERS, {})                            # 사용자가 골라야 함: 재실행 없이 멈춤 (이어서 실행은 #137)
        self.assertEqual(r["type"], "notice")
        self.assertEqual((r["problem"]["tool"], r["problem"]["kind"], r["repairs"]), ("compare_people", "ask", 0))
        self.assertNotIn("reason", r)

    def test_no_peers_is_missing_without_retry(self):
        r = self.ask(V014, None, {"skillIds": ["S001"]})
        self.assertEqual((r["problem"]["cause"], r["repairs"], r["reason"]), ("missing", 0, "NOT_FOUND"))

if __name__ == "__main__":
    unittest.main()
