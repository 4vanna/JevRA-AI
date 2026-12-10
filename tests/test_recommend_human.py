"""#188: 순위 구간 표집·블라인드 자료·원본 순위 보존·답변 덮어쓰기 방지."""
import copy
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))
spec = importlib.util.spec_from_file_location("recommend_human", ROOT / "eval/recommend_human.py")
human = importlib.util.module_from_spec(spec)
spec.loader.exec_module(human)


class HumanPackTest(unittest.TestCase):
    def test_sampling_is_reproducible_covers_three_bands_and_keeps_original_rank(self):
        rows = [{"employeeId": f"V{i}", "rank": i, "recommend": 1 - i / 100} for i in range(1, 61)]
        rows.append({"employeeId": "missing", "rank": None})
        before = copy.deepcopy(rows)
        first = human.select(rows, 15, 123)
        self.assertEqual(first, human.select(rows, 15, 123))
        self.assertEqual(len({r["employeeId"] for r in first}), 15)
        for lo, hi in ((1, 20), (21, 40), (41, 60)):
            self.assertEqual(sum(lo <= r["rank"] <= hi for r in first), 5)
        self.assertEqual(rows, before)

    def test_small_pool_keeps_all_scorable_people(self):
        rows = [{"employeeId": "V1", "rank": 1}, {"employeeId": "V2", "rank": 2},
                {"employeeId": "V3", "rank": None}]
        self.assertEqual({r["employeeId"] for r in human.select(rows, 15, 123)}, {"V1", "V2"})

    def test_rater_pack_has_no_system_fields_and_existing_answers_are_preserved(self):
        cases = [{"id": "Q01", "question": "Java 경험자", "candidates": [
            {"id": "Q01-C01", "system": {"employeeId": "V1", "rank": 111, "recommend": 0.321}}]}]
        with tempfile.TemporaryDirectory() as tmp:
            data, output = Path(tmp) / "data", Path(tmp) / "pack"
            (data / "profiles").mkdir(parents=True)
            (data / "profiles/V1.md").write_text("# 구성원 V1\n경력 근거 그대로", encoding="utf-8")
            with patch.object(human, "DATA", str(data)):
                human.write_pack(output, cases, {"commit": "test"})
                rater = output / "raters/template/Q01.md"
                content = rater.read_text(encoding="utf-8")
                self.assertIn("경력 근거 그대로", content)
                self.assertIn("| [Q01-C01](#q01-c01) |  |  |", content)
                self.assertNotIn("0.321", content)
                self.assertNotIn("111", content)
                coordinator = json.loads((output / "coordinator.json").read_text())
                self.assertEqual(coordinator["cases"], cases)
                with zipfile.ZipFile(output / "evaluation-template.zip") as archive:
                    self.assertEqual(set(archive.namelist()), {"README.md", "Q01.md"})
                rater.write_text("평가자가 적은 답", encoding="utf-8")
                with self.assertRaises(ValueError):
                    human.write_pack(output, cases, {})
                self.assertEqual(rater.read_text(encoding="utf-8"), "평가자가 적은 답")


if __name__ == "__main__":
    unittest.main()
