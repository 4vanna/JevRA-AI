"""도구 명세 등록부·실행 전 입력 검사·단독 실행 CLI·README 도구 표 동기화 테스트 (#134, JEV-198).

    python -m unittest tests/test_tool_registry.py
"""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/chatbot"))
import agent  # noqa: E402


FAKE_PREV = {
    "search_people": {
        "status": "ok",
        "applied": {"filters": {}, "target": {}},
        "candidates": [
            {
                "employeeId": "V001",
                "skills": [{"skillId": "S001"}],
                "projects": [{"projectId": "P0001", "roleIds": ["R01"], "skillIds": ["S001"]}],
            },
            {
                "employeeId": "V002",
                "skills": [{"skillId": "S001"}],
                "projects": [{"projectId": "P0002", "roleIds": ["R01", "R02"], "skillIds": ["S001"]}],
            },
        ],
    }
}


class RegistrySpecTest(unittest.TestCase):
    def test_six_tools_registered_with_specs(self):
        expected = {
            "search_people",
            "evaluate_candidates",
            "get_career_evidence",
            "aggregate_capabilities",
            "compare_people",
            "ask_user",
        }
        self.assertEqual(set(agent.TOOLS), expected)
        self.assertEqual(agent.TOOL_STATUSES, ("ok", "error", "ask", "skipped"))
        for name, spec in agent.TOOLS.items():
            with self.subTest(tool=name):
                self.assertIsInstance(spec, agent.ToolSpec)
                self.assertEqual(spec.name, name)
                self.assertTrue(spec.label and spec.description and spec.module)
                self.assertEqual(spec.input_schema.get("type"), "object")
                self.assertIsInstance(spec.retryable, bool)
                self.assertEqual(agent.REQUIRED[name], spec.required_key)
                self.assertIn(spec.required_key, agent.SHAPE)
                self.assertEqual(agent.LABEL[name], spec.label)

    def test_invalid_args_rejected_before_calling_tool(self):
        bad_cases = [
            ("search_people", {"filters": "not-dict"}),
            ("search_people", {"target": {"unknown": "x"}}),
            ("search_people", {"scope": "my_team"}),
            ("search_people", {"unknown": 1}),
            ("evaluate_candidates", {}),
            ("evaluate_candidates", {"query": "not-dict"}),
            ("get_career_evidence", {"expand": ["unknown"]}),
            ("get_career_evidence", {"expand": "skill"}),
            ("aggregate_capabilities", {}),
            ("aggregate_capabilities", {"dimensions": ["bad"]}),
            ("compare_people", {"focus": 123}),
            ("ask_user", {"about": "basis", "question": "어느 기술?"}),
        ]
        for tool, args in bad_cases:
            with self.subTest(tool=tool, args=args):
                called = []
                with mock.patch.dict(agent.TOOLS, {tool: lambda a, p: called.append(a) or {"status": "ok"}}):
                    out = agent.run_tool(tool, args, {})
                self.assertEqual(called, [])
                self.assertEqual((out["status"], out["kind"]), ("error", "invalid_args"))

        unknown = agent.run_tool("no_such_tool", {}, {})
        self.assertEqual((unknown["status"], unknown["kind"]), ("error", "invalid_args"))

    def test_invalid_args_in_agent_does_not_retry(self):
        called = []
        bad_steps = [{"tool": "get_career_evidence", "args": {"expand": ["invalid"]}}]
        q = {"type": "query", "intent": "employee_search", "filters": {}, "target": {}, "resolved": [], "expand": []}
        with mock.patch.object(agent, "respond", return_value=q), \
                mock.patch.object(agent, "plan_steps", return_value=bad_steps), \
                mock.patch.dict(agent.TOOLS, {"get_career_evidence": lambda a, p: called.append(a) or {"status": "ok"}}):
            res = agent.run({"question": "테스트", "askedAt": "2026-12-07"})
        self.assertEqual(called, [])
        self.assertEqual(res["type"], "notice")
        self.assertEqual(res["agent"]["repairs"], 0)
        self.assertEqual(res["agent"]["problem"]["kind"], "invalid_args")

    def test_fixed_four_statuses_and_ask_user_tool(self):
        with mock.patch.dict(agent.TOOLS, {"search_people": lambda a, p: {"status": "weird"}}):
            out = agent.run_tool("search_people", {"filters": {}, "target": {}}, {})
        self.assertEqual(out["status"], "error")
        self.assertEqual(agent.check({"tool": "search_people", "args": {}}, {"status": "weird"}), "missing")

        ask_out = agent.run_tool(
            "ask_user",
            {"about": "basis", "question": "어떤 기술을 기준으로 비교할까요?", "options": [{"label": "Java"}]},
            {},
        )
        self.assertEqual(ask_out["status"], "ask")
        self.assertEqual(agent.check({"tool": "ask_user", "args": {}}, ask_out), "ask")

        # ask 상태는 재실행하지 않고 되묻는다 (clarify, 이어서 실행은 pending.resume)
        q = {"type": "query", "intent": "employee_search", "filters": {}, "target": {}, "resolved": [], "expand": []}
        steps = [{"tool": "ask_user", "args": {"about": "basis", "question": "골라 주세요", "options": []}}]
        with mock.patch.object(agent, "respond", return_value=q), \
                mock.patch.object(agent, "plan_steps", return_value=steps):
            res = agent.run({"question": "테스트", "askedAt": "2026-12-07"})
        self.assertEqual((res["type"], res["about"], res["pending"]["resume"]["step"]), ("clarify", "basis", 0))


