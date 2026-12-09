"""AI 서버 API (네트워크 없이: Jev는 가짜 답, 별칭은 임시 파일)

    python -m unittest tests/test_api.py
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import main  # noqa: E402
import copy  # noqa: E402

from main import agent, alias, backend, judge, pipeline, standards  # noqa: E402
from preprocess import _standard  # noqa: E402
import preprocess  # noqa: E402

client = TestClient(main.app)
PROFILE = os.path.join(ROOT, "data", "generated", "V072.md")


def fake_call(state, questions, **_):
    """보기 중 첫 번째를 0.95로 고르는 가짜 Jev"""
    first = lambda x: next(iter(x["criteria"]))
    return {"model": "jev", "usage": {}, "answers": {q: {"choice": first(x), "confidence": 0.95, "probabilities": {first(x): 0.95}}
                                                     for q, x in questions.items()}}


class ApiTest(unittest.TestCase):
    def setUp(self):
        judge._reused.clear()
        self.tmp = tempfile.TemporaryDirectory()
        patches = [mock.patch.object(alias, "ALIAS_PATH", os.path.join(self.tmp.name, "aliases.jsonl")),
                   mock.patch.object(judge, "call", side_effect=fake_call)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with open(alias.ALIAS_PATH, "w", encoding="utf-8") as f:     # 사라진 유형의 옛 별칭이 있어도 정규화는 돈다
            f.write('{"type": "CERT_ISSUER", "key": "x", "context": "", "decision": "EXCLUDED", "source": "hr"}\n')
        alias._table.cache_clear()
        self.addCleanup(alias._table.cache_clear)
        self.addCleanup(self.tmp.cleanup)

    def test_health(self):
        self.assertEqual(client.get("/health").json(), {"status": "ok"})          # CI·쿠버네티스 검사와 같은 모양
        self.assertEqual(client.get("/api/v1/health").json()["judgeModel"], judge.model_config()["model"])

    def test_normalize_markdown_and_hr(self):
        with open(PROFILE, encoding="utf-8") as f:
            md = f.read()
        r = client.post("/api/v1/normalize", json={"fileId": "F1", "memberId": "M9", "markdown": md})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual((body["fileId"], body["memberId"]), ("F1", "M9"))       # 요청의 memberId가 MD 제목보다 우선
        m = body["normalized"]["mentions"][0]
        self.assertTrue(m["mentionId"].startswith("F1:") and "standardId" in m and "hrReason" in m)
        mention = body["preprocessed"]["mentions"][0]
        self.assertIn("mentionId", mention)

        role = next(x for x in body["preprocessed"]["mentions"] if x["type"] == "ROLE")
        r = client.post("/api/v1/normalize/hr-decisions", json={"decisions": [
            {"mention": role, "decision": "R05", "decidedBy": "HR001"},
            {"mention": role, "decision": "R999", "decidedBy": "HR001"},
            {"mention": {"mentionId": "x"}, "decision": "R05"}]})
        self.assertEqual({k: v for k, v in r.json().items() if k != "aliases"},
                         {"saved": 1, "skipped": [{"mentionId": role["mentionId"], "reason": "UNKNOWN_ID"},
                                                  {"mentionId": "x", "reason": "BAD_MENTION"}]})
        self.assertEqual([a["standardId"] for a in r.json()["aliases"]], ["R05"])     # 저장한 것만 BE 별칭 행으로
        self.assertEqual(alias.lookup(main.snake(role))["decision"], "R05")      # camelCase로 받은 mention 그대로 다시 찾음

    def test_normalize_errors(self):
        self.assertEqual(client.post("/api/v1/normalize", json={"markdown": "x"}).status_code, 400)
        self.assertEqual(client.post("/api/v1/normalize", json={"fileId": "F", "markdown": "x", "form": {}}).status_code, 400)
        self.assertEqual(client.post("/api/v1/normalize", content=b"{").json()["error"]["code"], "INVALID_INPUT")
        with mock.patch.object(pipeline, "run", side_effect=pipeline.StageError("parse", ValueError("표 깨짐"))):
            r = client.post("/api/v1/normalize", json={"fileId": "F", "markdown": "x"})
        self.assertEqual((r.status_code, r.json()["error"]["code"], r.json()["error"]["stage"]), (422, "PARSE_FAILED", "parse"))
        with mock.patch.object(pipeline, "run", side_effect=pipeline.StageError("judge", RuntimeError("?"))):
            self.assertEqual(client.post("/api/v1/normalize", json={"fileId": "F", "markdown": "x"}).status_code, 500)

    def test_chat(self):
        ok = {"type": "notice", "reason": "OUT_OF_SCOPE"}
        with mock.patch.object(agent, "respond", return_value=ok) as respond:            # 에이전트 해석 단계 (query.respond)
            r = client.post("/api/v1/chat", json={"conversationId": "c", "askedAt": "2026-11-26", "question": "연봉",
                                                  "pending": {"clarifyCount": 1}, "role": "HR"})
            self.assertEqual(respond.call_args[0][0]["pending"], {"clarifyCount": 1})  # pending을 그대로 넘김
            self.assertEqual(respond.call_args[0][0]["role"], "HR")                      # 질문한 사람 역할도
            client.post("/api/v1/chat", json={"askedAt": "2026-11-26", "question": "다음 달", "option": {"label": "다음 달"}, "pending": {}})
            self.assertEqual(respond.call_args[0][0]["option"], {"label": "다음 달"})  # 고른 보기도 그대로
        self.assertEqual(r.json(), ok)
        self.assertEqual(client.post("/api/v1/chat", json={"question": "자바"}).status_code, 400)   # askedAt 없음
        with mock.patch.object(agent, "run", side_effect=RuntimeError("bug")):
            r = client.post("/api/v1/chat", json={"askedAt": "2026-11-26", "question": "자바"})
        self.assertEqual((r.status_code, r.json()["reason"]), (200, "TEMPORARY_ERROR"))   # 응답은 항상 200


class StandardsTest(unittest.TestCase):
    """표준 갱신: BE에서 전체 목록을 가져와 바꾼다 (가져오기는 가짜)"""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        old_path, old_version = preprocess.STANDARD_PATH, standards.VERSION
        patches = [mock.patch.object(standards, "RUNTIME_PATH", os.path.join(self.tmp.name, "standard.json")),
                   mock.patch.object(alias, "ALIAS_PATH", os.path.join(self.tmp.name, "aliases.jsonl")),
                   mock.patch.object(alias, "BE_ALIAS_PATH", os.path.join(self.tmp.name, "be_aliases.json"))]
        for p in patches:
            p.start()
        def restore():
            for p in patches:
                p.stop()
            preprocess.STANDARD_PATH, standards.VERSION = old_path, old_version
            standards.clear_caches()
            self.tmp.cleanup()
        self.addCleanup(restore)
        standards.clear_caches()

    def test_refresh(self):
        new = copy.deepcopy(_standard())
        new["client"].append({"id": "C99", "client": "새고객사", "name": "새고객사"})
        mention = {"mentionId": "F:1:client:0", "type": "CLIENT", "key": "새고객사", "raw": "새고객사", "attrs": {}, "context": {"project": None}}
        hr = lambda: client.post("/api/v1/normalize/hr-decisions", json={"decisions": [{"mention": mention, "decision": "C99"}]}).json()
        self.assertEqual(hr()["skipped"][0]["reason"], "UNKNOWN_ID")                     # 등록 전: AI 목록에 없음

        with mock.patch.object(backend, "standards", return_value={"version": "v2", "standard": new}):
            r = client.post("/api/v1/standards/refresh")
        self.assertEqual((r.status_code, r.json()["version"], r.json()["counts"]["client"]), (200, "v2", 81))
        self.assertEqual(client.get("/api/v1/health").json()["standardVersion"], "v2")
        self.assertEqual(hr()["saved"], 1)                                                  # 갱신 뒤: 새 ID 저장

        broken = {k: v for k, v in new.items() if k != "skill"}
        with mock.patch.object(backend, "standards", return_value={"version": "v3", "standard": broken}):
            r = client.post("/api/v1/standards/refresh")
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (422, "STANDARDS_INVALID"))
        self.assertEqual(standards.VERSION, "v2")                                            # 틀린 목록이면 그대로

    def test_erd_names_and_be_aliases(self):
        """BE가 ERD 테이블·칸 이름 그대로 보내도 받고, entity_alias는 AI 별칭보다 우선 (비활성화는 지움)"""
        erd = copy.deepcopy(_standard())
        erd["certification_master"] = erd.pop("certification")
        tc = erd["tech_category"][0]
        erd["member_skill_catalog"] = [{"id": m["id"], "skill_name": m["skill"], "tech_category_id": tc["id"]} for m in erd.pop("member_skill")]
        for x in erd["project"]:
            x["contract_start_month"], x["contract_end_month"] = x.pop("start_date"), x.pop("end_date")
        erd["skill"][0]["korean_names"] = ["자바"]                                 # S001 Java
        erd["entity_alias"] = [{"entity_type": "ROLE", "alias_text": "인프라SA", "standard_id": "R05", "is_active": True,
                                "created_at": "2026-12-07T10:00:00"}]
        with mock.patch.object(backend, "standards", return_value={"version": "erd1", "standard": erd}):
            r = client.post("/api/v1/standards/refresh")
        self.assertEqual((r.status_code, r.json()["counts"]["member_skill"], r.json()["counts"]["entity_alias"]), (200, len(erd["member_skill_catalog"]), 1))
        std = preprocess._standard()
        self.assertEqual(std["member_skill"][0]["category"], tc["category"])            # 분류 ID → 분류 이름
        self.assertTrue(std["project"][0]["start_date"])
        from candidates import index, key_of
        self.assertEqual(index("SKILL").exact[key_of("SKILL", "자바")], {erd["skill"][0]["id"]})   # 한글 기술명 → 규칙 확정
        role = {"type": "ROLE", "key": key_of("ROLE", "인프라SA"), "context": {}}
        self.assertEqual(alias.lookup(role)["decision"], "R05")                          # BE 별칭
        hit = judge._from_alias({"mention_id": "F:1:role:0", "type": "ROLE"}, alias.lookup(role))   # BE 별칭으로 판정해도 안 터짐
        self.assertEqual((hit["decision"], hit["reason"]), ("R05", "별칭: hr 판정 (2026-12-07T10:00:00)"))

        erd["entity_alias"][0]["is_active"] = False
        alias.save_hr({**role, "raw": "인프라SA", "mention_id": "F:1:role:0"}, "R17")    # AI에만 있는 HR 별칭
        with mock.patch.object(backend, "standards", return_value={"version": "erd2", "standard": erd}):
            client.post("/api/v1/standards/refresh")
        self.assertIsNone(alias.lookup(role))                                            # BE에서 비활성화 → AI 별칭도 안 씀

    def test_be_alias_without_context_applies_to_all_contexts(self):
        """BE는 프로젝트·고객사·팀 HR 별칭을 빈 context_key로 저장 → 문맥 있는 mention에도 적용 (문맥 같은 HR 별칭이 먼저)"""
        std = copy.deepcopy(_standard())
        pid, other = std["project"][0]["id"], std["project"][1]["id"]
        std["entity_alias"] = [{"entity_type": "PROJECT", "alias_text": "차세대 뱅킹", "lookup_key": "차세대뱅킹",
                                "context_key": "", "standard_id": pid, "is_active": True}]
        with mock.patch.object(backend, "standards", return_value={"version": "ctx1", "standard": std}):
            client.post("/api/v1/standards/refresh")
        project = {"type": "PROJECT", "key": "차세대뱅킹", "raw": "차세대 뱅킹", "mention_id": "F:1:project:0", "attrs": {},
                   "context": {"clients": ["카카오뱅크"]}}
        self.assertTrue(alias.context_key(project))                                       # 프로젝트는 문맥이 늘 있음
        self.assertEqual(alias.lookup(project)["decision"], pid)                          # 문맥 없는 BE 별칭으로 찾음

        alias.save(project, other, "jev", 0.99)                                           # 문맥 같은 모델 별칭 < BE HR 별칭
        self.assertEqual(alias.lookup(project)["decision"], pid)
        alias.save_hr(project, other)                                                     # 문맥 같은 HR 별칭이 가장 먼저
        self.assertEqual(alias.lookup(project)["decision"], other)

        std["entity_alias"][0]["is_active"] = False                                       # BE에서 끄면 문맥 상관없이 지움
        with mock.patch.object(backend, "standards", return_value={"version": "ctx2", "standard": std}):
            client.post("/api/v1/standards/refresh")
        self.assertIsNone(alias.lookup(project))

    def test_hr_returns_alias_row(self):
        mention = {"mentionId": "F:1:role:0", "type": "ROLE", "key": "infrasa", "raw": "InfraSA", "attrs": {}, "context": {}}
        r = client.post("/api/v1/normalize/hr-decisions", json={"decisions": [{"mention": mention, "decision": "R05"}]}).json()
        self.assertEqual(r["aliases"], [{"mentionId": "F:1:role:0", "entityType": "ROLE", "aliasText": "InfraSA",
                                         "lookupKey": "infrasa", "contextKey": "", "standardId": "R05"}])   # BE entity_alias에 넣을 값

    def test_not_configured(self):
        with mock.patch.dict(os.environ, {"BE_STANDARDS_URL": ""}):
            r = client.post("/api/v1/standards/refresh")
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (503, "STANDARDS_NOT_CONFIGURED"))

    def test_fetch_failed(self):
        with mock.patch.object(backend, "standards", side_effect=backend.BackendError("network", "타임아웃")):
            r = client.post("/api/v1/standards/refresh")
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (502, "STANDARDS_FETCH_FAILED"))


if __name__ == "__main__":
    unittest.main()
