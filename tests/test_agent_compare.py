"""비교 도구 (src/chatbot/compare.py). 서버·LLM 호출 없음: 비교 데이터는 backend 가짜 데이터(FAKE_CAPABILITIES)를 바꿔 끼운다

    python -m unittest tests.test_agent_compare
"""
import json
import os
import unittest
from unittest import mock

from src.chatbot import agent
from src.chatbot import backend
from src.chatbot import compare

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
    with mock.patch.dict(backend.FAKE_CAPABILITIES, data, clear=True), mock.patch("src.chatbot.compare.names", return_value=NAMES), mock.patch.object(agent, "names", return_value=NAMES):
        return compare.run({"focus": focus}, {"search_people": {"candidates": [{"employeeId": "V014", "projects": []}]}})


class CompareTest(unittest.TestCase):
    def test_v014_java_vs_average(self):
        out = run(JAVA)
        self.assertTrue(agent.SHAPE["table"](out["table"]))
        t = out["table"]
        self.assertEqual([m["label"] for m in t["metrics"]], ["Java 숙련도", "총 경력(년)"])
        self.assertEqual(t["people"], [{"employeeId": "V014", "values": {"level": 3, "years": 7}}])
        self.assertEqual(t["average"], {"level": 1.5, "years": 7})              # V020·V021 (본인·Java 없는 V022 빼고)
        self.assertEqual(out["basis"], {"type": "memberSkill", "id": "MS132", "name": "Java", "peers": 2, "jobId": None})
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
        with mock.patch('src.chatbot.query.member_skill_ids', return_value={"S001": ["MS132", "MS160"], "S002": ["MS200"], "MS132": None}):
            out = run({}, me=cap(7, {"MS200": 1, "MS132": 3}))
        self.assertEqual(out["status"], "ask")
        self.assertEqual(out["ask"]["options"], [{"label": "Java", "field": "skillIds", "standardId": "S001"},
                                                 {"label": "Python", "field": "skillIds", "standardId": "S002"}])

    def test_asked_skill_nobody_has_asks_instead_of_switching(self):
        """질문한 기술 보유자가 없으면 다른 스킬셋으로 몰래 바꾸지 않고 되묻는다"""
        rust = {"skillIds": ["S009"], "memberSkillIds": ["MS999"], "skillsetIds": [], "names": ["Rust"]}
        with mock.patch('src.chatbot.query.member_skill_ids', return_value={"S001": ["MS132", "MS160"], "S009": ["MS999"]}):
            out = run(rust)                                              # V014 는 SS01 이 있지만 그걸로 바꾸지 않음
        self.assertEqual((out["status"], out["ask"]["about"]), ("ask", "basis"))
        self.assertIn("Rust", out["ask"]["question"])
        self.assertEqual(out["ask"]["options"], [{"label": "Java", "field": "skillIds", "standardId": "S001"}])

    def test_asked_skillset_target_lacks_asks(self):
        with mock.patch('src.chatbot.query.member_skill_ids', return_value={"S001": ["MS132", "MS160"]}):
            out = run({"skillsetIds": ["SS02"]})                          # V014 는 SS02 없음 (SS01 로 바꾸지 않음)
        self.assertEqual(out["status"], "ask")
        self.assertIn("Infra PM", out["ask"]["question"])

    def test_label_is_the_compared_skill_after_answer(self):
        """되묻기 답으로 기술이 [Rust, Java]가 돼도 지표 이름은 실제로 비교한 Java"""
        focus = {"skillIds": ["S009", "S001"], "memberSkillIds": ["MS999", "MS132", "MS160"], "skillsetIds": [], "names": ["Rust", "Java"]}
        with mock.patch('src.chatbot.query.member_skill_ids', return_value={"S001": ["MS132", "MS160"], "S009": ["MS999"]}):
            out = run(focus)
        self.assertEqual(out["table"]["metrics"][0]["label"], "Java 숙련도")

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
    def ask(self, me, filters, pending=None, option=None, search_out=None):
        q = {"type": "query", "intent": "growth_check", "filters": filters, "target": {"employeeName": "V014"},
             "resolved": [], "expand": []}
        self.searched = []
        search = lambda args, prev: self.searched.append(args) or \
            {"status": "ok", "candidates": [{"employeeId": args["target"]["employeeName"], "projects": []}], "applied": args,
             **({**search_out, "applied": args} if search_out else {})}
        respond = mock.Mock(return_value=q)
        with mock.patch.object(agent, "respond", respond), mock.patch("src.chatbot.compare.names", return_value=NAMES), mock.patch.object(agent, "names", return_value=NAMES), \
                mock.patch.dict(agent.TOOLS, {"search_people": search}), \
                mock.patch.dict(backend.FAKE_CAPABILITIES, {**DATA, "V014": me} if search_out is None else DATA, clear=True):
            out = agent.run({"question": "V014 Java 평균 대비", "askedAt": "2026-12-04", "pending": pending, "option": option})
        self.interpreted = respond.call_count
        return out

    def test_growth_branch_end_to_end(self):
        """검색 결과에 비교 집단(peers) 없이 분기 ④가 비교표까지"""
        r = self.ask(V014, {"skillIds": ["S001"]})                           # route 가 S001 → 보유기술 MS132·MS160 로 focus
        self.assertIsNone(r["agent"]["problem"])
        self.assertEqual(r["agent"]["results"]["compare_people"],                         # 원본은 사람 정보 없이 (#162)
                         {"status": "ok", "basis": {"type": "memberSkill", "id": "MS132", "name": "Java"}})
        c = r["compare"]                                                      # BE Answer.compare 모양 (#135): 비교군 2명 < 5 → NOT_ENOUGH
        self.assertEqual((c["status"], c["basis"], c["skillset"], c["target"], c["holders"]),
                         ("NOT_ENOUGH", "MEMBER_SKILL", {"id": "MS132", "jobId": None, "name": "Java"}, None, []))
        self.assertEqual(self.searched[0], {"filters": {}, "target": {"employeeName": "V014"}, "askedAt": "2026-12-04"})   # Java 는 검색 조건이 아님

    def test_no_basis_asks_then_resumes_compare(self):
        """비교 기준 없음 → clarify (보기 + 기타) → 보기를 고르면 질문을 다시 해석하지 않고 비교표 (#137)"""
        me = cap(7, {"MS132": 3})                                            # 질문에 기술 없음, 스킬셋 없음 → 기준 없음
        ms = {"S001": ["MS132", "MS160"], "MS132": None}
        with mock.patch('src.chatbot.query.member_skill_ids', return_value=ms), mock.patch.object(agent, "member_skill_ids", return_value=ms):
            r = self.ask(me, {})
            self.assertEqual((r["type"], r["about"], r["pending"]["clarifyCount"]), ("clarify", "basis", 1))
            self.assertEqual(r["options"], [{"label": "Java", "field": "skillIds", "standardId": "S001"}, {"label": "기타 (직접 입력)", "other": True}])
            self.assertEqual(set(r["pending"]["resume"]), {"step", "query"})   # 사람 상세·도구 결과는 담지 않음
            self.assertLess(len(json.dumps(r["pending"], ensure_ascii=False)), 2000)
            again = self.ask(me, {}, pending=r["pending"], option=r["options"][0])
        self.assertEqual(again["type"], "answer")
        self.assertEqual((self.interpreted, len(self.searched)), (0, 1))      # 해석(LLM)은 안 부르고 검색만 다시
        self.assertEqual((again["compare"]["basis"], again["compare"]["skillset"]["id"]), ("MEMBER_SKILL", "MS132"))   # 고른 Java 로 비교

    def test_third_ask_is_too_many(self):
        """해석 단계 되묻기와 합쳐 세서 2번을 넘으면 TOO_MANY_CLARIFY"""
        r = self.ask(cap(7), {}, pending={"clarifyCount": 2, "intent": "growth_check"})
        self.assertEqual(r, {"type": "notice", "reason": "TOO_MANY_CLARIFY"})

    def test_same_name_asks_then_uses_picked_person(self):
        """동명이인 → 사람 보기 → 고른 사번으로 검색 → 그 사람으로 비교"""
        ask = {"status": "ask", "applied": None, "notes": [],
               "ask": {"about": "person", "question": "어느 분인가요?",
                       "options": [{"label": "김가 (V014)", "employeeId": "V014"}, {"label": "김가 (V020)", "employeeId": "V020"}]}}
        r = self.ask(V014, {"skillIds": ["S001"]}, search_out=ask)
        self.assertEqual((r["type"], r["about"], r["pending"]["resume"]["step"]), ("clarify", "person", 0))
        again = self.ask(V014, {"skillIds": ["S001"]}, pending=r["pending"], option=r["options"][1])
        self.assertEqual((self.interpreted, self.searched[0]["target"]), (0, {"employeeName": "V020"}))
        self.assertEqual((again["agent"]["problem"], again["agent"]["results"]["compare_people"]["status"]), (None, "ok"))   # 고른 V020 으로 비교

    def test_other_option_reinterprets(self):
        """기타를 고르면 새 질문처럼 해석 (resume 하지 않음)"""
        r = self.ask(cap(7), {})
        again = self.ask(V014, {"skillIds": ["S001"]}, pending=r["pending"], option={"label": "기타 (직접 입력)", "other": True})
        self.assertEqual((again["type"], self.interpreted), ("answer", 1))

    def test_be_compare_shape_named_anonymous_grade(self):
        """BE compare 규칙: 범위 안 {id, name, years(소수 1자리), level, grade}, 범위 밖 {years(정수), level}, 순서 섞음"""
        pts = [{"employeeId": "V001", "level": 3, "years": 4.24, "grade": "G3", "self": True},
               *({"employeeId": f"V0{i}", "name": f"사람{i}", "level": 2, "years": 5.06, "grade": "G2", "self": False} for i in range(10, 14)),
               {"employeeId": None, "level": 1, "years": 2.4, "self": False}]                       # 범위 밖 익명
        c = agent.to_compare({"basis": {"type": "skillset", "id": "SS14", "name": "x", "jobId": "J05"}, "points": pts}, [{"employeeId": "V001", "name": "유경은"}])
        self.assertEqual((c["status"], c["target"]), ("OK", {"id": "V001", "name": "유경은", "years": 4.2, "level": 3, "grade": "G3"}))
        self.assertEqual(sorted(map(str, c["holders"])), sorted(map(str, [*({"id": f"V0{i}", "name": f"사람{i}", "years": 5.1, "level": 2, "grade": "G2"}
                                                                            for i in range(10, 14)), {"years": 2, "level": 1}])))
        c = agent.to_compare({"basis": {"type": "skillset", "id": "SS14", "name": "x"}, "points": pts[:5]}, [])   # 비교군 4명
        self.assertEqual((c["status"], c["target"], c["holders"]), ("NOT_ENOUGH", None, []))

    def test_not_enough_when_no_career(self):
        """대상 경력 정보가 없으면 BE 와 같게 compare.status NOT_ENOUGH + message (#135)"""
        c = agent.to_compare({"basis": {"type": "skillset", "id": "SS14", "name": "x", "jobId": "J05"},
                              "points": [{"employeeId": "V001", "level": 2, "years": None, "self": True}]}, [])
        self.assertEqual((c["status"], c["message"], c["skillset"]["jobId"]), ("NOT_ENOUGH", "이 직원은 비교할 경력 정보가 없어요.", "J05"))

    def test_target_not_in_backend_is_missing_without_retry(self):
        """백엔드에 대상 역량이 없음(missing) → 재실행 없이 NOT_FOUND 안내"""
        with mock.patch.object(backend, "capabilities", side_effect=backend.BackendError("missing", "구성원 없음")):
            r = self.ask(V014, {"skillIds": ["S001"]})
        self.assertEqual((r["agent"]["problem"]["cause"], r["agent"]["repairs"], r["reason"]), ("missing", 0, "NOT_FOUND"))


