"""#194: 독립 프로세스·서로 다른 순서·짧은 이름 충돌에서도 같은 패키지를 불러온다."""
import ast
import json
from pathlib import Path
import random
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
MODULES = [
    "src.normalize.alias", "src.normalize.judge", "src.normalize.decide", "src.normalize.model_settings",
    "src.preprocess.parser", "src.preprocess.preprocess", "src.preprocess.run", "src.pipeline", "src.standards",
    "src.chatbot.query", "src.chatbot.score", "src.chatbot.evaluate", "src.chatbot.catalog",
    "src.chatbot.aggregate", "src.chatbot.compare", "src.chatbot.agent", "main",
    "eval.judge", "eval.pipeline", "eval.candidates", "eval.compare_models", "eval.llm_baseline",
    "eval.questions", "eval.compare", "eval.recommend", "eval.recommend_reference", "eval.recommend_rules",
    "generator.generate", "generator.to_template", "generator.check",
]


class PackageImportsTest(unittest.TestCase):
    def run_python(self, code):
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_import_orders_do_not_change_search_path_or_load_duplicate_short_names(self):
        for seed in (0, 1, 2):
            modules = list(MODULES)
            random.Random(seed).shuffle(modules)
            with self.subTest(seed=seed):
                self.run_python(
                    "import importlib, sys\n"
                    "before = list(sys.path)\n"
                    f"modules = {modules!r}\n"
                    "for name in modules: importlib.import_module(name)\n"
                    "assert sys.path == before, (before, sys.path)\n"
                    "for name in ('judge', 'parser', 'preprocess', 'pipeline', 'agent', 'query', 'score'):\n"
                    "    module = sys.modules.get(name)\n"
                    "    assert module is None or '/src/' not in str(getattr(module, '__file__', '')), name\n")

    def test_existing_unrelated_short_module_names_do_not_hijack_imports(self):
        self.run_python(
            "import importlib, sys, types\n"
            "names = ('judge', 'parser', 'preprocess', 'pipeline', 'query', 'agent')\n"
            "sentinels = {name: types.ModuleType(name) for name in names}\n"
            "sys.modules.update(sentinels)\n"
            "import main\n"
            "from src.normalize import judge, model_settings\n"
            "from src import pipeline\n"
            "from src import standards\n"
            "from src.chatbot import catalog\n"
            "from eval import judge as evaluation\n"
            "assert pipeline.judge_row is judge.judge_row\n"
            "assert isinstance(pipeline.judge, types.FunctionType)\n"
            "assert evaluation.judge is judge\n"
            "assert judge.models is model_settings.models\n"
            "catalog.names()\n"
            "judge._reused['package-import-test'] = {}\n"
            "sentinels['judge']._reused = {'unrelated': True}\n"
            "standards.clear_caches()\n"
            "assert catalog.names.cache_info().currsize == 0\n"
            "assert not judge._reused\n"
            "assert sentinels['judge']._reused == {'unrelated': True}\n"
            "for name in names: assert sys.modules[name] is sentinels[name]\n")

    def test_no_manual_search_path_mutation_or_bare_internal_imports(self):
        files = [ROOT / "main.py"] + [p for folder in ("src", "eval", "generator", "tests") for p in (ROOT / folder).rglob("*.py")]
        bare = {p.stem for p in files if p.name != "__init__.py"} - {"main"}
        for path in files:
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom):
                    self.assertNotIn(node.module, bare, f"{path}:{node.lineno}")
                elif isinstance(node, ast.Import):
                    for name in node.names:
                        self.assertNotIn(name.name, bare, f"{path}:{node.lineno}")
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    owner = node.func.value
                    mutation = (isinstance(owner, ast.Attribute) and isinstance(owner.value, ast.Name)
                                and owner.value.id == "sys" and owner.attr == "path"
                                and node.func.attr in ("insert", "append", "extend", "remove", "pop", "clear"))
                    self.assertFalse(mutation, f"{path}:{node.lineno}")
                elif isinstance(node, (ast.Assign, ast.AugAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        root = target.value if isinstance(target, ast.Subscript) else target
                        mutation = (isinstance(root, ast.Attribute) and isinstance(root.value, ast.Name)
                                    and root.value.id == "sys" and root.attr == "path")
                        self.assertFalse(mutation, f"{path}:{node.lineno}")

    def test_model_settings_and_alias_use_one_threshold_source(self):
        self.run_python(
            "from unittest.mock import patch\n"
            "from src.normalize import alias, model_settings, judge\n"
            "assert alias.auto_threshold is model_settings.auto_threshold is judge.auto_threshold\n"
            "settings = {'default': 'demo', 'models': {'demo': {'thresholds': {'auto': .6, 'auto_by_type': {'CLIENT': .8}}}}}\n"
            "with patch.object(model_settings, 'models', return_value=settings):\n"
            "    assert alias.auto_threshold('demo', 'ROLE') == .6\n"
            "    assert judge.auto_threshold('demo', 'CLIENT') == .8\n")

    def test_module_cli_entry_points_load_without_api_calls(self):
        modules = ["src.pipeline", "src.preprocess.run", "src.chatbot.agent", "eval.judge", "eval.pipeline",
                   "eval.candidates", "eval.questions", "eval.compare", "eval.alias_batches", "eval.llm_baseline",
                   "eval.recommend_rules", "eval.query_followup_qa", "generator.generate"]
        for name in modules:
            with self.subTest(module=name):
                result = subprocess.run([sys.executable, "-m", name, "--help"], cwd=ROOT,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("usage:", result.stdout)
        result = subprocess.run([sys.executable, "-m", "src.chatbot.agent", "--list"], cwd=ROOT,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(json.loads(result.stdout)), 6)


if __name__ == "__main__":
    unittest.main()
