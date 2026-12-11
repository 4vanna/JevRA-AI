"""백엔드 호출 모듈(src/chatbot/backend.py)과 backend 를 가짜로 바꿔 끼운 도구·에이전트 테스트.

    python -m unittest tests/test_backend.py
"""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from src.chatbot import agent
from src.chatbot import backend
from src.chatbot import evidence
from src.normalize import judge
from src.chatbot import search

SAMPLE_PEOPLE = [
    {
        "employeeId": "V014",
        "name": "홍길동",
        "careerYears": 17.3,
        "skills": [{"skillId": "S001"}, {"skillId": "MS132"}],
        "projects": [
            {
                "projectId": "P0001",
                "name": "결제 플랫폼 구축",
                "skillIds": ["S001"],
                "roleIds": ["R01"],
                "clientIds": ["C01"],
                "domainIds": ["D01"],
                "start": "2023-01",
                "end": "2024-12",
            }
        ],
    },
    {
        "employeeId": "V020",
        "name": "김영희",
        "careerYears": 5,
        "skills": [{"skillId": "S001"}],
        "projects": [
            {
                "projectId": "P0002",
                "name": "정산 고도화",
                "skillIds": ["S001"],
                "roleIds": ["R02"],
                "clientIds": ["C01"],
                "domainIds": ["D01"],
                "start": "2024-01",
                "end": "2025-06",
            }
        ],
    },
]

SAMPLE_MD = """# 구성원 V014
## 프로젝트 수행이력
| 프로젝트 | 도메인 | 고객사 | 수행역할 | 주요성과 | 고객커버범위 | 보유기술 | 시작일 | 종료일 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 결제 플랫폼 구축 | 금융 | 은행 | 설계 | 성능 개선 | - | Java, Kafka | 2023-01 | 2024-12 |
"""


class _FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_error(code: int, body: dict | None = None) -> urllib.error.HTTPError:
    import io
    fp = io.BytesIO(json.dumps(body).encode()) if body else None
    return urllib.error.HTTPError("http://be.local/standards", code, "err", {}, fp)


class BackendStandardsTest(unittest.TestCase):
    def test_not_configured(self):
        with patch.dict(os.environ, {"BE_STANDARDS_URL": ""}):
            with self.assertRaises(backend.BackendError) as ctx:
                backend.standards()
        self.assertEqual((ctx.exception.kind, ctx.exception.code), ("request", "NOT_CONFIGURED"))

    def test_success_sends_bearer_token(self):
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen["url"] = req.full_url
            seen["auth"] = req.get_header("Authorization")
            seen["timeout"] = timeout
            return _FakeResponse(json.dumps({"version": "v1", "standard": {}}).encode())

        with patch.dict(os.environ, {"BE_STANDARDS_URL": "http://be.local/standards", "BE_STANDARDS_TOKEN": "tok"}), \
                patch("urllib.request.urlopen", side_effect=fake_urlopen):
            out = backend.standards()
        self.assertEqual(out, {"version": "v1", "standard": {}})
        self.assertEqual(seen, {"url": "http://be.local/standards", "auth": "Bearer tok", "timeout": backend.TIMEOUT_S})

    def test_error_classification(self):
        cases = [
            (_http_error(404), "missing"),
            (_http_error(400), "request"),
            (_http_error(403), "request"),
            (_http_error(429), "network"),
            (_http_error(503), "network"),
            (urllib.error.URLError("down"), "network"),
            (TimeoutError("timeout"), "network"),
        ]
        for err, expected_kind in cases:
            with self.subTest(err=type(err).__name__, expected=expected_kind):
                with patch("urllib.request.urlopen", side_effect=err):
                    with self.assertRaises(backend.BackendError) as ctx:
                        backend.standards("http://be.local/standards")
                self.assertEqual(ctx.exception.kind, expected_kind)

        with patch("urllib.request.urlopen", return_value=_FakeResponse(b"not-json")):
            with self.assertRaises(backend.BackendError) as ctx:
                backend.standards("http://be.local/standards")
        self.assertEqual(ctx.exception.kind, "network")


