"""백엔드 호출 모듈(src/chatbot/backend.py)과 backend 를 가짜로 바꿔 끼운 도구·에이전트 테스트.

    python -m unittest tests/test_backend.py
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/chatbot"))
import agent  # noqa: E402
import backend  # noqa: E402
import evidence  # noqa: E402
import judge  # noqa: E402
import search  # noqa: E402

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


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://be.local/standards", code, "err", {}, None)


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
                backend.search({}, "all")
        self.assertEqual(ctx.exception.kind, "missing")

        with self.assertRaises(backend.BackendError) as ctx:
            backend.search({}, "invalid_scope")
        self.assertEqual(ctx.exception.kind, "request")

        with tempfile.TemporaryDirectory() as directory:
            missing_path = Path(directory) / "none.json"
            with patch.dict(os.environ, {"JEVRA_PEOPLE_PATH": str(missing_path)}):
                with self.assertRaises(backend.BackendError) as ctx:
                    backend.search({}, "all")
            self.assertEqual(ctx.exception.kind, "missing")

            path = Path(directory) / "people.json"
            path.write_text(json.dumps({"candidates": SAMPLE_PEOPLE, "teamEmployeeIds": ["V014"]}), encoding="utf-8")
            with patch.dict(os.environ, {"JEVRA_PEOPLE_PATH": str(path)}):
                out = backend.search({"skillIds": ["S001"]}, "my_team")
            self.assertEqual(len(out["candidates"]), 2)
            self.assertEqual(out["teamEmployeeIds"], ["V014"])

            path.write_text("[]", encoding="utf-8")
            with patch.dict(os.environ, {"JEVRA_PEOPLE_PATH": str(path)}):
                with self.assertRaises(backend.BackendError) as ctx:
                    backend.search({}, "all")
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
        mocked.assert_called_once_with({"skillIds": ["S001"]}, "all")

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
                self.assertEqual((res["type"], res["branch"], res["repairs"]), ("answer", branch, 0))
                self.assertIsNone(res["problem"])


if __name__ == "__main__":
    unittest.main()
