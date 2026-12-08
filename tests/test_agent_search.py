"""사람 찾기 도구 (src/chatbot/search.py). 네트워크·LLM 없이 준비된 사람별 상세로 검색 계약을 검사한다."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/chatbot"))
import agent  # noqa: E402
import search  # noqa: E402


def project(pid, skills, roles, **kw):
    return {"projectId": pid, "skillIds": skills, "roleIds": roles, "clientIds": ["C1"],
            "domainIds": ["D1"], "start": "2023-01", "end": "2024-12", **kw}


def people():
    return [
        {"employeeId": "V001", "name": "김가", "careerYears": 12, "skills": [{"skillId": "S1"}],
         "projects": [project("P1", ["S1"], ["AA"]), project("P2", ["S2"], ["TA"])]},
        {"employeeId": "V002", "name": "이가", "careerYears": 7, "skills": [],
         "projects": [project("P3", ["S1", "S2"], ["AA"])]},
        {"employeeId": "V003", "name": "박가", "careerYears": None, "skills": [], "projects": []},
    ]


def ids(result):
    return [p["employeeId"] for p in result["candidates"]]


class SearchTest(unittest.TestCase):
    def find(self, filters=None, target=None, data=None, **kw):
        return search.search({"filters": filters or {}, "target": target or {}}, people() if data is None else data, **kw)

    def test_detail_contract_and_no_mutation(self):
        args, data = {"filters": {"skillIds": ["S1"]}, "target": {}}, people()
        before = copy.deepcopy((args, data))
        result = search.search(args, data)
        self.assertEqual(ids(result), ["V001", "V002"])
        self.assertEqual(result["candidates"][0]["projects"], data[0]["projects"])
        self.assertEqual(result["applied"], args)
        self.assertIsNone(agent.check({"tool": "search_people", "args": args}, result))
        self.assertEqual((args, data), before)

    def test_all_skill_conditions_and_role_alternatives(self):
        self.assertEqual(len(self.find({"skillIds": ["S1", "S2"], "roleIds": ["AA", "DA"]})["candidates"]), 2)
        self.assertEqual(self.find({"skillIds": ["S1", "S9"]})["candidates"], [])

    def test_member_skills_come_from_skills_list(self):
        """질문 해석은 기술 조건에 같은 이름의 보유기술 ID 들을 붙인다 (S001 → MS132, MS160). 하나만 있어도 만족"""
        data = people()
        data[0]["skills"].append({"skillId": "MS160"})
        result = self.find({"skillIds": ["S1"], "memberSkillIds": ["MS132", "MS160"]}, data=data)
        self.assertEqual(ids(result), ["V001"])

    def test_unsupported_conditions_are_unapplied_not_error(self):
        """직무·스킬셋·자격증·직급·팀: 가짜 데이터로 못 거름 → 빼고 계속, applied 에서 빠지고 unapplied 로 (#138)"""
        args = {"filters": {"skillIds": ["S1"], "jobIds": ["J05"], "certificationIds": ["CT01"]}, "target": {}}
        result = search.search(args, people())
        self.assertEqual((result["status"], ids(result)), ("ok", ["V001", "V002"]))
        self.assertEqual(result["applied"]["filters"], {"skillIds": ["S1"]})
        self.assertEqual(result["unapplied"], [{"field": "jobIds", "reason": "UNSUPPORTED"}, {"field": "certificationIds", "reason": "UNSUPPORTED"}])
        self.assertIsNone(agent.check({"tool": "search_people", "args": args}, result))   # 못 거른 칸만 빠짐 → 정상

    def test_same_project_preserves_relation(self):
        self.assertEqual(ids(self.find({"skillIds": ["S1", "S2"], "sameProject": True})), ["V002"])
        data = people()
        data[0]["skills"].append({"skillId": "S9"})
        self.assertEqual(self.find({"skillIds": ["S9"], "sameProject": True}, data=data)["candidates"], [])

    def test_or_groups(self):
        self.assertEqual(len(self.find({"personSkills": [["S1", "S9"], ["S2"]]})["candidates"]), 2)

    def test_any_of_groups(self):
        """모호한 조건 = 묶음 안 하나라도. 묶음끼리·다른 조건과는 AND"""
        self.assertEqual(ids(self.find({"anyOf": [{"projectIds": ["P1", "P9"]}]})), ["V001"])
        self.assertEqual(ids(self.find({"anyOf": [{"projectIds": ["P9"], "domainIds": ["D1"]}]})), ["V001", "V002"])
        self.assertEqual(self.find({"skillIds": ["S9"], "anyOf": [{"projectIds": ["P1"]}]})["candidates"], [])
        self.assertEqual(self.find({"anyOf": [{"jobIds": ["J1"]}]})["status"], "error")

    def test_name_and_career(self):
        self.assertEqual(self.find(target={"employeeName": "V002"})["candidates"][0]["name"], "이가")
        self.assertEqual(ids(self.find({"minCareerYears": 10, "maxCareerYears": 15})), ["V001"])

    def test_short_term_support_only_searches_my_team(self):
        """목적별 최종 검색 조건: 단기 지원만 내 팀원(myTeam), 투입 가능은 전사 (#165)"""
        q = lambda intent: {"intent": intent, "filters": {"skillIds": ["S1"]}, "resolved": []}
        self.assertEqual(agent.search_filters(q("short_term_support")), {"skillIds": ["S1"], "myTeam": True})
        self.assertEqual(agent.search_filters(q("available_staff")), {"skillIds": ["S1"]})

    def test_eval_scores_short_term_and_staffing_differently(self):
        """검색 범위가 다르니 채점도 다르게: 단기 지원을 투입으로 읽으면 틀림 (eval/questions.py, #165)"""
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
        import questions
        self.assertFalse(questions.same_intent("short_term_support", "available_staff"))
        self.assertTrue(questions.same_intent("available_staff", "available_staff"))

    def test_career_min_inclusive_max_exclusive(self):
        """경력 하한은 이상, 상한은 미만 (질문 해석 max = 미만, 화면 "7년 미만", #165)"""
        data = [{**people()[0], "employeeId": f"V{i}", "careerYears": y} for i, y in enumerate((6.9, 7, 7.1))]
        self.assertEqual(ids(self.find({"maxCareerYears": 7}, data=data)), ["V0"])                 # 7년은 7년 미만에 없음
        self.assertEqual(ids(self.find({"minCareerYears": 7}, data=data)), ["V1", "V2"])           # 7년은 7년 이상에 있음
        self.assertEqual(self.find({"minCareerYears": 7, "maxCareerYears": 7}, data=data)["status"], "error")   # 빈 범위
        self.assertEqual(self.find(target={"employeeName": "없는사람"})["status"], "ok")
        self.assertEqual(self.find(target={"employeeName": "없는사람"})["candidates"], [])

    def test_similar_project_and_unknown_reference(self):
        self.assertEqual(len(self.find(target={"similarToProjectId": "P1"})["candidates"]), 2)
        out = self.find(target={"similarToProjectId": "unknown"})                 # 기준 프로젝트 못 찾음 → 되묻기 (기타만)
        self.assertEqual((out["status"], out["ask"]["about"], out["ask"]["options"]), ("ask", "project", []))

    def test_same_name_asks_which_person(self):
        """동명이인: 보기 = 사람 (고르면 에이전트가 그 사번으로 다시 검색, #137)"""
        data = people()
        data[1]["name"] = "김가"
        out = self.find(target={"employeeName": "김가"}, data=data)
        self.assertEqual(out["status"], "ask")
        self.assertEqual(out["ask"]["options"], [{"label": "김가 (V001)", "employeeId": "V001"},
                                                 {"label": "김가 (V002)", "employeeId": "V002"}])
        self.assertEqual(self.find(target={"employeeName": "V002"}, data=data)["status"], "ok")   # 사번은 한 명

    def test_scope_is_not_an_argument(self):
        """범위는 BE 권한이 정한다 (#147): scope 는 받지 않고, 받은 사람 전원을 대상으로"""
        self.assertEqual(search.search({"scope": "my_team", "filters": {}}, people())["status"], "error")
        self.assertEqual(len(self.find()["candidates"]), 3)

    def test_availability_unknown_and_overlap(self):
        self.assertEqual(self.find({"availability": {"from": "2024-12", "to": "2025-01"}})["candidates"], [])
        r = self.find({"availability": {"from": "2025-01", "to": "2025-02"}})
        self.assertEqual(len(r["candidates"]), 2)
        self.assertTrue(r["notes"])

    def test_my_team_is_unapplied_in_fake_data(self):
        """가짜 데이터에는 팀이 없어 내 팀 조건은 빼고 알림 (실제 BE 는 토큰으로 거름)"""
        out = self.find({"myTeam": True})
        self.assertEqual((len(out["candidates"]), out["unapplied"]), (3, [{"field": "myTeam", "reason": "UNSUPPORTED"}]))
        self.assertEqual(self.find({"myTeam": False})["status"], "error")

    def test_asked_at_from_args_is_the_reference_date(self):
        """기준일은 질문 날짜(args.askedAt). 데이터 쪽 askedAt 보다 우선 (#138)"""
        ended = {"filters": {"projectStatus": "ended"}, "target": {}}
        self.assertEqual(len(search.search({**ended, "askedAt": "2025-01-01"}, people(), asked_at="2024-12-01")["candidates"]), 2)
        self.assertEqual(search.search({**ended, "askedAt": "2024-12-01"}, people())["candidates"], [])
        self.assertEqual(search.search({**ended, "askedAt": "2025-13-01"}, people())["status"], "error")

    def test_period_and_status(self):
        self.assertEqual(len(self.find({"projectStatus": "ended"}, asked_at="2025-01-01")["candidates"]), 2)
        self.assertEqual(self.find({"projectStatus": "ended"}, asked_at="2024-12-01")["candidates"], [])
        self.assertEqual(self.find({"period": {"from": "2022-01", "to": "2022-12"}})["candidates"], [])

    def test_open_end_project_is_ongoing(self):
        """종료일 없는 프로젝트 = 진행 중: 진행 중 검색에 잡히고, 이후 기간에도 투입 중으로 본다"""
        data = people()
        data[1]["projects"].append(project("P4", ["S3"], ["AA"], start="2026-06", end=None))
        self.assertEqual(ids(self.find({"projectStatus": "ongoing"}, data=data, asked_at="2026-12-04")), ["V002"])
        self.assertEqual(ids(self.find({"period": {"from": "2027-01", "to": "2027-03"}}, data=data)), ["V002"])
        self.assertEqual(ids(self.find({"availability": {"from": "2027-01", "to": "2027-01"}}, data=data)), ["V001"])

    def test_invalid_conditions_fail_instead_of_relaxing(self):
        for filters in ({"unknown": 1}, {"skillIds": "S1"}, {"minCareerYears": True},
                        {"maxCareerYears": float("nan")}, {"personSkills": [[]]},
                        {"availability": {"from": "2025-13", "to": "2026-01"}}, {"careerScope": "job"}):
            with self.subTest(filters=filters):
                self.assertEqual(self.find(filters)["status"], "error")

    def test_configured_run_and_no_default_dataset(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(search.run({}, {})["status"], "error")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "people.json"
            path.write_text(json.dumps({"candidates": people()}))
            with patch.dict(os.environ, {"JEVRA_PEOPLE_PATH": str(path)}):
                self.assertEqual(len(search.run({"filters": {}}, {})["candidates"]), 3)
            path.write_text("[]")
            with patch.dict(os.environ, {"JEVRA_PEOPLE_PATH": str(path)}):
                self.assertEqual(search.run({"filters": {}}, {})["status"], "error")

    def test_agent_executes_registered_search_and_skips_after_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "people.json"
            path.write_text(json.dumps({"candidates": people()}))
            query = {"type": "query", "intent": "employee_search", "filters": {"skillIds": ["S404"]}, "target": {}}
            with patch.dict(os.environ, {"JEVRA_PEOPLE_PATH": str(path)}), \
                    patch.object(agent, "respond", return_value=query):
                result = agent.run({"question": "없는 기술 경험자"})
            self.assertEqual(result["type"], "answer")
            self.assertEqual(result["agent"]["repairs"], 0)
            self.assertEqual(result["agent"]["steps"][1]["status"], "skipped")

    def test_agent_continues_and_tells_unapplied(self):
        """직무·자격증 조건: 질문 전체가 실패하지 않고, 빼고 검색한 뒤 답변에 '반영하지 못했어요' (#138)"""
        q = {"type": "query", "intent": "skill_distribution", "target": {}, "expand": ["skill"],
             "filters": {"skillIds": ["S1"], "jobIds": ["J05"], "certificationIds": ["CT01"]},
             "resolved": [{"text": "Java", "field": "skillIds", "standardIds": ["S1"], "status": "linked"},
                          {"text": "개발자", "field": "jobIds", "standardIds": ["J05"], "status": "linked"},
                          {"text": "정보처리기사", "field": "certificationIds", "standardIds": ["CT01"], "status": "linked"}]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "people.json"
            path.write_text(json.dumps({"candidates": people()}))
            with patch.dict(os.environ, {"JEVRA_PEOPLE_PATH": str(path)}), patch.object(agent, "respond", return_value=q):
                r = agent.run({"question": "정보처리기사 있는 Java 개발자 기술 분포", "askedAt": "2026-12-04"})
        self.assertEqual((r["type"], r["agent"]["problem"]), ("answer", None))
        self.assertEqual(r["message"], "조건에 맞는 2명을 찾았어요. 개발자, 정보처리기사 조건은 반영하지 못했어요.")
        self.assertEqual([u["field"] for u in r["unapplied"]], ["jobIds", "certificationIds"])

    def test_unresolved_condition_is_told_too(self):
        """질문 해석이 표준을 못 찾은 조건(unresolved)도 답변에 '반영하지 못했어요' (조용히 빠지지 않게)"""
        q = {"type": "query", "intent": "skill_distribution", "target": {}, "expand": ["skill"], "filters": {"skillIds": ["S1"]},
             "resolved": [{"text": "Java", "field": "skillIds", "standardIds": ["S1"], "status": "linked"},
                          {"text": "정보처리기사 자격증", "field": "skillIds", "standardIds": [], "status": "unresolved"}]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "people.json"
            path.write_text(json.dumps({"candidates": people()}))
            with patch.dict(os.environ, {"JEVRA_PEOPLE_PATH": str(path)}), patch.object(agent, "respond", return_value=q):
                r = agent.run({"question": "정보처리기사 자격증 있는 Java 기술 분포", "askedAt": "2026-12-04"})
        self.assertEqual(r["message"], "조건에 맞는 2명을 찾았어요. 정보처리기사 자격증 조건은 반영하지 못했어요.")

    def test_duplicate_ids_fail(self):
        self.assertEqual(search.search({}, [people()[0]] * 2)["status"], "error")
        self.assertEqual(search.search({}, [{"projects": []}])["status"], "error")

    def test_malformed_person_is_excluded_not_whole_search(self):
        """한 사람 데이터가 잘못돼도 나머지는 검색하고, 뺀 인원을 알린다"""
        for broken in ({"employeeId": "V9", "projects": None},
                       {"employeeId": "V9", "projects": [project("P1", [], [], start="2025-01", end="2024-01")]},
                       {"employeeId": "V9", "projects": [project("P1", [], [], start="2025.01")]}):
            with self.subTest(broken=broken):
                result = search.search({}, people() + [broken])
                self.assertEqual((result["status"], len(result["candidates"])), ("ok", 3))
                self.assertIn("1명", result["notes"][-1])


if __name__ == "__main__":
    unittest.main()
