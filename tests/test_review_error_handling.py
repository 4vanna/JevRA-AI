"""#192: 외부 API 없이 캐시 손상·호출 실패·입력 오류·저장 재시도를 재현한다."""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import main
from src.chatbot import agent
from src.normalize import alias
from src.normalize import judge
from src.preprocess import json_store
from src.chatbot import llm
from src.chatbot import query


class LLMCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (patch.object(llm, "CACHE", self.tmp.name),
                  patch.object(llm, "config", return_value=("fake", "fake-model", "https://example.test"))):
            p.start()
            self.addCleanup(p.stop)

    def response(self, content):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            {"choices": [{"message": {"content": content}}]}).encode()
        return response

    def test_corrupt_or_non_object_cache_is_replaced(self):
        with patch.object(llm.urllib.request, "urlopen", return_value=self.response('{"ok": true}')) as post:
            self.assertEqual(llm.llm_json("s", "u"), {"ok": True})
            path = next(Path(self.tmp.name).glob("*.json"))
            for corrupt in ('{"ok":', '[]', '\ufffd'):
                path.write_text(corrupt)
                self.assertEqual(llm.llm_json("s", "u"), {"ok": True})
                self.assertEqual(json.loads(path.read_text()), {"ok": True})
            llm.llm_json("s", "u")
            self.assertEqual(post.call_count, 4)

    def test_none_content_and_empty_choices_become_llm_error(self):
        for response in (self.response(None), self.response("not json")):
            with patch.object(llm.urllib.request, "urlopen", return_value=response), self.assertRaises(llm.LLMError):
                llm.llm_json("s", "u", retries=0)
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

    def test_atomic_replace_failure_leaves_no_partial_cache(self):
        """캐시 쓰기가 실패해도 받은 답은 돌려주고, 반쯤 쓴 캐시 파일은 남지 않는다 (#215)"""
        with patch.object(llm.urllib.request, "urlopen", return_value=self.response('{"ok": true}')), \
                patch.object(json_store.os, "replace", side_effect=OSError("disk full")), \
                self.assertLogs("jevra.llm", level="WARNING"):
            self.assertEqual(llm.llm_json("s", "u", retries=0), {"ok": True})
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])


class ChatErrorsTest(unittest.TestCase):
    def test_interpret_logs_traceback(self):
        with patch.object(agent, "respond", side_effect=RuntimeError("interpret bug")), \
                self.assertLogs("jevra.agent", level="ERROR") as logs:
            result = agent.interpret({"req": {"question": "자바"}})
        self.assertEqual(result["response"]["reason"], "TEMPORARY_ERROR")
        self.assertIn("RuntimeError: interpret bug", logs.output[0])

    def test_clarify_times_out_once_and_uses_fixed_question(self):
        with patch.object(query, "llm_json", side_effect=llm.LLMError("timeout")) as call:
            result = query.clarify_question({"question": "자바", "askedAt": "2026-12-10"}, "purpose")
        self.assertEqual(result, query.CLARIFY["purpose"][0])
        self.assertEqual(call.call_args.kwargs, {"retries": 0, "timeout": 5})

    def test_jev_candidates_use_name_and_fallback(self):
        rows = {"role": [{"id": "R1", "description": "wrong", "name": "정답이름"}]}

        def cached(model, state, questions, retries):
            if model == "primary":
                raise judge.JevError("unavailable")
            return {"answers": {k: {"probabilities": {next(iter(q["criteria"])): 0.9}}
                                for k, q in questions.items()}}

        with patch.object(query, "_standard", return_value=rows), \
                patch.object(judge, "models", return_value={"default": "primary", "fallback": "backup"}), \
                patch.object(judge, "_cached", side_effect=cached) as call:
            self.assertEqual(query.jev_candidates("ROLE", "검색"), {"R1": 0.9})
        self.assertEqual([c.args[0] for c in call.call_args_list], ["primary", "backup", "primary", "backup"])
        self.assertEqual(call.call_args_list[0].args[2]["q"]["criteria"]["o0"], "정답이름")

    def test_jev_failure_is_optional_but_bugs_propagate(self):
        with patch.object(query, "_standard", return_value={"role": [{"id": "R1", "name": "역할"}]}):
            with patch.object(judge, "call", side_effect=judge.JevError("offline")):
                self.assertEqual(query.jev_candidates("ROLE", "검색"), {})
            with patch.object(judge, "call", side_effect=KeyError("bug")), self.assertRaises(KeyError):
                query.jev_candidates("ROLE", "검색")

    def test_bad_requests_fail_before_running_agent(self):
        client = TestClient(main.app)
        invalid = [{"pending": "bad"}, {"option": []}, {"history": {}}, {"history": [None]},
                   {"history": [{"role": "user"}]}, {"history": [{"role": "user", "text": 12}]},
                   {"history": [{"role": "assistant", "text": "답", "query": []}]},
                   {"pending": {"filters": []}}, {"pending": {"clarifyCount": "1"}},
                   {"pending": {"resume": {"query": "bad"}}}, {"option": {"standardId": []}},
                   {"question": {}}, {"askedAt": "2026-02-30"}]
        with patch.object(agent, "run") as run:
            for change in invalid:
                with self.subTest(change=change):
                    response = client.post("/api/v1/chat", json={"question": "자바", "askedAt": "2026-12-10", **change})
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()["error"]["code"], "INVALID_INPUT")
            run.assert_not_called()


class HRStorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = patch.object(alias, "ALIAS_PATH", str(Path(self.tmp.name) / "aliases.jsonl"))
        p.start()
        self.addCleanup(p.stop)
        alias._table.cache_clear()
        self.addCleanup(alias._table.cache_clear)
        self.first = {"mentionId": "F:1", "type": "ROLE", "key": "one", "raw": "one", "context": {}}
        self.second = {**self.first, "mentionId": "F:2", "key": "two"}

    def test_partial_failure_and_retry_do_not_duplicate_saved_decisions(self):
        write = alias.write_bytes_files

        def fail_second(files):
            if b'F:2' in next(iter(files.values())):
                raise OSError("disk full")
            write(files)

        body = {"decisions": [{"mention": self.first, "decision": "R01"},
                              {"mention": self.second, "decision": "R02"}]}
        with patch.object(alias, "write_bytes_files", side_effect=fail_second), self.assertLogs("jevra", level="ERROR"):
            response = main.hr_decisions(body)
        self.assertEqual(response["saved"], 1)
        self.assertEqual(response["skipped"], [{"mentionId": "F:2", "reason": "STORE_FAILED"}])
        self.assertEqual(len(response["aliases"]), 1)
        self.assertEqual(main.hr_decisions(body)["saved"], 2)
        self.assertEqual(len(Path(alias.ALIAS_PATH).read_text().splitlines()), 2)
        self.assertEqual(alias.lookup(main.snake(self.second))["decision"], "R02")

    def test_concurrent_duplicate_hr_saves_and_changed_decision(self):
        mention = main.snake(self.first)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: alias.save_hr(mention, "R01"), range(8)))
        self.assertEqual(len(Path(alias.ALIAS_PATH).read_text().splitlines()), 1)
        alias.save_hr(mention, "R02")
        self.assertEqual(alias.lookup(mention)["decision"], "R02")
        self.assertEqual(len(Path(alias.ALIAS_PATH).read_text().splitlines()), 2)

    def test_repeated_batch_with_same_alias_and_different_mentions_is_idempotent(self):
        body = {"decisions": [{"mention": self.first, "decision": "R01"},
                              {"mention": {**self.first, "mentionId": "F:2"}, "decision": "R02"}]}
        self.assertEqual(main.hr_decisions(body)["saved"], 2)
        self.assertEqual(main.hr_decisions(body)["saved"], 2)
        self.assertEqual(len(Path(alias.ALIAS_PATH).read_text().splitlines()), 2)
        self.assertEqual(alias.lookup(main.snake(self.first))["decision"], "R02")


if __name__ == "__main__":
    unittest.main()