class BackendFakeDataTest(unittest.TestCase):
    def test_search_reads_json_and_classifies_errors(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(backend.BackendError) as ctx:
                backend.search({})
        self.assertEqual(ctx.exception.kind, "missing")

        with self.assertRaises(backend.BackendError) as ctx:
            backend.search({}, "not-a-dict")
        self.assertEqual(ctx.exception.kind, "request")

        with tempfile.TemporaryDirectory() as directory:
            missing_path = Path(directory) / "none.json"
            with patch.dict(os.environ, {"JEVRA_PEOPLE_PATH": str(missing_path)}):
                with self.assertRaises(backend.BackendError) as ctx:
                    backend.search({})
            self.assertEqual(ctx.exception.kind, "missing")

            path = Path(directory) / "people.json"
            path.write_text(json.dumps({"candidates": SAMPLE_PEOPLE}), encoding="utf-8")
            with patch.dict(os.environ, {"JEVRA_PEOPLE_PATH": str(path)}):
                out = backend.search({"skillIds": ["S001"]})
            self.assertEqual(len(out["candidates"]), 2)

            path.write_text("[]", encoding="utf-8")
            with patch.dict(os.environ, {"JEVRA_PEOPLE_PATH": str(path)}):
                with self.assertRaises(backend.BackendError) as ctx:
                    backend.search({})
            self.assertEqual(ctx.exception.kind, "request")

    def test_profile_md_default_and_errors(self):
        with patch.dict(os.environ, {}, clear=True):
            md = backend.profile_md("V014")
        self.assertTrue(md.startswith("# 구성원 V014"))

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"JEVRA_PROFILES_PATH": directory}):
                with self.assertRaises(backend.BackendError) as ctx:
                    backend.profile_md("V999")
                self.assertEqual(ctx.exception.kind, "missing")

                with self.assertRaises(backend.BackendError) as ctx:
                    backend.profile_md("../secret")
                self.assertEqual(ctx.exception.kind, "request")

                with tempfile.TemporaryDirectory() as outside:
                    other = Path(outside) / "V014.md"
                    other.write_text(SAMPLE_MD, encoding="utf-8")
                    (Path(directory) / "V014.md").symlink_to(other)
                    with self.assertRaises(backend.BackendError) as ctx:
                        backend.profile_md("V014")
                    self.assertEqual(ctx.exception.kind, "request")

    def test_capabilities_and_holders(self):
        cap = backend.capabilities("V014")
        self.assertEqual(cap["employeeId"], "V014")
        self.assertEqual(cap["careerYears"], 17.3)
        self.assertEqual(cap["memberSkills"]["MS132"], 2)
        self.assertEqual(cap["skillsets"]["SS13"], {"level": 4, "years": 6})
        cap["memberSkills"]["MS132"] = 0
        self.assertEqual(backend.capabilities("V014")["memberSkills"]["MS132"], 2)   # 원본 오염 없음

        # 값이 없는 칸(careerYears)은 0으로 채우지 않고 뺀다. 숙련도 0("없음")은 유지
        v003 = backend.capabilities("V003")
        self.assertNotIn("careerYears", v003)
        self.assertEqual(v003["memberSkills"], {"MS131": 0})

        with self.assertRaises(backend.BackendError) as ctx:
            backend.capabilities("UNKNOWN")
        self.assertEqual(ctx.exception.kind, "missing")

        ms_holders = backend.holders(member_skill_id="MS132")
        self.assertIn("V014", [h["employeeId"] for h in ms_holders])
        self.assertTrue(all("level" in h and "years" not in h for h in ms_holders))

        ms131 = {h["employeeId"]: h for h in backend.holders(member_skill_id="MS131")}
        self.assertEqual(ms131["V003"], {"employeeId": "V003", "level": 0})         # careerYears 없음·숙련도 0 유지

        ss_holders = backend.holders(skillset_id="SS13")
        self.assertIn("V014", [h["employeeId"] for h in ss_holders])
        self.assertTrue(all("level" in h and "years" in h for h in ss_holders))

        self.assertEqual(backend.holders(member_skill_id="MS999"), [])              # 보유자 0명 = 빈 목록
        for bad in ({}, {"member_skill_id": "MS132", "skillset_id": "SS13"}, {"member_skill_id": ""}):
            with self.subTest(bad=bad):
                with self.assertRaises(backend.BackendError) as ctx:
                    backend.holders(**bad)
                self.assertEqual(ctx.exception.kind, "request")


