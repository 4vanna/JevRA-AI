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

    def test_candidate_text_jobs(self):
        q = {"filters": {"jobIds": ["J05"]}, "target": {}}
        c = {"careerYears": 3, "availableFrom": "2027-01", "jobIds": ["J02", "J05"], "projects": []}
        head = rank.candidate_text(c, [], q).splitlines()[0]
        self.assertTrue(head.startswith(f"경력 3년 / 투입 가능 2027-01부터 / 직무 {rank.name('J05')}, {rank.name('J02')}"))   # 조건 직무 먼저
        old = rank.candidate_text({"jobId": "J05", "projects": []}, [], q).splitlines()[0]
        self.assertIn(f"직무 {rank.name('J05')}", old)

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


def C(eid):
    return {"employeeId": eid, "projects": []}


def fake(*scores):
    """후보 순번대로 GOOD 확률 (나머지는 PARTIAL)"""
    return {"answers": {f"c{i}": {"choice": "GOOD", "probabilities": {"GOOD": g, "PARTIAL": 1 - g}} for i, g in enumerate(scores)}}


class RankTest(unittest.TestCase):
    def rank(self, cands, query=JAVA_SK, **patch):
        with mock.patch.object(rank, "jev_call", **patch) as call:
            return rank.rank({"question": "q", "askedAt": ASKED, "query": query, "candidates": cands}), call

    def test_sort_and_ties(self):
        out, _ = self.rank([C("A"), C("B"), C("C")], return_value=fake(0.2, 0.9, 0.2))
        self.assertEqual(out["method"], "jev")
        self.assertEqual([r["employeeId"] for r in out["ranked"]], ["B", "A", "C"])       # 같으면 BE 순서
        self.assertEqual((out["ranked"][0]["fitScore"], out["ranked"][0]["fitLabel"]), (0.95, "GOOD"))
        self.assertEqual(out["ranked"][1]["fitLabel"], "PARTIAL")                          # GOOD 0.2 < PARTIAL 0.8

    def test_bad_and_over_limit(self):
        cands = [{"name": "x"}, C("A"), {"employeeId": "B", "projects": "P1"}] + [C(f"E{i}") for i in range(rank.MAX_JUDGED)]
        out, call = self.rank(cands, return_value=fake(*[0.5] * rank.MAX_JUDGED))
        self.assertEqual(len(call.call_args[0][1]), rank.MAX_JUDGED)                       # Jev에는 30명만
        ids = [r["employeeId"] for r in out["ranked"]]
        self.assertEqual(len(ids), len(cands))                                             # 하나도 안 뺌
        self.assertEqual(ids[rank.MAX_JUDGED:], [None, "B", f"E{rank.MAX_JUDGED - 1}"])    # 틀린 모양·31번째부터 BE 순서로 뒤에
        self.assertIsNone(out["ranked"][-1]["fitScore"])

    def test_fallback(self):
        out, _ = self.rank([C("A"), C("B")], side_effect=rank.JevError("down"))
        self.assertEqual((out["method"], [r["employeeId"] for r in out["ranked"]]), ("fallback", ["A", "B"]))
        out, call = self.rank([C("A"), C("B")], query={**JAVA_SK, "intent": "skill_distribution"})
        self.assertEqual(out["method"], "fallback")                                        # 대상 목적이 아니면 Jev 안 부름
        call.assert_not_called()

    def test_rule_without_competency(self):
        q = {"intent": "available_staff", "filters": {"availability": {"from": "2027-03", "to": "2027-03"}, "minCareerYears": 5}}
        cands = [{"employeeId": "late", "availableFrom": "2027-05", "careerYears": 10, "projects": []},     # 투입 못 함
                 {"employeeId": "nodate", "careerYears": 20, "projects": []},                              # 시점 모름
                 {"employeeId": "junior", "availableFrom": "2027-01", "careerYears": 3, "projects": []},    # 경력 부족
                 {"employeeId": "b", "availableFrom": "2027-02", "careerYears": 6, "projects": []},
                 {"employeeId": "a", "availableFrom": "2027-02", "careerYears": 8, "projects": []},
                 {"employeeId": "c", "availableFrom": "2026-12", "careerYears": 5, "projects": []},
                 {"name": "bad"}]
        out, call = self.rank(cands, query=q)
        call.assert_not_called()
        self.assertEqual(out["method"], "rule")
        self.assertEqual([r["employeeId"] for r in out["ranked"]], ["c", "a", "b", "junior", "late", "nodate", None])
        self.assertIsNone(out["ranked"][0]["fitScore"])

    def test_bad_request(self):
        for req in ({"question": "q", "askedAt": ASKED, "query": JAVA_SK}, {"question": "q", "askedAt": ASKED, "query": None, "candidates": []},
                    {"askedAt": ASKED, "query": JAVA_SK, "candidates": []}):
            with self.assertRaises(rank.BadRequest):
                rank.rank(req)


