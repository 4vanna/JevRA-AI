"""호출 전 규칙·키 (네트워크 없이)

    python -m unittest tests/test_rules.py
"""
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "preprocess"))
sys.path.insert(0, os.path.join(ROOT, "src", "normalize"))
import candidates as C  # noqa: E402
from preprocess import make_key, preprocess_skill  # noqa: E402


def team(raw, start):
    return C.resolve({"type": "TEAM", "key": make_key(raw), "context": {"start": start}, "attrs": {}, "raw": raw})


class RuleTest(unittest.TestCase):
    def test_skill_version(self):
        self.assertEqual(preprocess_skill("Java 8")["key"], "java")             # 버전은 뗀다
        self.assertEqual(preprocess_skill("AhnLab V3")["key"], "ahnlabv3")     # 숫자까지 표준 이름이면 유지
        self.assertNotEqual(preprocess_skill("AhnLab V3")["key"], preprocess_skill("AhnLab")["key"])

    def test_team_unit_drop(self):
        # 단위만 다른 팀(Smart교통사업담당 2012 / Smart교통사업팀 2013) → 발령 연도로 하나
        self.assertEqual(team("Smart교통사업", "2012-05")["decision"], "T039")
        self.assertEqual(team("Smart교통사업", "2013-05")["decision"], "T043")
        self.assertEqual(team("공공사업 제1팀", "2020-01")["decision"], "T007")
        self.assertIsNone(team("Smart교통사업", "2020-05")["decision"])        # 그해 쓰인 팀 없음 → Jev


class ProjectYearTest(unittest.TestCase):
    def test_year_conflict(self):
        m = lambda year, start, end: {"raw": "", "attrs": {"year": year}, "context": {"start": start, "end": end}}
        self.assertFalse(C.year_conflict(m(2024, "2024-07", "2024-12")))   # 같은 해
        self.assertFalse(C.year_conflict(m(2023, "2024-07", "2024-12")))   # 1년 차이는 허용
        self.assertTrue(C.year_conflict(m(2022, "2024-07", "2024-12")))    # 2년 이상 → 판단 불가
        self.assertFalse(C.year_conflict(m(None, "2024-07", "2024-12")))   # 연도 없음


if __name__ == "__main__":
    unittest.main()