class ToolsWithMockedBackendTest(unittest.TestCase):
    """파일·환경 변수 없이 backend 함수만 가짜로 바꿔 도구·에이전트를 테스트한다."""

    def test_search_tool_uses_backend_and_preserves_error_kind(self):
        with patch.object(backend, "search", return_value={"candidates": SAMPLE_PEOPLE}) as mocked:
            out = search.run({"filters": {"skillIds": ["S001"]}, "target": {}}, {})
        self.assertEqual(out["status"], "ok")
        self.assertEqual([p["employeeId"] for p in out["candidates"]], ["V014", "V020"])
        mocked.assert_called_once_with({"skillIds": ["S001"]}, {}, None)

        for kind in backend.ERROR_KINDS:
            with self.subTest(kind=kind):
                with patch.object(backend, "search", side_effect=backend.BackendError(kind, f"{kind} 실패")):
                    err = search.run({"filters": {}}, {})
                self.assertEqual((err["status"], err["kind"]), ("error", kind))

    def test_evidence_tool_uses_backend_and_handles_missing_vs_network(self):
        prev = {
            "search_people": {"status": "ok", "candidates": SAMPLE_PEOPLE},
            "evaluate_candidates": {"status": "ok", "ranked": {"rows": [{"employeeId": "V014", "recommended": True}]}},
        }
        with patch.object(backend, "profile_md", return_value=SAMPLE_MD) as mocked:
            out = evidence.run({"expand": ["skill"]}, prev)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["evidence"][0]["profileStatus"], "available")
        self.assertEqual(out["evidence"][0]["markdown"], SAMPLE_MD)                       # 그래프에 없는 경력은 원문으로
        self.assertTrue(all(n["source"] == "graph" for n in out["evidence"][0]["nodes"]))
        mocked.assert_called_once_with("V014")

        with patch.object(backend, "profile_md", side_effect=backend.BackendError("missing", "없음")):
            missing = evidence.run({"expand": ["skill"]}, prev)
        self.assertEqual(missing["status"], "ok")
        self.assertEqual(missing["evidence"][0]["profileStatus"], "missing")
        self.assertEqual(missing["evidence"][0]["markdown"], "")
        self.assertTrue(any(n["source"] == "graph" for n in missing["evidence"][0]["nodes"]))

        with patch.object(backend, "profile_md", side_effect=backend.BackendError("network", "타임아웃")):
            net_err = evidence.run({"expand": ["skill"]}, prev)
        self.assertEqual((net_err["status"], net_err["kind"]), ("error", "network"))

    def test_agent_branches_with_mocked_backend(self):
        """분기 ①(사람 찾기)·②(비슷한 경험)·③(분포 집계)가 backend 모킹만으로 끝까지 통과"""
        fake_noul = lambda *_, **__: {"answers": {"n0": {"noul": 0.9}, "n1": {"noul": 0.8}}}
        cases = [
            ("people", {"type": "query", "intent": "employee_search", "filters": {"skillIds": ["S001"]}, "target": {},
                        "resolved": [{"text": "Java", "field": "skillIds", "standardIds": ["S001"], "status": "linked"}],
                        "expand": ["skill"]}),
            ("similar", {"type": "query", "intent": "similar_experience", "filters": {},
                         "target": {"similarToProjectId": "P0001"}, "resolved": [], "expand": ["project", "role"]}),
            ("aggregate", {"type": "query", "intent": "skill_distribution", "filters": {"domainIds": ["D01"]},
                           "target": {}, "resolved": [], "expand": ["skill"]}),
        ]
        for branch, q in cases:
            with self.subTest(branch=branch):
                with patch.object(agent, "respond", return_value=q), \
                        patch.object(backend, "search", return_value={"candidates": SAMPLE_PEOPLE}), \
                        patch.object(backend, "profile_md", side_effect=lambda eid: SAMPLE_MD if eid == "V014" else f"# 구성원 {eid}\n"), \
                        patch.object(judge, "_cached", side_effect=fake_noul):
                    res = agent.run({"question": "테스트", "askedAt": "2026-12-07"})
                self.assertEqual((res["type"], res["branch"], res["agent"]["repairs"]), ("answer", branch, 0))
                self.assertIsNone(res["agent"]["problem"])