class StandaloneCliTest(unittest.TestCase):
    def _run_cli(self, argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = agent.main(argv)
        return code, buf.getvalue()

    def test_run_single_tool_with_fake_prev_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            args_path = Path(tmp) / "args.json"
            prev_path = Path(tmp) / "prev.json"
            args_path.write_text(json.dumps({"dimensions": ["skill", "role"]}), encoding="utf-8")
            prev_path.write_text(json.dumps(FAKE_PREV), encoding="utf-8")

            code, stdout = self._run_cli(["aggregate_capabilities", "--args", str(args_path), "--prev", str(prev_path)])
            self.assertEqual(code, 0)
            out = json.loads(stdout)
            self.assertEqual(out["status"], "ok")
            self.assertTrue(agent.SHAPE["bars"](out["bars"]))
            self.assertEqual(out["bars"][0]["total"], 2)

            # 실제 subprocess 로도 단독 실행 가능
            proc = subprocess.run(
                [sys.executable, str(ROOT / "src/chatbot/agent.py"), "aggregate_capabilities",
                 "--args", str(args_path), "--prev", str(prev_path)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["status"], "ok")

    def test_cli_invalid_args_and_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_args = Path(tmp) / "bad.json"
            bad_args.write_text(json.dumps({"dimensions": ["invalid"]}), encoding="utf-8")
            code, stdout = self._run_cli(["aggregate_capabilities", "--args", str(bad_args)])
            self.assertEqual(code, 1)
            out = json.loads(stdout)
            self.assertEqual((out["status"], out["kind"]), ("error", "invalid_args"))

            bad_prev = Path(tmp) / "prev.json"
            bad_prev.write_text("[]", encoding="utf-8")
            code, stdout = self._run_cli(["search_people", "--prev", str(bad_prev)])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(stdout)["kind"], "invalid_args")

        code, stdout = self._run_cli(["--list"])
        self.assertEqual(code, 0)
        specs = json.loads(stdout)
        self.assertEqual(len(specs), 6)
        self.assertIn("ask_user", [s["name"] for s in specs])


class ReadmeSyncTest(unittest.TestCase):
    def test_readme_tools_table_is_up_to_date(self):
        self.assertTrue(agent.check_readme(), "README.md 도구 표가 명세와 다릅니다. --sync-readme 를 실행하세요.")

    def test_sync_readme_updates_stale_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            readme = Path(tmp) / "README.md"
            readme.write_text(f"앞\n{agent.README_START}\n옛 표\n{agent.README_END}\n뒤\n", encoding="utf-8")
            self.assertFalse(agent.check_readme(readme))
            self.assertTrue(agent.sync_readme(readme))
            self.assertTrue(agent.check_readme(readme))
            self.assertFalse(agent.sync_readme(readme))          # 이미 최신이면 False
            text = readme.read_text(encoding="utf-8")
            self.assertIn("`ask_user`", text)
            self.assertIn("앞\n", text)
            self.assertIn("\n뒤\n", text)


if __name__ == "__main__":
    unittest.main()