class MatchTest(unittest.TestCase):
    def match(self, c, filters, target=None):
        return rank.match({"projects": [], **c}, {"filters": filters, "target": target or {}}, ASKED)

    def test_skill_client_member_skill(self):
        c = {"memberSkillIds": ["MS160"], "projects": [P("P0001", skills=["S001"]), P("P0100", skills=["S002"])]}
        reasons, unmet = self.match(c, {"skillIds": ["S001", "S002", "S003"], "memberSkillIds": ["MS132", "MS160"], "clientIds": ["C01"]})
        self.assertEqual(reasons, [
            {"field": "skillIds", "standardId": "S001", "name": "Java", "projectIds": ["P0001"], "memberSkillIds": ["MS160"]},
            {"field": "skillIds", "standardId": "S002", "name": rank.name("S002"), "projectIds": ["P0100"]},
            {"field": "clientIds", "standardId": "C01", "name": "SK", "projectIds": ["P0001"]}])   # 같은 이름 보유기술은 기술 하나로
        self.assertEqual([(u["field"], u["standardId"]) for u in unmet], [("skillIds", "S003")])

    def test_sk_affiliate_is_unmet(self):
        _, unmet = self.match({"projects": [P("P0100", skills=["S001"])]}, {"clientIds": ["C01"]})   # SK이노베이션(C05)은 SK(C01)가 아님
        self.assertEqual(unmet, [{"field": "clientIds", "standardId": "C01", "name": "SK"}])

    def test_domain_any_of(self):
        dom = rank.project_links()[1]["P0001"][0]
        reasons, unmet = self.match({"projects": [P("P0001")]}, {"domainIds": [dom, "D99"]})
        self.assertEqual(([r["standardId"] for r in reasons], unmet), ([dom], []))        # 일반 표현은 하나만 맞아도
        _, unmet = self.match({"projects": []}, {"domainIds": [dom, "D99"]})
        self.assertEqual(len(unmet), 2)

    def test_own_fields_and_period(self):
        c = {"jobId": "J05", "skillsetIds": ["SS10"], "projects": [P("P0001", "2020-01", "2020-12", roles=["R05"])]}
        reasons, unmet = self.match(c, {"jobIds": ["J05"], "skillsetIds": ["SS01"], "roleIds": ["R05"],
                                        "period": {"from": "2024-01", "to": "2024-12"}})
        self.assertEqual([r["field"] for r in reasons], ["jobIds"])
        self.assertEqual([u["field"] for u in unmet], ["roleIds", "skillsetIds"])          # 기간 밖 프로젝트의 역할은 근거 아님

    def test_several_jobs(self):
        c = {"jobIds": ["J02", "J05"], "projects": []}
        reasons, unmet = self.match(c, {"jobIds": ["J05"]})
        self.assertEqual(([r["standardId"] for r in reasons], unmet), (["J05"], []))      # 첫 직무가 아니어도 충족
        _, unmet = self.match(c, {"jobIds": ["J01"]})
        self.assertEqual([u["standardId"] for u in unmet], ["J01"])
        _, unmet = self.match({"jobIds": [], "projects": []}, {"jobIds": ["J05"]})
        self.assertEqual([u["standardId"] for u in unmet], ["J05"])

    def test_old_job_id(self):
        self.assertEqual(rank.job_ids({"jobId": "J05"}), ["J05"])                         # 옛 서버도 받음
        self.assertEqual(rank.job_ids({"jobId": None}), [])
        self.assertEqual(rank.job_ids({"jobIds": ["J02", "J02", None, ""], "jobId": "J09"}), ["J02"])   # 목록이 기준

    def test_similar(self):
        clients, _ = rank.project_links()
        sibling = next(p for p, cs in clients.items() if p != "P0001" and cs == clients["P0001"])
        reasons, _ = self.match({"projects": [P(sibling)]}, {}, {"similarToProjectId": "P0001"})
        self.assertEqual((reasons[0]["basis"], reasons[0]["projectIds"]), ("client", [sibling]))
        reasons, _ = self.match({"projects": [P("P0001")]}, {}, {"similarToProjectId": "P0001"})
        self.assertEqual(reasons[0]["basis"], "same")
        _, unmet = self.match({"projects": []}, {}, {"similarToProjectId": "P0001"})
        self.assertEqual(unmet[0]["field"], "similarToProjectId")

    def test_career_availability(self):
        f = {"minCareerYears": 5, "availability": {"from": "2027-03", "to": "2027-03"}}
        self.assertEqual(self.match({"careerYears": 7, "availableFrom": "2027-03"}, f),
                         ([{"field": "minCareerYears", "value": 7}, {"field": "availability", "value": "2027-03"}], []))
        self.assertEqual(self.match({"careerYears": 3, "availableFrom": "2027-04"}, f)[1],
                         [{"field": "minCareerYears", "value": 3}, {"field": "availability", "value": "2027-04"}])
        self.assertEqual(self.match({}, f)[1], [{"field": "minCareerYears", "value": 5, "reason": "NO_DATA"},
                                                {"field": "availability", "reason": "NO_DATA"}])

    def test_filled_even_on_fallback(self):
        req = {"question": "q", "askedAt": ASKED, "query": JAVA_SK,
               "candidates": [{"employeeId": "A", "projects": [P("P0001", skills=["S001"])]}, {"employeeId": "B", "projects": []}]}
        with mock.patch.object(rank, "jev_call", side_effect=rank.JevError("down")):
            out = rank.rank(req)
        self.assertEqual(out["method"], "fallback")
        self.assertEqual([len(r["reasons"]) for r in out["ranked"]], [2, 0])                # 실패해도 규칙은 채움


if __name__ == "__main__":
    unittest.main()