class CompareResponsePrivacyTest(unittest.TestCase):
    """최소 비교군·익명화 규칙이 compare 뿐 아니라 최종 응답 전체(agent.results 포함)에 적용되는지 (#162).
    응답 전체를 JSON 문자열로 훑어 보호 대상 값이 어느 칸에도 없는지 본다 (새 칸이 생겨도 잡히게)"""
    def run_with(self, rows, career=7):
        me = {"employeeId": "V014", "careerYears": career, "memberSkills": {"MS132": 3}, "skillsets": {}}
        q = {"type": "query", "intent": "growth_check", "filters": {"skillIds": ["S001"]}, "target": {"employeeName": "V014"},
             "resolved": [], "expand": []}
        search = lambda a, p: {"status": "ok", "candidates": [{"employeeId": "V014", "projects": []}], "applied": a}
        with mock.patch.object(agent, "respond", return_value=q), mock.patch("src.chatbot.compare.names", return_value=NAMES), mock.patch.object(agent, "names", return_value=NAMES), \
                mock.patch.dict(agent.TOOLS, {"search_people": search}), \
                mock.patch.object(backend, "capabilities", return_value=me), mock.patch.object(backend, "holders", return_value=rows):
            r = agent.run({"question": "V014 Java 비교", "askedAt": "2026-12-08"})
        return r, json.dumps(r, ensure_ascii=False)

    @staticmethod
    def named(n):
        return [{"employeeId": f"V1{i:02d}", "name": f"보유자{i}", "level": 2, "careerYears": 5.37 + i} for i in range(n)]

    def test_fewer_than_min_peers_leaks_nothing(self):
        for n in (0, 1, 4):
            with self.subTest(peers=n):
                rows = self.named(n)
                r, text = self.run_with(rows)
                self.assertEqual((r["compare"]["status"], r["compare"]["target"], r["compare"]["holders"]), ("NOT_ENOUGH", None, []))
                self.assertNotIn("average", r["compare"])
                for x in rows:
                    self.assertNotIn(x["employeeId"], text)
                    self.assertNotIn(str(x["careerYears"]), text)
                self.assertNotIn('"peers"', text)                                         # 비교군 인원 수도

    def test_no_target_career_leaks_nothing(self):
        rows = self.named(5)
        r, text = self.run_with(rows, career=None)
        self.assertEqual((r["compare"]["status"], r["compare"]["message"]), ("NOT_ENOUGH", "이 직원은 비교할 경력 정보가 없어요."))
        self.assertNotIn("average", r["compare"])
        for x in rows:
            self.assertNotIn(x["employeeId"], text)

    def test_enough_peers_keep_only_processed_values(self):
        """5명이면 비교. 범위 안은 소수 1자리, 익명은 정수 연차만 (반올림 전 값·원래 순서는 어디에도 없음)"""
        rows = self.named(3) + [{"employeeId": None, "level": 1, "careerYears": 2.46}, {"employeeId": None, "level": 3, "careerYears": 11.62}]
        r, text = self.run_with(rows)
        c = r["compare"]
        self.assertEqual((c["status"], len(c["holders"])), ("OK", 5))
        self.assertIn("average", c)
        self.assertIn({"years": 2, "level": 1}, c["holders"])
        self.assertIn({"id": "V100", "name": "보유자0", "years": 5.4, "level": 2, "grade": None}, c["holders"])
        for raw in ("5.37", "6.37", "7.37", "2.46", "11.62"):                            # 가공 전 연차
            self.assertNotIn(raw, text)

    def test_enough_peers_order_is_shuffled(self):
        """순서도 보호: 보유자 순서를 섞고, 원래 순서가 남는 원본 경로(agent.results)에는 보유자가 없음"""
        rows = self.named(3) + [{"employeeId": None, "level": 1, "careerYears": 2.46}, {"employeeId": None, "level": 3, "careerYears": 11.62}]
        with mock.patch.object(agent.random, "shuffle", side_effect=lambda xs: xs.reverse()) as shuffle:   # 섞기를 뒤집기로 바꿔 확인
            r, _ = self.run_with(rows)
        shuffle.assert_called_once()
        self.assertEqual([h.get("id") for h in r["compare"]["holders"]], [None, None, "V102", "V101", "V100"])
        self.assertNotIn("points", json.dumps(r["agent"], ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
