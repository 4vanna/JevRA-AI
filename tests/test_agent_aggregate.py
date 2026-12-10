"""분포 집계 도구 (src/chatbot/aggregate.py). 서버·LLM 호출 없음

    python -m unittest tests.test_agent_aggregate
"""
import os
import unittest
from unittest import mock

from src.chatbot import agent
from src.chatbot.aggregate import run as aggregate_capabilities  # noqa: E402

NAMES = {"S001": "Java", "S002": "Python", "MS1": "Java", "R01": "PM", "R02": "개발자", "D01": "통신", "C01": "SK텔레콤",
         "P0001": "결제 고도화", "P0002": "물류 구축", "J05": "개발"}


def person(eid, projects, skills=(), jobs=()):
    return {"employeeId": eid, "careerYears": 5, "skills": [{"skillId": s} for s in skills], "jobIds": list(jobs),
            "projects": [{"projectId": pid, "roleIds": r, "skillIds": s, "domainIds": ["D01"], "clientIds": ["C01"],
                          "start": "2023-01", "end": end} for pid, r, s, end in projects]}


# 결제 고도화(P0001, 끝남)에 셋, 물류 구축(P0002, 진행 중)에 둘. V002 는 P0001 에 두 번 (같은 사람은 한 번만)
PEOPLE = [person("V000", [("P0001", ["R01"], ["S001"], "2024-06"), ("P0002", ["R02"], ["S002"], None)], skills=["MS1"], jobs=["J05"]),
          person("V001", [("P0001", ["R02"], ["S001", "S002"], "2024-06")], skills=["MS1", "S002"], jobs=["J05"]),
          person("V002", [("P0001", ["R02"], ["S001"], "2024-06"), ("P0001", ["R02"], ["S001"], "2024-06")]),
          person("V003", [("P0002", ["R02"], ["S002"], None)], skills=["S002"])]


GROUPS = {"S001": "프로그래밍 언어", "S002": "프로그래밍 언어", "MS1": "백엔드 개발_프로그래밍 언어", "C01": "SK그룹"}


def run(dims, filters=None, people=PEOPLE, asked_at=None):
    with mock.patch("src.chatbot.aggregate.names", return_value=NAMES), mock.patch.object(agent, "names", return_value=NAMES), mock.patch('src.chatbot.aggregate.groups', return_value=GROUPS):
        found = {"candidates": people, "applied": {"filters": filters or {}, "target": {}}}
        out = aggregate_capabilities({"dimensions": dims, **({"askedAt": asked_at} if asked_at else {})}, {"search_people": found})
    return out, {b["dimension"]: b for b in out["bars"]}


def counts(bar):
    return {r["id"]: r["count"] for r in bar["rows"]}


class AggregateTest(unittest.TestCase):
    def test_groups_from_standard(self):
        from src.chatbot import aggregate
        g = aggregate.groups()
        self.assertEqual(g["S001"], "프로그래밍 언어")                         # 실제 표준 목록: Java 의 종류
        self.assertNotIn("R01", g)                                            # 역할은 분류 없음

    def test_distribution_counts_held_skills_once_per_person(self):
        out, bars = run(["skill", "role"])
        self.assertTrue(agent.SHAPE["bars"](out["bars"]))
        self.assertEqual(counts(bars["skill"]), {"MS1": 2, "S002": 2})           # 보유 기술 (V002 는 없음)
        self.assertEqual(counts(bars["role"]), {"R02": 4, "R01": 1})             # 모든 프로젝트 기록, 사람마다 한 번
        self.assertEqual(bars["skill"]["total"], 4)
        self.assertEqual(bars["role"]["rows"][0], {"id": "R02", "name": "개발자", "count": 4, "group": None})   # 많은 순, 이름 붙임
        self.assertEqual(bars["skill"]["rows"][0]["group"], "백엔드 개발_프로그래밍 언어")   # 트리맵 묶음 = 표준 분류

    def test_project_review_counts_only_that_project_records(self):
        _, bars = run(["skill", "role"], {"projectIds": ["P0001"], "projectStatus": "ended"})
        self.assertEqual(counts(bars["skill"]), {"S001": 3, "S002": 1})          # 그 프로젝트에서 쓴 기술 (V000 의 S002 는 P0002)
        self.assertEqual({r["group"] for r in bars["skill"]["rows"]}, {"프로그래밍 언어"})
        self.assertEqual(counts(bars["role"]), {"R02": 2, "R01": 1})
        self.assertEqual(bars["skill"]["total"], 3)                             # P0001 에 없는 V003 은 빠짐

    def test_ended_status_drops_ongoing_records(self):
        _, bars = run(["project"], {"projectStatus": "ended"})
        self.assertEqual(counts(bars["project"]), {"P0001": 3})

    def test_ended_uses_question_date(self):
        """끝난 프로젝트는 질문 날짜 기준 (검색과 같은 규칙, #138): 2024-06 종료는 2024-06 기준으론 아직 진행 중"""
        _, bars = run(["project"], {"projectStatus": "ended"}, asked_at="2024-06-15")
        self.assertEqual(counts(bars["project"]), {})
        _, bars = run(["project"], {"projectStatus": "ongoing"}, asked_at="2024-06-15")
        self.assertEqual(counts(bars["project"]), {"P0001": 3, "P0002": 2})

    def test_only_asked_dimensions_and_unknown_dropped(self):
        out, bars = run(["domain", "client", "job", "nope", "domain"])
        self.assertEqual([b["dimension"] for b in out["bars"]], ["domain", "client", "job"])
        self.assertEqual(counts(bars["domain"]), {"D01": 4})
        self.assertEqual(bars["client"]["rows"][0]["group"], "SK그룹")
        self.assertEqual(counts(bars["job"]), {"J05": 2})

    def test_no_one_gives_empty_bars(self):
        out, bars = run(["skill"], people=[])
        self.assertEqual(out["status"], "ok")
        self.assertEqual(bars["skill"], {"dimension": "skill", "total": 0, "rows": []})

    def test_runs_inside_agent(self):
        q = {"type": "query", "intent": "project_review", "filters": {"projectIds": ["P0001"], "projectStatus": "ended"},
             "target": {}, "resolved": [], "expand": []}
        applied = {"filters": q["filters"], "target": {}}
        search = lambda args, prev: {"status": "ok", "candidates": PEOPLE, "applied": applied}
        with mock.patch.object(agent, "respond", return_value=q), mock.patch("src.chatbot.aggregate.names", return_value=NAMES), mock.patch.object(agent, "names", return_value=NAMES), \
                mock.patch.dict(agent.TOOLS, {"search_people": search}):
            r = agent.run({"question": "결제 고도화 끝난 프로젝트 점검", "askedAt": "2026-12-04"})
        self.assertIsNone(r["agent"]["problem"])
        bars = {b["dimension"]: b for b in r["agent"]["results"]["aggregate_capabilities"]["bars"]}
        self.assertEqual(list(bars), ["skill", "role"])                         # 점검 기본 펼칠 것
        self.assertEqual(counts(bars["skill"]), {"S001": 3, "S002": 1})
        d = r["distribution"]                                                 # BE Answer.distribution 모양 (#135)
        self.assertEqual((d["totalEmployees"], {x["id"]: x["count"] for x in d["skills"]}), (3, {"S001": 3, "S002": 1}))
        self.assertIn("roles", d)


if __name__ == "__main__":
    unittest.main()
