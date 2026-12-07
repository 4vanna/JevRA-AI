"""에이전트 흐름 (src/chatbot/agent.py). LLM·Jev·서버 호출 없음: 질문 해석과 도구를 가짜로 바꿔 끼운다.

    cd ai && python -m unittest tests.test_agent
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "chatbot"))
import agent  # noqa: E402

QUERY = {"type": "query", "intent": "employee_search", "filters": {"skillIds": ["S001"], "memberSkillIds": ["MS1"]}, "target": {},
         "resolved": [{"text": "Java", "field": "skillIds", "standardIds": ["S001"], "status": "linked"}], "limit": 20, "expand": []}


def query(**kw):
    return {**QUERY, "filters": dict(QUERY["filters"]), "resolved": [dict(r) for r in QUERY["resolved"]], **kw}


def person(eid):
    """사람 찾기 결과 한 명 (서버 사람별 상세 모양)"""
    return {"employeeId": eid, "careerYears": 12, "skills": [{"skillId": "MS1"}],
            "projects": [{"projectId": "P0001", "roleIds": ["R01"], "skillIds": ["S001"], "start": "2024-01", "end": None}]}


# 도구별 결과 예시 = agent.py "결과 모양". 도구 담당자는 이 모양으로 돌려주면 된다
EXAMPLE = {
    "evaluate_candidates": {"ranked": {
        "conditions": [{"key": "c0", "label": "Java"}, {"key": "c1", "label": "결제 시스템 설계 경험"}],
        "rows": [{"employeeId": "V000", "rank": 1, "recommended": True, "scores": {"c0": 0.92, "c1": 0.71}},
                 {"employeeId": "V001", "rank": 2, "recommended": True, "scores": {"c0": 0.80, "c1": None}}],   # None = 판정 실패
        "axes": ["c0", "c1"]}},
    "get_career_evidence": {"evidence": [
        {"employeeId": "V000", "markdown": "# V000 경력 기술서 ...",
         "nodes": [{"type": "domain", "id": "D01", "name": "통신", "source": "graph"}]}]},
    "aggregate_capabilities": {"bars": [
        {"dimension": "skill", "total": 2, "rows": [{"id": "S001", "name": "Java", "count": 2}]}]},
    "compare_people": {"table": {
        "metrics": [{"key": "java_projects", "label": "Java 프로젝트 수"}],
        "people": [{"employeeId": "V014", "values": {"java_projects": 5}}], "average": {"java_projects": 3.2}}},
}


class Tools:
    """가짜 도구. calls: 부른 순서. fail: {도구: 실패할 횟수}, kind: 실패 원인. found: 검색 결과 사람 수.
    applied: 검색이 돌려줄 applied (기본은 args 그대로)"""
    def __init__(self, found=2, fail=None, applied=None, kind="network"):
        self.calls, self.fail, self.found, self.applied, self.kind = [], dict(fail or {}), found, applied, kind
        self.table = {t: self.make(t) for t in agent.TOOLS}

    def make(self, name):
        def tool(args, prev):
            self.calls.append(name)
            if self.fail.get(name):
                self.fail[name] -= 1
                return {"status": "error", "kind": self.kind, "error": "가짜 실패"}
            if name == "search_people":
                return {"status": "ok", "candidates": [person(f"V{i:03d}") for i in range(self.found)],
                        "applied": self.applied if self.applied is not None else args}
            assert "search_people" in prev, "앞 단계 결과가 넘어와야 한다"
            return {"status": "ok", **EXAMPLE[name]}
        return tool


def run(q, tools):
    with mock.patch.object(agent, "respond", return_value=q), mock.patch.dict(agent.TOOLS, tools.table):
        return agent.run({"question": "Java 개발자 찾아줘", "askedAt": "2026-12-04"})


class PlanTest(unittest.TestCase):
    def test_branch_order_follows_flowchart(self):
        cases = {"employee_search": ["search_people", "evaluate_candidates", "get_career_evidence"],
                 "skill_distribution": ["search_people", "aggregate_capabilities"],
                 "growth_check": ["search_people", "compare_people"]}
        for intent, order in cases.items():
            q = query(intent=intent)
            self.assertEqual([s["tool"] for s in agent.plan_steps(q, agent.route(q, ""))], order, intent)
        q = query(intent="similar_experience", target={"similarToProjectId": "P001"})
        r = agent.route(q, "")
        self.assertEqual(r["branch"], "similar")
        self.assertEqual(agent.plan_steps(q, r)[0]["args"]["target"], {"similarToProjectId": "P001"})

    def test_similar_without_reference_project_is_people_search(self):
        self.assertEqual(agent.route(query(intent="similar_experience"), "")["branch"], "people")

    def test_vague_condition_searches_any_of_its_ids(self):
        """「결제 시스템 설계」→ 관련 프로젝트 여럿: 검색은 그중 하나라도 (전부 요구하면 0명)"""
        pay = {"text": "결제 시스템 설계", "field": "projectIds", "standardIds": ["P1", "P2"], "status": "linked", "vague": True}
        pay_d = {**pay, "field": "domainIds", "standardIds": ["D1"]}
        exact = {"text": "P2 사업", "field": "projectIds", "standardIds": ["P2"], "status": "linked"}
        q = query(filters={"skillIds": ["S001"], "projectIds": ["P1", "P2"], "domainIds": ["D1"]},
                  resolved=[*QUERY["resolved"], pay, pay_d, exact])
        f = agent.plan_steps(q, agent.route(q, ""))[0]["args"]["filters"]
        self.assertEqual(f, {"skillIds": ["S001"], "projectIds": ["P2"], "anyOf": [{"projectIds": ["P1", "P2"], "domainIds": ["D1"]}]})
        self.assertEqual(q["filters"]["projectIds"], ["P1", "P2"])                                 # 해석 결과는 그대로


class FlowTest(unittest.TestCase):
    def test_every_branch_runs_to_the_end(self):
        """분기 ①~④ (플로우차트 v7 ③): 도구 순서대로 끝까지, 검색 조건이 그대로 도구에 들어감"""
        cases = [  # 분기, 해석 결과, 부른 도구, 보여줄 것
            ("people", query(intent="available_staff", filters={"skillIds": ["S001"], "availability": {"from": "2027-01", "to": "2027-01"}}),
             ["search_people", "evaluate_candidates", "get_career_evidence"], "graph"),
            ("similar", query(intent="similar_experience", target={"similarToProjectId": "P0001"}),
             ["search_people", "evaluate_candidates", "get_career_evidence"], "graph"),
            ("aggregate", query(intent="skill_distribution", filters={"domainIds": ["D01"]}),
             ["search_people", "aggregate_capabilities"], "aggregate"),
            ("growth", query(intent="growth_check", target={"employeeName": "V014"}),
             ["search_people", "compare_people"], "average"),
        ]
        for branch, q, tools, view in cases:
            with self.subTest(branch=branch):
                t = Tools()
                r = run(q, t)
                self.assertEqual((r["type"], r["branch"], r["view"], r["agent"]["repairs"]), ("answer", branch, view, 0))
                self.assertEqual(t.calls, tools)
                self.assertEqual(list(r["agent"]["results"]), tools)                     # 모든 단계 결과가 답변에
                self.assertEqual(r["agent"]["results"]["search_people"]["applied"]["target"], q["target"])

    def test_normal_run(self):
        t = Tools()
        r = run(query(), t)
        self.assertEqual(r["type"], "answer")
        self.assertEqual(t.calls, ["search_people", "evaluate_candidates", "get_career_evidence"])
        self.assertIn("2명", r["message"])
        self.assertEqual(r["agent"]["repairs"], 0)
        self.assertNotIn("memberSkillIds", r["query"]["filters"])

    def test_zero_people_is_normal_no_retry(self):
        t = Tools(found=0)
        r = run(query(), t)
        self.assertEqual(r["type"], "answer")
        self.assertEqual(t.calls, ["search_people"])             # 다시 검색하지 않고 뒤 단계도 안 부름
        self.assertEqual([s["status"] for s in r["agent"]["steps"]], ["ok", "skipped", "skipped"])
        self.assertEqual(r["agent"]["repairs"], 0)
        self.assertIn("없어요", r["message"])

    def test_network_failure_reruns_only_from_there(self):
        t = Tools(fail={"evaluate_candidates": 1})
        r = run(query(), t)
        self.assertEqual(r["type"], "answer")
        self.assertEqual(r["agent"]["repairs"], 1)
        self.assertEqual(t.calls, ["search_people", "evaluate_candidates", "evaluate_candidates", "get_career_evidence"])

    def test_gives_up_after_max_repairs(self):
        t = Tools(fail={"evaluate_candidates": 99})
        r = run(query(), t)
        self.assertEqual(r["type"], "notice")
        self.assertEqual(r["agent"]["repairs"], agent.MAX_REPAIR)
        self.assertEqual(t.calls.count("evaluate_candidates"), agent.MAX_REPAIR + 1)
        self.assertEqual((r["agent"]["problem"]["kind"], r["agent"]["problem"]["cause"], r["reason"]), ("error", "network", "TEMPORARY_ERROR"))
        self.assertIn("search_people", r["agent"]["results"])                 # 완료된 결과는 남긴다

    def test_same_error_is_not_retried(self):
        """다시 해도 같은 오류(입력 오류·미지원 조건·데이터 없음·버그)는 재실행 0번, 원인별 reason 으로 바로 안내"""
        cases = {"request": "INVALID_INPUT", "invalid_args": "INVALID_INPUT", "missing": "NOT_FOUND", "bug": "TEMPORARY_ERROR",
                 None: "TEMPORARY_ERROR"}                                                # 원인 없는 오류는 bug 로 본다
        for kind, reason in cases.items():
            with self.subTest(kind=kind):
                t = Tools(fail={"evaluate_candidates": 99}, kind=kind)
                r = run(query(), t)
                self.assertEqual(t.calls, ["search_people", "evaluate_candidates"])
                self.assertEqual((r["type"], r["agent"]["repairs"], r["agent"]["problem"]["cause"], r["reason"]),
                                 ("notice", 0, kind or "bug", reason))
                self.assertIn("search_people", r["agent"]["results"])

    def test_exception_is_split_into_network_and_bug(self):
        """도구 예외: 통신 오류(OSError·JevError·BackendError)는 network 로 재실행, 그 밖은 bug 로 로그만 남기고 재실행 안 함"""
        for exc, kind, calls in [(TimeoutError("시간 초과"), "network", agent.MAX_REPAIR + 1),
                                 (agent.judge.JevError("Jev 연결 실패"), "network", agent.MAX_REPAIR + 1),
                                 (agent.backend.BackendError("missing", "없음"), "missing", 1),
                                 (KeyError("ranked"), "bug", 1)]:
            with self.subTest(kind=kind, exc=type(exc).__name__):
                t = Tools()
                def boom(args, prev, exc=exc):
                    t.calls.append("evaluate_candidates")
                    raise exc
                t.table["evaluate_candidates"] = boom
                with self.assertLogs(agent.log, "WARNING"):
                    r = run(query(), t)
                self.assertEqual((t.calls.count("evaluate_candidates"), r["agent"]["problem"]["cause"]), (calls, kind))

    def test_not_retryable_tool_is_not_retried(self):
        t = Tools(fail={"aggregate_capabilities": 1})                                   # 명세 retryable=False
        r = run(query(intent="skill_distribution"), t)
        self.assertEqual((t.calls.count("aggregate_capabilities"), r["agent"]["repairs"], r["reason"]), (1, 0, "TEMPORARY_ERROR"))

    def test_search_that_drops_a_condition_is_mismatch(self):
        t = Tools(applied={"filters": {}, "target": {}})
        r = run(query(), t)
        self.assertEqual((r["agent"]["problem"]["kind"], r["agent"]["problem"]["cause"]), ("mismatch", "bug"))
        self.assertEqual(t.calls.count("search_people"), 1)                   # 같은 인자로 다시 해도 같다

    def test_missing_required_output(self):
        t = Tools()
        t.table["aggregate_capabilities"] = lambda args, prev: {"status": "ok"}
        r = run(query(intent="skill_distribution"), t)
        self.assertEqual(r["agent"]["problem"]["kind"], "missing")

    def test_wrong_shape_is_missing(self):
        """필수 칸이 있어도 모양이 틀리면 결과 누락 (뒤 도구·화면이 읽을 수 없음)"""
        ranked = EXAMPLE["evaluate_candidates"]["ranked"]
        wrong = {"search_people": {"candidates": [{"id": "V000"}]},                                    # employeeId 없음
                 "evaluate_candidates": {"ranked": {**ranked, "axes": ["c0", "c1", "c2"]}},             # 축 3개
                 "get_career_evidence": {"evidence": [{"employeeId": "V000", "markdown": "", "nodes": [{"id": "D01"}]}]}}
        for tool, out in wrong.items():
            with self.subTest(tool=tool):
                t = Tools()
                if tool == "search_people":
                    t.table[tool] = lambda args, prev, out=out: {"status": "ok", "applied": args, **out}
                else:
                    t.table[tool] = lambda args, prev, out=out: {"status": "ok", **out}
                r = run(query(), t)
                self.assertEqual((r["type"], r["agent"]["problem"]["tool"], r["agent"]["problem"]["kind"]), ("notice", tool, "missing"))

    def test_ranked_rules(self):
        ranked = EXAMPLE["evaluate_candidates"]["ranked"]
        ok = agent.SHAPE["ranked"]
        self.assertTrue(ok(ranked))
        self.assertTrue(ok({**ranked, "axes": []}))                                                  # 축 0개 = 산점도 없음
        bad_score = {**ranked, "rows": [{**ranked["rows"][0], "scores": {"c0": 1.5}}]}               # 확률 범위 밖
        unknown = {**ranked, "rows": [{**ranked["rows"][0], "scores": {"c9": 0.5}}]}                 # 없는 조건
        too_many = {**ranked, "rows": [{**ranked["rows"][0], "employeeId": f"V{i}"} for i in range(agent.TOP + 1)]}
        for bad in (bad_score, unknown, too_many):
            self.assertFalse(ok(bad))

    def test_clarify_passes_through_without_tools(self):
        t = Tools()
        ask = {"type": "clarify", "about": "time", "question": "언제?", "options": []}
        self.assertEqual(run(ask, t), ask)
        self.assertEqual(t.calls, [])


if __name__ == "__main__":
    unittest.main()