# 실제 BE 응답 (배포 Swagger 모양 그대로, 2026-12-07)
BE_DETAIL = {
    "employeeId": "V001", "name": "유경은", "currentTeam": {"teamId": "T086", "name": "AI Lab1팀"},
    "career": {"totalYears": 12.5, "tenureYears": 3.0},
    "jobSkillsets": [{"jobId": "J05", "skillsetId": "SS14", "level": 3, "careerMonths": 30},
                     {"jobId": "J05", "skillsetId": "SS01", "level": 2, "careerMonths": None}],
    "currentSkills": [{"memberSkillId": "MS132", "standardSkillId": "S001", "proficiency": 3},
                      {"memberSkillId": "MS081", "standardSkillId": None, "proficiency": 2}],
    "participations": [
        {"projectId": "P1036", "clients": [{"clientId": "C60", "name": "쇼박스"}], "domains": [{"domainId": "D09", "name": "미디어/콘텐츠"}],
         "startDate": "2023-01-07", "endDate": "2023-11-12", "isOngoing": False,
         "roles": [{"roleId": "R02", "name": "PL"}, {"roleId": "R01", "name": "PM"}], "skills": [{"skillId": "S031", "name": "CSS"}]},
        {"projectId": "P2000", "clients": [], "domains": [], "startMonth": "2026-06", "isOngoing": True, "roles": [], "skills": []}],
}


class FakeBe:
    """urlopen 대신: 경로별 응답을 돌려주고 받은 요청(주소·메서드·헤더·본문)을 남긴다"""
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.calls.append({"url": url, "method": req.get_method(), "auth": req.get_header("Authorization"),
                           "body": json.loads(req.data) if req.data else None})
        for prefix, out in self.routes.items():
            if url.split("?")[0].endswith(prefix):
                if isinstance(out, Exception):
                    raise out
                if callable(out):                                 # 요청 본문으로 응답을 만듦 (검색: 받은 조건을 applied 로)
                    out = out(self.calls[-1]["body"])
                return _FakeResponse(json.dumps(out).encode("utf-8"))
        raise _http_error(404)


