"""표준 갱신의 캐시 일관성·실패 복원·동시 요청 (외부 API 없이 임시 파일 사용)."""
import copy
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
import main  # noqa: E402
from src.normalize import alias
from src.chatbot import agent
from src.chatbot import catalog
from src.preprocess import json_store
from src import pipeline
from src.preprocess import preprocess
from src.chatbot import score
from src import standards


class StandardRefreshTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        old_path, old_version = preprocess.STANDARD_PATH, standards.VERSION
        self.patches = [patch.object(standards, "RUNTIME_PATH", os.path.join(self.tmp.name, "standard.json")),
                        patch.object(alias, "BE_ALIAS_PATH", os.path.join(self.tmp.name, "be_aliases.json")),
                        patch.object(alias, "ALIAS_PATH", os.path.join(self.tmp.name, "aliases.jsonl"))]
        for item in self.patches:
            item.start()

        def restore():
            for item in self.patches:
                item.stop()
            preprocess.STANDARD_PATH, standards.VERSION = old_path, old_version
            standards.clear_caches()
            self.tmp.cleanup()

        self.addCleanup(restore)
        standards.clear_caches()
        self.standard = copy.deepcopy(preprocess._standard())

    def data(self, version, decision="R01"):
        std = copy.deepcopy(self.standard)
        std["client"][0]["name"] = version
        std["entity_alias"] = [{"entity_type": "ROLE", "alias_text": "검증별칭", "standard_id": decision}]
        return {"version": version, "standard": std}

    def test_refresh_invalidates_evaluation_relations_without_mutating_input(self):
        old_clients, old_domains = score.project_links()
        data = self.data("v2")
        client = data["standard"]["project_client"][0]
        domain = data["standard"]["project_domain"][0]
        pid, did = client["project_id"], domain["project_id"]
        client["client_id"] = "C99"
        domain["domain_id"] = "D99"
        before = copy.deepcopy(data)
        standards.apply(data)
        clients, domains = score.project_links()
        self.assertIn("C99", clients[pid])
        self.assertNotIn("C99", old_clients[pid])
        self.assertIn("D99", domains[did])
        self.assertNotIn("D99", old_domains[did])
        self.assertEqual(data, before)

    def test_names_are_cached_and_refreshed_with_standard_version(self):
        agent.names.cache_clear()
        original = catalog._standard
        with patch("src.chatbot.catalog._standard", wraps=original) as read:
            first = agent.names()
            self.assertIs(agent.names(), first)
            self.assertEqual(read.call_count, 1)
            standards.apply(self.data("new-client-name"))
            self.assertEqual(agent.names()[self.standard["client"][0]["id"]], "new-client-name")
            self.assertEqual(read.call_count, 2)

    def test_failed_alias_replace_restores_files_state_and_cached_relations(self):
        for existing in (False, True):
            with self.subTest(existing=existing):
                if existing:
                    standards.apply(self.data("v1"))
                old_path, old_version = preprocess.STANDARD_PATH, standards.VERSION
                old_links = score.project_links()
                paths = [standards.RUNTIME_PATH, alias.BE_ALIAS_PATH, standards.RUNTIME_PATH + ".snapshot.json"]
                old_files = {p: Path(p).read_bytes() if Path(p).exists() else None for p in paths}
                replace = os.replace

                def fail_alias(source, target):
                    if target == alias.BE_ALIAS_PATH:
                        raise OSError("alias disk failure")
                    return replace(source, target)

                with patch.object(json_store.os, "replace", side_effect=fail_alias), \
                        self.assertRaises(standards.StandardsError) as caught:
                    standards.apply(self.data("broken", "R02"))
                self.assertEqual(caught.exception.code, "STORE_FAILED")
                self.assertEqual((preprocess.STANDARD_PATH, standards.VERSION), (old_path, old_version))
                self.assertEqual(score.project_links(), old_links)
                for path, content in old_files.items():
                    self.assertEqual(Path(path).read_bytes() if Path(path).exists() else None, content)
                self.assertEqual(set(os.listdir(self.tmp.name)), {Path(p).name for p in paths if Path(p).exists()})

    def test_serialization_failure_keeps_old_generation(self):
        standards.apply(self.data("v1"))
        data = self.data("broken")
        data["standard"]["entity_alias"][0]["unexpected"] = {"not JSON"}
        with self.assertRaises(standards.StandardsError):
            standards.apply(data)
        self.assertEqual(standards.VERSION, "v1")
        self.assertEqual(preprocess._standard()["client"][0]["name"], "v1")

    def test_malformed_standard_keeps_files_version_and_caches(self):
        standards.apply(self.data("v1"))
        before = {p: Path(p).read_bytes() for p in (standards.RUNTIME_PATH, alias.BE_ALIAS_PATH,
                                                  standards.RUNTIME_PATH + ".snapshot.json")}
        for table, field in (("project_domain", "domain_id"), ("project_client", "project_id"),
                             ("tech_category", "id"), ("project", "id")):
            with self.subTest(table=table):
                broken = self.data("v2")
                broken["standard"][table][0].pop(field)
                with self.assertRaises(standards.StandardsError) as caught:
                    standards.apply(broken)
                self.assertEqual(caught.exception.code, "INVALID")
                self.assertEqual(standards.VERSION, "v1")
                self.assertEqual(preprocess._standard()["client"][0]["name"], "v1")
                for path, content in before.items():
                    self.assertEqual(Path(path).read_bytes(), content)

    def test_restart_restores_matching_standard_and_alias_when_backend_fails(self):
        data = self.data("v2", "R99")
        data["standard"]["role"].append({"id": "R99", "name": "신규역할"})
        standards.apply(data)
        # 런타임 파일·별칭이 따로 바뀌어 있어도 단일 저장본을 기준으로 복원한다.
        Path(alias.BE_ALIAS_PATH).write_text("[]")
        preprocess.STANDARD_PATH = str(ROOT / "config" / "standard.yml")
        standards.VERSION = "repo"
        standards.clear_caches()
        with patch.dict(os.environ, {"BE_STANDARDS_URL": "https://example.test"}), \
                patch.object(main.backend, "standards", side_effect=main.backend.BackendError("network", "offline")), \
                self.assertLogs("jevra", level="ERROR"), TestClient(main.app):
            self.assertEqual(standards.VERSION, "v2")
            self.assertIn("R99", alias._ids("ROLE"))
            self.assertEqual(alias.lookup({"type": "ROLE", "key": "검증별칭", "context": {}})["decision"], "R99")

    def test_restart_without_backend_url_still_restores(self):
        standards.apply(self.data("v2"))
        standards.VERSION = "repo"
        with patch.dict(os.environ, {"BE_STANDARDS_URL": ""}), TestClient(main.app):
            self.assertEqual(standards.VERSION, "v2")

    def test_api_reports_store_failure_and_duplicate_form_line(self):
        with patch.object(main.backend, "standards", return_value=self.data("v1")), \
                patch.object(standards, "write_json_files", side_effect=OSError("disk failure")):
            response = TestClient(main.app).post("/api/v1/standards/refresh")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["error"]["code"], "STANDARDS_STORE_FAILED")
        form = {"projects": [{"line": 1, "cells": {}}, {"line": 1, "cells": {}}]}
        response = TestClient(main.app).post("/api/v1/normalize", json={"fileId": "F", "form": form})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "PARSE_FAILED")

    def test_concurrent_refreshes_leave_matching_standard_alias_and_version(self):
        start = threading.Barrier(3)

        def refresh(version, decision):
            start.wait(timeout=5)
            return standards.apply(self.data(version, decision))

        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(refresh, "v1", "R01")
            second = pool.submit(refresh, "v2", "R02")
            start.wait(timeout=5)
            self.assertEqual({first.result(timeout=5)["version"], second.result(timeout=5)["version"]}, {"v1", "v2"})
        with preprocess.standard_snapshot():
            version = standards.VERSION
            self.assertEqual(preprocess._standard()["client"][0]["name"], version)
            with open(standards.RUNTIME_PATH, encoding="utf-8") as stream:
                self.assertEqual(json.load(stream)["client"][0]["name"], version)
            decision = alias.lookup({"type": "ROLE", "key": "검증별칭", "context": {}})["decision"]
            self.assertEqual(decision, "R01" if version == "v1" else "R02")

    def test_inflight_normalization_and_chat_keep_old_version_until_complete(self):
        standards.apply(self.data("v1"))
        for flow in ("normalize", "chat"):
            with self.subTest(flow=flow):
                entered, finish, updating = threading.Event(), threading.Event(), threading.Event()

                def invoke(*args, **kwargs):
                    before = standards.VERSION
                    entered.set()
                    if not finish.wait(timeout=5):
                        raise TimeoutError("test request not released")
                    self.assertEqual(standards.VERSION, before)
                    return {"output": {"member_id": None, "summary": {}, "mentions": []}, "pre": {},
                            "response": {"version": before}}

                def refresh():
                    updating.set()
                    return standards.apply(self.data("v2"))

                graph = pipeline.GRAPH if flow == "normalize" else agent.GRAPH
                call = (lambda: main.normalize({"fileId": "F", "form": {}})) if flow == "normalize" else \
                    (lambda: agent.run({"question": "테스트"}))
                with patch.object(graph, "invoke", side_effect=invoke), ThreadPoolExecutor(2) as pool:
                    request = pool.submit(call)
                    update = None
                    try:
                        self.assertTrue(entered.wait(timeout=5))
                        update = pool.submit(refresh)
                        self.assertTrue(updating.wait(timeout=5))
                        with self.assertRaises(FutureTimeout):
                            update.result(timeout=0.1)
                    finally:
                        finish.set()
                    response = request.result(timeout=5)
                    self.assertEqual(response["standardVersion" if flow == "normalize" else "version"], "v1")
                    self.assertEqual(update.result(timeout=5)["version"], "v2")
                standards.apply(self.data("v1"))

    def test_request_during_file_commit_sees_only_complete_new_generation(self):
        standards.apply(self.data("v1"))
        committing, finish, requested = threading.Event(), threading.Event(), threading.Event()
        replace = os.replace

        def hold_alias(source, target):
            if target == alias.BE_ALIAS_PATH:
                committing.set()
                if not finish.wait(timeout=5):
                    raise TimeoutError("test update not released")
            return replace(source, target)

        def invoke(*args, **kwargs):
            decision = alias.lookup({"type": "ROLE", "key": "검증별칭", "context": {}})["decision"]
            return {"response": (standards.VERSION, preprocess._standard()["client"][0]["name"], decision)}

        def request():
            requested.set()
            return agent.run({"question": "테스트"})

        with patch.object(json_store.os, "replace", side_effect=hold_alias), \
                patch.object(agent.GRAPH, "invoke", side_effect=invoke), ThreadPoolExecutor(2) as pool:
            update = pool.submit(standards.apply, self.data("v2", "R02"))
            try:
                self.assertTrue(committing.wait(timeout=5))
                read = pool.submit(request)
                self.assertTrue(requested.wait(timeout=5))
                with self.assertRaises(FutureTimeout):
                    read.result(timeout=0.1)
            finally:
                finish.set()
            update.result(timeout=5)
            self.assertEqual(read.result(timeout=5), ("v2", "v2", "R02"))

    def test_normal_requests_can_read_concurrently(self):
        together = threading.Barrier(3)

        def read():
            with preprocess.standard_snapshot():
                together.wait(timeout=5)

        with ThreadPoolExecutor(2) as pool:
            reads = [pool.submit(read) for _ in range(2)]
            together.wait(timeout=5)
            for read in reads:
                read.result(timeout=5)


if __name__ == "__main__":
    unittest.main()
