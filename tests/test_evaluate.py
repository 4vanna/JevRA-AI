"""항목별 평가 도구 (src/chatbot/evaluate.py). Jev 없이: 후보 근거 글의 "경력 N년"으로 사람을 구분해 정해 둔 점수를 돌려준다.

    cd ai && python -m unittest tests.test_evaluate
"""
import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "chatbot"))
import agent  # noqa: E402
import evaluate  # noqa: E402

JAVA = {"text": "Java", "field": "skillIds", "standardIds": ["S001"], "status": "linked"}
PAY = {"text": "결제 시스템 설계", "field": "projectIds", "standardIds": ["P0001", "P0002"], "status": "linked", "vague": True}
CLOUD = {"text": "AWS", "field": "skillIds", "standardIds": ["S002"], "status": "linked"}
DEV = {"text": "개발자", "field": "jobIds", "standardIds": ["J05"], "status": "linked"}


def query(*resolved):
    return {"type": "query", "intent": "employee_search", "filters": {}, "target": {}, "resolved": list(resolved)}


def people(n):
    """검색 결과 n명. 경력 연수(10, 11, …)로 가짜 Jev 가 사람을 구분한다"""
    return [{"employeeId": f"V{i:03d}", "careerYears": 10 + i, "skills": [],
             "projects": [{"projectId": "P0001", "roleIds": [], "skillIds": ["S001"], "start": "2024-01", "end": "2024-12"}]}
            for i in range(n)]


class FakeJev:
    """table: [사람 순번] → [조건별 Noul 값]. None 이면 그 사람 요청 실패. flaky: 처음 한 번만 실패할 사람 순번"""
    def __init__(self, table, flaky=()):
        self.table, self.calls, self.flaky = table, 0, set(flaky)

    def __call__(self, name, state, questions, retries):
        self.calls += 1
        i = int(re.search(r"경력 (\d+)년", state)[1]) - 10
        if self.table[i] is None or i in self.flaky:
            self.flaky.discard(i)
            raise evaluate.judge.JevError("Jev 실패")
        if self.table[i] == "bug":
            raise KeyError("코드 버그")
        assert all(q["type"] == "noul" for q in questions.values())
        return {"answers": {f"n{k}": {"type": "noul", "noul": v} for k, v in enumerate(self.table[i])}}


def run(q, n, table, flaky=()):
    jev = FakeJev(table, flaky)
    with mock.patch.object(evaluate.judge, "_cached", jev):
        out = evaluate.run({"query": q, "askedAt": "2026-12-04"}, {"search_people": {"candidates": people(n)}})
    return out, jev


