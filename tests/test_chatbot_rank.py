"""챗봇 후보 랭킹 (Jev는 가짜 답)

    python -m unittest tests/test_chatbot_rank.py
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "chatbot"))
import rank  # noqa: E402

ASKED = "2026-11-30"
JAVA_SK = {"intent": "employee_search", "filters": {"skillIds": ["S001"], "memberSkillIds": ["MS132"], "clientIds": ["C01"]}, "target": {}}


def P(pid, start="2024-01", end="2024-12", skills=(), roles=()):
    return {"projectId": pid, "roleIds": list(roles), "skillIds": list(skills), "start": start, "end": end}


class QuestionTest(unittest.TestCase):
    def test_state(self):
        req = {"question": "q", "askedAt": ASKED, "query": {"filters": {**JAVA_SK["filters"], "minCareerYears": 5,
                                                                        "availability": {"from": "2027-03", "to": "2027-03"}}}}
        self.assertEqual(rank.state_text(req), "사용자 질문: q / 기준일: 2026-11-30 / 조건: 기술 Java, 고객사 SK, 투입 가능 2027-03, 경력 5년 이상")

    def test_competency(self):
        self.assertTrue(rank.has_competency(JAVA_SK))
        self.assertTrue(rank.has_competency({"filters": {}, "target": {"similarToProjectId": "P0001"}}))
        self.assertFalse(rank.has_competency({"filters": {"availability": {"from": "2027-03", "to": "2027-03"}, "minCareerYears": 3}}))

    def test_evidence_filters_and_links(self):
        c = {"projects": [P("P0001", "2024-01", "2024-12"), P("P0002", "2025-06", None), P("P0003", "2020-01", "2020-06")]}
        q = {"filters": {"period": {"from": "2024-06", "to": "2025-12"}}}
        got = rank.evidence(c, q, ASKED)
        self.assertEqual([p["projectId"] for p in got], ["P0001", "P0002"])          # 기간이 겹치는 것만 (진행 중 포함)
        self.assertEqual(got[0]["clientIds"], ["C01"])                                # 고객사는 표준 목록에서
        ended = rank.evidence(c, {"filters": {"projectStatus": "ended"}}, ASKED)
        self.assertEqual([p["projectId"] for p in ended], ["P0001", "P0003"])        # 진행 중은 끝난 프로젝트 아님

    def test_candidate_text(self):
        many = [f"S{i:03d}" for i in range(100, 110)]
        c = {"careerYears": 9, "availableFrom": None, "memberSkillIds": ["MS132"],
             "projects": [P("P0200", end="2025-12"), P("P0001", end="2023-12", skills=many + ["S001"])]}
        text = rank.candidate_text(c, rank.evidence(c, JAVA_SK, ASKED), JAVA_SK)
        lines = text.splitlines()
        self.assertEqual(lines[0], "경력 9년 / 투입 가능 시점 정보 없음")
        self.assertTrue(lines[2].startswith("- SK 개발자 통합 플랫폼 구축 (고객사 SK"))   # 조건에 맞는 프로젝트가 최근 것보다 먼저
        self.assertIn("기술 Java, ", lines[2])                                          # 조건 기술은 앞에, 나머지는 5개 + 외 N개
        self.assertTrue(lines[2].endswith("외 5개"))

    def test_project_cap(self):
        c = {"projects": [P(f"P{i:04d}") for i in range(1, 12)]}
        text = rank.candidate_text(c, rank.evidence(c, JAVA_SK, ASKED), JAVA_SK)
        self.assertEqual(text.count("\n- "), rank.MAX_PROJECTS + 1)
        self.assertTrue(text.endswith("그 밖의 프로젝트 3개"))

    def test_judge(self):
        req = {"question": "q", "askedAt": ASKED, "query": JAVA_SK}
        answers = {"c0": {"choice": "GOOD", "probabilities": {"GOOD": 0.9, "PARTIAL": 0.1}}, "c1": {"choice": "POOR"}}
        with mock.patch.object(rank, "jev_call", return_value={"answers": answers}) as call:
            got = rank.judge(req, [{"projects": []}, {"projects": []}])
        self.assertEqual(got, {0: {"GOOD": 0.9, "PARTIAL": 0.1}, 1: {"POOR": 1.0}})   # 확률 없으면 고른 보기 1.0
        self.assertEqual(set(call.call_args[0][1]), {"c0", "c1"})
        self.assertEqual(call.call_args[0][1]["c0"]["criteria"], rank.FIT)


if __name__ == "__main__":
    unittest.main()
