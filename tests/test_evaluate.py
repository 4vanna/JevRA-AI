"""항목별 평가 도구 (src/chatbot/evaluate.py, #171): 룰베이스 축 값(등급 + 관련 프로젝트 수) → 축 2개 → 순위. Jev 호출 없음.

    cd ai && python -m unittest tests.test_evaluate
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "chatbot"))
import agent  # noqa: E402
import evaluate  # noqa: E402

JAVA = {"text": "Java", "field": "skillIds", "standardIds": ["S001"], "status": "linked"}           # S001 = Java → 보유기술 MS132
PM = {"text": "PM", "field": "roleIds", "standardIds": ["R01"], "status": "linked"}
DEV = {"text": "개발자", "field": "jobIds", "standardIds": ["J05"], "status": "linked"}


def query(*resolved, **filters):
    return {"type": "query", "intent": "employee_search", "filters": filters, "target": {}, "resolved": list(resolved)}


def person(i, years, java=0, pm=0, prof=None):
    """java·pm: 그 기술·역할을 쓴 프로젝트 행 수. prof: 보유기술 Java(MS132) 숙련도 1~3"""
    projects = [{"projectId": f"P{k + 1:04d}", "roleIds": ["R01"] if k < pm else [], "skillIds": ["S001"] if k < java else [],
                 "start": "2020-01", "end": "2020-12"} for k in range(max(java, pm))]
    return {"employeeId": f"V{i:03d}", "careerYears": years, "projects": projects,
            "skills": [{"skillId": "MS132", "proficiency": prof}] if prof else []}


def run(q, found):
    with mock.patch.object(evaluate, "project_links", return_value=({}, {})), \
            mock.patch("judge._cached", side_effect=AssertionError("Jev 를 부르면 안 됨")):
        return evaluate.run({"query": q, "askedAt": "2026-12-04"}, {"search_people": {"candidates": found}})


def ids(r):
    return [x["employeeId"] for x in r["rows"]]


class AxisValueTest(unittest.TestCase):
    def test_grade_first_then_rows_within_grade(self):
        """등급 먼저: 하 등급에서 관련 행이 많아도 중 등급보다 아래. 같은 등급 안에서는 관련 행이 많을수록 위"""
        self.assertEqual(evaluate.axis_values([(0, 9, 9), (1, 0, 0), (1, 3, 3), (2, 1, 1)]), [0.33, 0.3333, 0.6458, 0.9167])

    def test_total_rows_break_ties_without_crossing(self):
        """같은 등급·같은 관련 행이면 전체 프로젝트가 많을수록 위. 그래도 관련 행이 더 많은 사람은 못 넘음"""
        v = evaluate.axis_values([(1, 2, 5), (1, 2, 10), (1, 3, 3)])
        self.assertTrue(v[0] < v[1] < v[2])

    def test_recorded_proficiency_wins_over_rule(self):
        """기술 조건: 같은 이름 보유기술 숙련도가 있으면 그 값 (없으면 경력 + 관련 행 규칙)"""
        cond = {"ids": ["S001"], "field": "skillIds"}
        self.assertEqual(evaluate.grade_of(cond, person(0, 1, prof=3), {"careerYears": 1}, 0), 2)
        self.assertEqual(evaluate.grade_of(cond, person(0, 12), {"careerYears": 12}, 4), 2)        # 규칙: 10년 이상 + 4행 → 상
        self.assertEqual(evaluate.grade_of(cond, person(0, 1), {"careerYears": 1}, 1), 0)


class EvaluateTest(unittest.TestCase):
    def test_two_conditions_rank_by_distance(self):
        found = [person(0, 12, java=4, pm=4), person(1, 12, java=4), person(2, 12, pm=4), person(3, 2, java=1, pm=1)]
        out = run(query(JAVA, PM), found)
        r = out["ranked"]
        self.assertEqual((out["status"], r["axes"]), ("ok", ["c0", "c1"]))
        self.assertEqual(ids(r)[0], "V000")                                                         # (1,1)에 가장 가까움
        self.assertEqual(ids(r)[-1], "V003")
        self.assertEqual(r["rows"][0]["detail"]["c0"], {"grade": "상", "rows": 4, "total": 4})
        self.assertTrue(all(x["snr"] is None for x in r["axisStats"]))
        self.assertTrue(agent.SHAPE["ranked"](r))

    def test_one_condition_adds_career_axis(self):
        """조건 1개 → x = 경력, y = 그 조건 (산점도). 순위는 그 조건 값, 같으면 경력"""
        found = [person(0, 3, java=1), person(1, 15, java=6), person(2, 20, java=1), person(3, 5, java=1)]
        r = run(query(JAVA, DEV), found)["ranked"]                                                  # 개발자는 조건 아님
        self.assertEqual(r["axes"], ["career", "c0"])
        self.assertEqual([c["key"] for c in r["conditions"]], ["c0", "career"])
        self.assertEqual(ids(r), ["V001", "V002", "V003", "V000"])
        self.assertEqual(r["rows"][0]["recommend"], r["rows"][0]["scores"]["c0"])
        self.assertTrue(agent.SHAPE["ranked"](r))

    def test_flat_condition_gives_no_axis_and_career_order(self):
        found = [person(0, 3, java=1), person(1, 15, java=1), person(2, 8, java=1)]
        with mock.patch.object(evaluate, "grade_of", return_value=1):                               # 모두 같은 등급·같은 행
            r = run(query(JAVA), found)["ranked"]
        self.assertEqual((r["axes"], ids(r)), ([], ["V001", "V002", "V000"]))
        self.assertEqual([x["rank"] for x in r["rows"]], [1, 2, 3])

    def test_no_condition_is_career_order(self):
        r = run(query(DEV), [person(0, 3), person(1, 9)])["ranked"]
        self.assertEqual((r["conditions"], r["axes"], ids(r)), ([], [], ["V001", "V000"]))
        self.assertTrue(r["notes"])

    def test_unknown_career_is_not_ranked_on_career_axis(self):
        found = [person(0, None, java=2), person(1, 10, java=4), person(2, 4, java=1)]
        r = run(query(JAVA), found)["ranked"]
        self.assertEqual(r["axes"], ["career", "c0"])
        self.assertEqual([(x["employeeId"], x["rank"], x["recommended"]) for x in r["rows"]][-1], ("V000", None, False))

    def test_recommended_at_most_top(self):
        n = evaluate.TOP + 5
        r = run(query(JAVA, PM), [person(i, 5 + i, java=i % 5 + 1, pm=(i * 3) % 7) for i in range(n)])["ranked"]
        self.assertEqual(sum(x["recommended"] for x in r["rows"]), evaluate.TOP)

    def test_same_input_same_ranking(self):
        found = [person(i, 3 + i, java=i % 4, pm=i % 3) for i in range(8)]
        self.assertEqual(run(query(JAVA, PM), found), run(query(JAVA, PM), found))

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


class AgentTest(unittest.TestCase):
    def ask(self, q, found):
        tools = {"search_people": lambda args, prev: {"status": "ok", "candidates": found, "applied": args},
                 "get_career_evidence": lambda args, prev: {"status": "ok", "evidence": [
                     {"employeeId": "V000", "markdown": "# 원문", "nodes": [{"type": "skill", "id": "S001", "name": "Java", "source": "graph"}]}]}}
        with mock.patch.object(agent, "respond", return_value=q), mock.patch.dict(agent.TOOLS, tools), \
                mock.patch("judge._cached", side_effect=AssertionError("Jev 를 부르면 안 됨")):
            return agent.run({"question": "PM 해 본 Java 개발자", "askedAt": "2026-12-04"})

    def test_inside_agent_and_answer_shape(self):
        """에이전트 흐름: 사람 찾기(가짜) → 평가(진짜) → 경력 근거(가짜). results 는 추천 순 사람 상세, score 는 평가"""
        found = [person(0, 2, java=1), person(1, 12, java=4, pm=4), person(2, 6, pm=2)]
        r = self.ask(query(JAVA, PM), found)
        self.assertEqual((r["type"], r["status"], r["agent"]["problem"]), ("answer", "OK", None))
        self.assertEqual(r["agent"]["results"]["evaluate_candidates"]["ranked"]["axes"], ["c0", "c1"])
        self.assertEqual([p["employeeId"] for p in r["results"]], [x["employeeId"] for x in r["score"]["rows"]])   # 추천 순
        self.assertEqual(r["results"][0]["employeeId"], "V001")
        self.assertEqual(r["names"]["S001"], "Java")


if __name__ == "__main__":
    unittest.main()