class EvaluateTest(unittest.TestCase):
    def test_two_axes_rank_by_distance_to_full_fit(self):
        table = [[0.9, 0.9], [0.2, 0.8], [0.8, 0.1], [0.5, 0.5], [0.1, 0.2]]
        out, jev = run(query(JAVA, PAY), 5, table)
        r = out["ranked"]
        self.assertEqual((out["status"], r["axes"], jev.calls), ("ok", ["c0", "c1"], 5))          # 후보 1명당 Jev 1번
        self.assertEqual([x["employeeId"] for x in r["rows"]][:2], ["V000", "V003"])               # (1,1)에 가까운 순
        self.assertEqual([c["label"] for c in r["conditions"]], ["Java", "결제 시스템 설계"])
        self.assertEqual([(c["field"], c["ids"]) for c in r["conditions"]], [("skillIds", ["S001"]), ("projectIds", ["P0001", "P0002"])])
        self.assertTrue(agent.SHAPE["ranked"](r))

    def test_job_word_is_not_a_condition_and_one_condition_means_no_scatter(self):
        """"자바 개발자 찾아줘": 개발자는 조건이 아님 → 조건 1개 → 축 최대 1개 (산점도 없음)"""
        out, _ = run(query(JAVA, DEV), 5, [[v] for v in (0.9, 0.3, 0.7, 0.1, 0.5)])
        r = out["ranked"]
        self.assertEqual(len(r["conditions"]), 1)
        self.assertEqual(r["axes"], ["c0"])
        self.assertEqual([x["employeeId"] for x in r["rows"]], ["V000", "V002", "V004", "V001", "V003"])   # 그 조건 점수 순

    def test_flat_scores_give_no_axis_and_keep_search_order(self):
        out, _ = run(query(JAVA, PAY), 5, [[0.9, 0.8]] * 5)                                         # 다 비슷 = 노이즈 수준
        r = out["ranked"]
        self.assertEqual(r["axes"], [])
        self.assertEqual([x["employeeId"] for x in r["rows"]], [f"V{i:03d}" for i in range(5)])
        self.assertEqual([x["rank"] for x in r["rows"]], [1, 2, 3, 4, 5])

    def test_second_axis_skips_one_that_moves_with_the_first(self):
        base = [0.9, 0.7, 0.5, 0.3, 0.1]
        table = [[v, round(v * 0.95, 3), w] for v, w in zip(base, (0.2, 0.9, 0.4, 0.8, 0.6))]      # c1 은 c0 과 같이 움직임
        out, _ = run(query(JAVA, PAY, CLOUD), 5, table)
        self.assertEqual(out["ranked"]["axes"], ["c0", "c2"])

    def test_no_condition_means_no_jev(self):
        out, jev = run(query(DEV), 3, [[0.5]] * 3)
        self.assertEqual((jev.calls, out["ranked"]["conditions"], out["ranked"]["axes"]), (0, [], []))
        self.assertEqual([x["rank"] for x in out["ranked"]["rows"]], [1, 2, 3])
        self.assertTrue(out["ranked"]["notes"])

    def test_failed_person_is_asked_once_more(self):
        """Jev 일부 실패: 실패한 사람만 한 번 더 묻고, 되면 점수를 쓴다 (전체 실패로 번지지 않음)"""
        out, jev = run(query(JAVA), 3, [[0.9], [0.5], [0.1]], flaky=[1])
        self.assertEqual(jev.calls, 4)                                                             # 3명 + 실패한 1명
        self.assertEqual({x["employeeId"]: x["scores"]["c0"] for x in out["ranked"]["rows"]}["V001"], 0.5)
        self.assertEqual(out["ranked"]["notes"], [])

    def test_failed_person_has_none_and_no_rank(self):
        table = [[0.9, 0.9], None, [0.8, 0.1], [0.5, 0.5], [0.1, 0.2], [0.3, 0.7]]
        out, jev = run(query(JAVA, PAY), 6, table)
        self.assertEqual((out["status"], jev.calls), ("ok", 7))                                   # 그래도 실패면 None 으로 두고 계속
        rows = {x["employeeId"]: x for x in out["ranked"]["rows"]}
        self.assertEqual(rows["V001"]["scores"], {"c0": None, "c1": None})                         # 0점이 아님
        self.assertEqual((rows["V001"]["rank"], out["ranked"]["rows"][-1]["employeeId"]), (None, "V001"))
        self.assertTrue(agent.SHAPE["ranked"](out["ranked"]))

    def test_code_bug_is_not_hidden_as_jev_failure(self):
        """Jev 통신 실패(JevError)만 점수 None. 코드 버그는 그대로 올라가 에이전트 단계 오류에 원인이 남음"""
        with self.assertRaises(KeyError):
            run(query(JAVA), 2, [[0.5], "bug"])

    def test_missing_answers_is_none(self):
        with mock.patch.object(evaluate.judge, "_cached", return_value={"usage": {}}):
            got = evaluate.judge_one(people(1)[0], query(JAVA), [{"key": "c0", "label": "Java"}], "2026-12-04")
        self.assertEqual(got, {"c0": None})

    def test_all_failed_is_network_error(self):
        out, _ = run(query(JAVA), 2, [None, None])
        self.assertEqual((out["status"], out["kind"]), ("error", "network"))

    def test_all_failed_in_agent_reruns_then_temporary_error(self):
        """Jev 전원 실패 = 통신 문제: 평가 단계만 최대 MAX_REPAIR번 다시, 그래도 안 되면 TEMPORARY_ERROR + 검색 결과"""
        found = people(2)
        tools = {"search_people": lambda args, prev: {"status": "ok", "candidates": found, "applied": args}}
        jev = FakeJev([None, None])
        with mock.patch.object(agent, "respond", return_value=query(JAVA)), mock.patch.dict(agent.TOOLS, tools), \
                mock.patch.object(evaluate.judge, "_cached", jev):
            r = agent.run({"question": "Java 개발자", "askedAt": "2026-12-04"})
        self.assertEqual((r["type"], r["reason"], r["agent"]["repairs"]), ("notice", "TEMPORARY_ERROR", agent.MAX_REPAIR))
        self.assertEqual(jev.calls, 2 * 2 * (agent.MAX_REPAIR + 1))                               # 2명 × (처음 + 한 번 더) × 실행 횟수
        self.assertIn("search_people", r["agent"]["results"])

    def test_failed_person_not_ranked_even_without_axes(self):
        """평가 실패자는 축이 없어도(점수가 같아 축 0개) 순위·추천 없이 뒤로 (#165: all([]) 이 참이라 1등이 되던 문제)"""
        out, _ = run(query(JAVA), 3, [None, [0.9], [0.9]])                                          # 동점 + 일부 실패
        r = out["ranked"]
        self.assertEqual(r["axes"], [])
        self.assertEqual([(x["employeeId"], x["rank"], x["recommended"]) for x in r["rows"]],
                         [("V001", 1, True), ("V002", 2, True), ("V000", None, False)])
        self.assertTrue(any("실패" in n for n in r["notes"]))                                       # 안내와 동작이 같음

    def test_unevaluated_by_limit_not_ranked_without_axes(self):
        """평가 인원 상한으로 평가하지 않은 사람도 축과 상관없이 순위 없음"""
        with mock.patch.object(evaluate, "JEV_LIMIT", 1):
            out, _ = run(query(JAVA), 3, [[0.9], [0.9], [0.9]])
        self.assertEqual([(x["employeeId"], x["rank"], x["recommended"]) for x in out["ranked"]["rows"]],
                         [("V000", 1, True), ("V001", None, False), ("V002", None, False)])

    def test_jev_limit(self):
        with mock.patch.object(evaluate, "JEV_LIMIT", 3):
            out, jev = run(query(JAVA, PAY), 5, [[0.9, 0.1], [0.1, 0.9], [0.5, 0.5], [0.9, 0.9], [0.9, 0.9]])
        rows = out["ranked"]["rows"]
        self.assertEqual(jev.calls, 3)
        self.assertEqual([x["rank"] for x in rows if x["employeeId"] in ("V003", "V004")], [None, None])

    def test_recommended_at_most_top(self):
        n = evaluate.TOP + 5
        out, _ = run(query(JAVA, PAY), n, [[i / n, 1 - i / n * 0.5] for i in range(n)])
        self.assertEqual(sum(x["recommended"] for x in out["ranked"]["rows"]), evaluate.TOP)

    def test_ended_ongoing_same_rule_as_search(self):
        """끝남·진행 중 판단이 검색·집계와 같음 (#138): 기준월 이후 시작은 진행 중이 아님, 기준월에 끝나면 아직 진행 중"""
        c = {"projects": [{"projectId": "P1", "start": "2026-01", "end": "2026-12-20"},     # 기준월(2026-12)에 끝남 → 진행 중
                          {"projectId": "P2", "start": "2027-01", "end": None},             # 아직 시작 전 → 둘 다 아님
                          {"projectId": "P3", "start": "2025-01", "end": "2025-06"}]}       # 끝남
        pick = lambda status: [p["projectId"] for p in evaluate.evidence(c, {"filters": {"projectStatus": status}}, "2026-12-07")]
        with mock.patch("score.project_links", return_value=({}, {})):
            self.assertEqual((pick("ongoing"), pick("ended")), (["P1"], ["P3"]))

    def test_available_from_is_month_after_latest_end(self):
        """투입 가능 = 진행 중 프로젝트의 가장 늦은 종료월 다음 달 (검색이 종료월을 포함하므로, BE 와 같은 기준)"""
        c = lambda ps: evaluate.candidate({"projects": ps}, "2026-12-07")["availableFrom"]
        self.assertEqual(c([{"start": "2026-01", "end": "2026-12"}]), "2027-01")                    # 해를 넘김
        self.assertEqual(c([{"start": "2026-01", "end": "2027-03"}, {"start": "2026-06", "end": "2026-12"}]), "2027-04")
        self.assertEqual((c([]), c([{"start": "2026-01", "end": None}])), ("2026-12", None))

    def test_inside_agent(self):
        """에이전트 흐름 안에서: 사람 찾기(가짜) → 평가(진짜, 가짜 Jev) → 경력 근거(가짜)"""
        found = people(5)
        tools = {"search_people": lambda args, prev: {"status": "ok", "candidates": found, "applied": args},
                 "get_career_evidence": lambda args, prev: {"status": "ok", "evidence": [
                     {"employeeId": "V000", "markdown": "# 원문", "nodes": [{"type": "skill", "id": "S001", "name": "Java", "source": "graph"}]}]}}
        jev = FakeJev([[0.9, 0.9], [0.2, 0.8], [0.8, 0.1], [0.5, 0.5], [0.1, 0.2]])
        with mock.patch.object(agent, "respond", return_value=query(JAVA, PAY)), mock.patch.dict(agent.TOOLS, tools), \
                mock.patch.object(evaluate.judge, "_cached", jev):
            r = agent.run({"question": "결제 시스템 설계해 본 Java 개발자", "askedAt": "2026-12-04"})
        self.assertEqual((r["type"], r["agent"]["problem"]), ("answer", None))
        self.assertEqual(r["agent"]["results"]["evaluate_candidates"]["ranked"]["axes"], ["c0", "c1"])
        self.assertEqual(r["names"]["S001"], "Java")                              # 응답에 나온 표준 ID → 이름 (#135)
        self.assertNotIn("V000", r["names"])                                      # 사번은 표준이 아님

    def test_answer_is_be_answer_shape(self):
        """응답 = BE Answer 모양 (#135): results 는 추천 순 사람 상세, score 는 평가, evidence 는 원문 없이 노드만"""
        found = people(5)
        tools = {"search_people": lambda args, prev: {"status": "ok", "candidates": found, "applied": args},
                 "get_career_evidence": lambda args, prev: {"status": "ok", "evidence": [{"employeeId": "V000", "markdown": "# 원문", "nodes": []}]}}
        jev = FakeJev([[0.2, 0.8], [0.9, 0.9], [0.8, 0.1], [0.5, 0.5], [0.1, 0.2]])           # V001 이 1등
        with mock.patch.object(agent, "respond", return_value=query(JAVA, PAY)), mock.patch.dict(agent.TOOLS, tools), \
                mock.patch.object(evaluate.judge, "_cached", jev):
            r = agent.run({"question": "결제 시스템 설계해 본 Java 개발자", "askedAt": "2026-12-04"})
        self.assertEqual((r["type"], r["status"], r["message"]), ("answer", "OK", "조건에 맞는 5명을 찾았어요."))
        self.assertEqual([p["employeeId"] for p in r["results"]], [x["employeeId"] for x in r["score"]["rows"]])   # 추천 순
        self.assertEqual([p["employeeId"] for p in r["results"]][:2], ["V001", "V003"])            # (1,1)에 가까운 순
        self.assertEqual(sorted(r["results"][0]), ["availableFrom", "careerYears", "employeeId", "jobIds", "memberSkillIds", "name",
                                                   "projects", "skillsetIds"])                       # BE /chat results 항목 칸
        self.assertEqual(r["results"][0]["projects"][0]["projectId"], found[1]["projects"][0]["projectId"])
        self.assertEqual(r["results"][0]["availableFrom"], "2026-12")                              # 진행 중 프로젝트 없음 → 기준월 (평가 도구와 같은 계산)
        self.assertEqual(r["score"]["rows"][0]["employeeId"], "V001")
        self.assertEqual(r["evidence"], [{"employeeId": "V000", "nodes": []}])                     # 원문은 FE 가 /profile 로
        self.assertEqual((r["compare"], r["distribution"], r["resolved"]), (None, None, r["query"]["resolved"]))
        self.assertEqual(r["agent"]["results"]["search_people"]["candidates"], [p["employeeId"] for p in found])   # 큰 값은 사번만
        with mock.patch.object(agent, "respond", return_value={**query(JAVA, PAY), "limit": 2}), mock.patch.dict(agent.TOOLS, tools), \
                mock.patch.object(evaluate.judge, "_cached", jev):
            r = agent.run({"question": "Java 개발자 2명", "askedAt": "2026-12-04"})
        self.assertEqual((len(r["results"]), len(r["score"]["rows"])), (2, 5))                    # results 는 앞 N명, score 는 전원


if __name__ == "__main__":
    unittest.main()