class BackendRealApiTest(unittest.TestCase):
    """BE_BASE_URL 이 있으면 실제 BE API 를 부르고 도구가 쓰는 모양으로 바꾼다 (#141)"""
    def be(self, routes, token="user-token", **env):
        """token: 로그인한 사용자의 /chat 요청처럼 BE 토큰을 넣어 둔다. None 이면 토큰 없는 요청 (#214)"""
        fake = FakeBe(routes)
        patches = [patch.dict(os.environ, {"BE_BASE_URL": "http://be.local/", **env}), patch("urllib.request.urlopen", fake)]
        for x in patches:
            x.start()
            self.addCleanup(x.stop)
        if token is not None:
            t = backend.TOKEN.set(token)
            self.addCleanup(backend.TOKEN.reset, t)
        return fake

    def test_search_converts_detail_and_keeps_be_applied(self):
        fake = self.be({"/employees/search": {"items": [BE_DETAIL], "applied": {"filters": {"skillIds": ["S001"]}, "target": {}},
                                              "unapplied": [{"field": "certificationIds", "reason": "UNSUPPORTED"}], "notes": []}})
        out = backend.search({"skillIds": ["S001"], "certificationIds": ["X"]}, {}, "2026-12-07")
        self.assertEqual(fake.calls[0]["url"], "http://be.local/api/v1/employees/search")
        self.assertEqual((fake.calls[0]["method"], fake.calls[0]["body"]),                         # 기준일도 BE 로 (#138)
                         ("POST", {"filters": {"skillIds": ["S001"], "certificationIds": ["X"]}, "target": {}, "askedAt": "2026-12-07"}))
        p = out["candidates"][0]
        self.assertEqual((p["employeeId"], p["name"], p["careerYears"]), ("V001", "유경은", 12.5))
        self.assertEqual(p["skills"], [{"skillId": "MS132", "proficiency": 3}, {"skillId": "MS081", "proficiency": 2}, {"skillId": "S001"}])   # MS 는 숙련도 (#171)
        self.assertEqual(p["projects"][0], {"projectId": "P1036", "name": None, "roleIds": ["R02", "R01"], "skillIds": ["S031"], "clientIds": ["C60"],
                                            "domainIds": ["D09"], "start": "2023-01-07", "end": "2023-11-12"})
        self.assertEqual((p["projects"][1]["start"], p["projects"][1]["end"]), ("2026-06", None))      # 진행 중 = 종료 없음
        self.assertEqual(p["jobIds"], ["J05"])                                                           # 집계 직무 분포용
        self.assertTrue(out["filtered"])
        self.assertEqual(out["unapplied"], [{"field": "certificationIds", "reason": "UNSUPPORTED"}])

    def test_search_tool_does_not_refilter_and_reports_unapplied(self):
        """BE 가 거른 결과를 그대로 (AI 기준으로 다시 거르지 않음), 못 거른 조건은 notes 로"""
        applied = {"filters": {"skillIds": ["S999"]}, "target": {}}                                # BE 는 못 거른 칸만 빼고 돌려줌
        self.be({"/employees/search": {"items": [BE_DETAIL], "applied": applied,
                                       "unapplied": [{"field": "jobIds", "reason": "UNSUPPORTED"}]}})
        args = {"filters": {"skillIds": ["S999"], "jobIds": ["J01"]}, "target": {}}               # AI 기준이면 0명이지만 BE 결과 그대로
        out = search.run(args, {})
        self.assertEqual((out["status"], [x["employeeId"] for x in out["candidates"]], out["applied"]), ("ok", ["V001"], applied))
        self.assertEqual(out["unapplied"], [{"field": "jobIds", "reason": "UNSUPPORTED"}])
        self.assertIsNone(agent.check({"tool": "search_people", "args": args}, out))              # 못 거른 칸만 빠짐 → 정상
        out["applied"] = {"filters": {}, "target": {}}                                             # 말없이 빠진 조건 → 불일치
        self.assertEqual(agent.check({"tool": "search_people", "args": args}, out), "mismatch")

    def test_search_tool_asks_on_same_name_from_be(self):
        two = [BE_DETAIL, {**BE_DETAIL, "employeeId": "V077"}]
        self.be({"/employees/search": {"items": two, "applied": {}, "unapplied": []}})
        out = search.run({"filters": {}, "target": {"employeeName": "유경은"}}, {})
        self.assertEqual((out["status"], [o["employeeId"] for o in out["ask"]["options"]]), ("ask", ["V001", "V077"]))

    def test_profile_capabilities_holders(self):
        fake = self.be({"/employees/V001/profile": {"employeeId": "V001", "markdown": "# 구성원 V001"},
                        "/employees/V001": BE_DETAIL,
                        "/employees/holders": {"items": [{"employeeId": "V001", "name": "유경은", "level": 3, "careerYears": 12.5},
                                                         {"employeeId": "V002", "level": 2, "careerMonths": 18, "jobGradeId": "G3"},
                                                         {"employeeId": "V003"},
                                                         {"years": 7, "level": 1}]}})       # 범위 밖 익명 (BE #143)
        self.assertEqual(backend.profile_md("V001"), "# 구성원 V001")
        self.assertEqual(backend.capabilities("V001"), {"employeeId": "V001", "careerYears": 12.5,
                                                        "memberSkills": {"MS132": 3, "MS081": 2},
                                                        "skillsets": {"SS14": {"level": 3, "years": 2.5, "jobId": "J05"}, "SS01": {"level": 2, "jobId": "J05"}}})
        self.assertEqual(backend.holders(member_skill_id="MS132"),
                         [{"employeeId": "V001", "name": "유경은", "level": 3, "careerYears": 12.5},
                          {"employeeId": "V002", "level": 2, "grade": "G3", "years": 1.5},
                          {"employeeId": None, "level": 1, "careerYears": 7}])
        self.assertEqual(fake.calls[-1]["url"], "http://be.local/api/v1/employees/holders?memberSkillId=MS132")

    def test_missing_markdown_and_http_errors(self):
        self.be({"/employees/V001/profile": {"employeeId": "V001", "markdown": None},
                 "/employees/V500": _http_error(503), "/employees/V401": _http_error(401)})
        for call, kind in ((lambda: backend.profile_md("V001"), "missing"), (lambda: backend.capabilities("V404"), "missing"),
                           (lambda: backend.capabilities("V500"), "network"), (lambda: backend.capabilities("V401"), "request")):
            with self.subTest(kind=kind):
                with self.assertRaises(backend.BackendError) as ctx:
                    call()
                self.assertEqual(ctx.exception.kind, kind)

    def test_token_from_request(self):
        fake = self.be({"/employees/V001/profile": {"markdown": "md"}}, BE_TOKEN="dev-token")
        backend.profile_md("V001")
        self.assertEqual([c["auth"] for c in fake.calls], ["Bearer user-token"])                 # BE_TOKEN 은 쓰지 않음

    def test_no_user_token_does_not_call_be(self):
        """사용자 토큰이 없으면 BE_TOKEN 이 있어도 BE 를 부르지 않는다 (#214)"""
        fake = self.be({"/employees/V001/profile": {"markdown": "md"}}, token=None, BE_TOKEN="dev-token")
        with self.assertRaises(backend.BackendError) as ctx:
            backend.profile_md("V001")
        self.assertEqual(ctx.exception.kind, "request")
        self.assertEqual(fake.calls, [])

    def test_short_term_support_sends_my_team_and_no_team_notice(self):
        """단기 지원 = 내 팀원만 (myTeam). 질문한 사람에게 팀이 없으면 BE 400 NO_TEAM → NO_TEAM 안내 (#138)"""
        q = {"type": "query", "intent": "short_term_support", "filters": {"skillIds": ["S001"]}, "target": {}, "resolved": [], "expand": []}
        fake = self.be({"/employees/search": _http_error(400, {"code": "NO_TEAM", "detail": "요청자에게 소속된 팀이 없어"})})
        with patch.object(agent, "respond", return_value=q):
            r = agent.run({"question": "다음 달 지원 나갈 팀원", "askedAt": "2026-12-07"})
        self.assertEqual(fake.calls[0]["body"]["filters"], {"skillIds": ["S001"], "myTeam": True})
        self.assertEqual((r["type"], r["status"], r["results"], r["agent"]["repairs"]), ("answer", "NO_TEAM", [], 0))   # BE Answer.status
        self.assertIn("팀이 없어", r["message"])

    def test_chat_header_token_reaches_tools(self):
        """/chat 의 Authorization 이 에이전트 도구 안의 BE 호출까지 간다 (LangGraph 가 다른 스레드에서 돌려도)"""
        import main
        from fastapi.testclient import TestClient
        fake = self.be({"/employees/search": lambda body: {"items": [BE_DETAIL], "applied": body, "unapplied": []},
                        "/employees/V001": BE_DETAIL, "/employees/holders": {"items": [{"employeeId": "V002", "level": 2}]}},
                       token=None)
        q = {"type": "query", "intent": "growth_check", "filters": {"skillIds": ["S001"]}, "target": {"employeeName": "V001"},
             "resolved": [], "expand": []}
        with patch.object(agent, "respond", return_value=q):
            r = TestClient(main.app).post("/api/v1/chat", json={"question": "V001 Java 비교", "askedAt": "2026-12-07"},
                                          headers={"Authorization": "Bearer user-token"}).json()
        self.assertEqual(r["type"], "answer")
        self.assertEqual({c["auth"] for c in fake.calls}, {"Bearer user-token"})
        self.assertIsNone(backend.TOKEN.get())                                                     # 요청이 끝나면 지움


if __name__ == "__main__":
    unittest.main()
