"""Factual tool contract tests; no keys or model calls."""
import json
from pathlib import Path
import tempfile
import unittest

import yaml

from prototype.data import Catalog


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.profiles = root / "profiles"
        self.profiles.mkdir()
        self.graph = root / "graph.json"
        self.standard = root / "standard.yml"
        std = {
            "skill": [{"id": "S001", "skill": "Java"}, {"id": "S003", "skill": "JavaScript"}, {"id": "S443", "skill": "Apache Kafka"}],
            "member_skill": [{"id": "MS132", "skill": "Java"}, {"id": "MS124", "skill": "Kafka"}],
            "domain": [{"id": "D07", "domain": "제1금융"}, {"id": "D08", "domain": "제2금융"}, {"id": "D01", "domain": "통신"}],
            "client": [{"id": "C17", "client": "신한은행", "english_abbreviation": "SHINHAN"}],
            "job": [{"id": "J05", "job": "Software Development"}],
            "role": [{"id": "R06", "role": "AA"}], "team": [{"id": "T001", "team": "AI Lab"}],
        }
        self.standard.write_text(yaml.safe_dump(std, allow_unicode=True), encoding="utf-8")
        nodes = [
            {"id": "e1", "labels": ["Employee"], "properties": {"employeeId": "V001", "name": "A", "careerYears": 10, "jobIds": ["J05"], "teamIds": ["T001"]}},
            {"id": "e2", "labels": ["Employee"], "properties": {"employeeId": "V002", "name": "B", "careerYears": 5}},
            {"id": "e3", "labels": ["Employee"], "properties": {"employeeId": "V003", "name": "C", "careerYears": 12}},
            {"id": "e4", "labels": ["Employee"], "properties": {"employeeId": "V004", "name": "D", "careerYears": 2}},
            {"id": "s1", "labels": ["Skill"], "properties": {"memberSkillId": "MS132", "name": "Java"}},
            {"id": "s2", "labels": ["Skill"], "properties": {"memberSkillId": "MS124", "name": "Kafka"}},
            {"id": "p1", "labels": ["Project"], "properties": {"projectId": "P0001", "name": "은행 결제 시스템", "domainIds": ["D07"]}},
            {"id": "p2", "labels": ["Project"], "properties": {"projectId": "P0002", "name": "금융 정산", "domainIds": ["D08"]}},
            {"id": "p3", "labels": ["Project"], "properties": {"projectId": "P0003", "name": "통신 플랫폼", "domainIds": ["D01"]}},
            {"id": "c1", "labels": ["Client"], "properties": {"clientId": "C17", "name": "신한은행"}},
        ]
        links = [
            {"id": "h1", "source": "e1", "target": "s1", "type": "HAS_SKILL", "properties": {}},
            {"id": "h2", "source": "e1", "target": "s2", "type": "HAS_SKILL", "properties": {}},
            {"id": "f1", "source": "p1", "target": "c1", "type": "FOR_CLIENT", "properties": {}},
            {"id": "a1", "source": "e1", "target": "p1", "type": "PARTICIPATED_IN", "properties": {"skillIds": ["S001"], "roles": ["R06"], "startDate": "2025-01-01", "endDate": "2025-12-31"}},
            {"id": "a2", "source": "e1", "target": "p2", "type": "PARTICIPATED_IN", "properties": {"skillIds": ["S443"], "roles": [], "startDate": "2024-01-01", "endDate": "2024-12-31"}},
            {"id": "a3", "source": "e2", "target": "p1", "type": "PARTICIPATED_IN", "properties": {"skillIds": ["S001"], "roles": [], "startDate": "2026-01-01", "endDate": "2026-12-31"}},
            {"id": "a4", "source": "e3", "target": "p3", "type": "PARTICIPATED_IN", "properties": {"skillIds": ["S003"], "roles": [], "startDate": "2025-01-01", "endDate": None}},
        ]
        self.graph.write_text(json.dumps({"nodes": nodes, "links": links}), encoding="utf-8")
        for eid in ("V001", "V002", "V003", "V004"):
            (self.profiles / f"{eid}.md").write_text(
                f"# 구성원 {eid}\n## 프로젝트 수행이력\n| 프로젝트 | 기술 | 역할 |\n| 은행 결제 시스템 | Java | 핵심 설계 |\n", encoding="utf-8")
        self.catalog = Catalog(self.graph, self.profiles, self.standard)

    def test_skill_aliases_merge_usage_and_possession_without_javascript(self):
        self.assertEqual(self.catalog.search({"skills": ["Java"]})["candidateIds"], ["V001", "V002"])
        self.assertEqual(self.catalog.search({"skills": ["자바"]})["candidateIds"], ["V001", "V002"])
        self.assertEqual(self.catalog.search({"skills": ["JavaScript"]})["candidateIds"], ["V003"])
        self.assertEqual(self.catalog.search({"skills": ["Java", "카프카"]})["candidateIds"], ["V001"])

    def test_broad_finance_and_client_alias_and_category_intersection(self):
        self.assertEqual(self.catalog.search({"domains": ["금융"]})["candidateIds"], ["V001", "V002"])
        self.assertEqual(self.catalog.search({"clients": ["SHINHAN"], "roles": ["AA"], "jobs": ["개발자"], "teams": ["AI Lab"]})["candidateIds"], ["V001"])
        self.assertEqual(self.catalog.search({"domains": ["통신"], "skills": ["Java"]})["total"], 0)

    def test_scope_empty_never_falls_back_to_everyone_and_unknown_ids_fail(self):
        self.assertEqual(self.catalog.search({}, candidate_ids=[])["total"], 0)
        self.assertEqual(self.catalog.search({"skills": ["Java"]}, candidate_ids=["V002"])["candidateIds"], ["V002"])
        with self.assertRaisesRegex(ValueError, "employeeId"):
            self.catalog.search({}, candidate_ids=["neo-internal-id"])
        with self.assertRaises(ValueError):
            self.catalog.markdown("../../secret")

    def test_unknown_filter_is_not_silently_removed(self):
        result = self.catalog.search({"skills": ["UnknownTechnology"]})
        self.assertEqual(result["total"], 0)
        self.assertIn("조건을 제거하지 않고", result["notes"][0])
        with self.assertRaisesRegex(ValueError, "지원하지 않는"):
            self.catalog.search({"inventedField": []})

    def test_availability_is_estimate_with_unknown_excluded(self):
        result = self.catalog.search({"availabilityMonth": "2026-05"})
        self.assertEqual(result["candidateIds"], ["V001"])
        self.assertTrue(any("추정" in note for note in result["notes"]))
        self.assertTrue(any("2명" in note for note in result["notes"]))
        for invalid in ("2026-13", "202605", "May"):
            with self.assertRaises(ValueError):
                self.catalog.search({"availabilityMonth": invalid})

    def test_search_returns_every_match_by_default(self):
        result = self.catalog.search({})
        self.assertEqual(result["candidateIds"], ["V001", "V002", "V003", "V004"])
        self.assertFalse(result["truncated"])

    def test_project_count_counts_distinct_projects_matching_every_term(self):
        self.assertEqual(self.catalog.project_count("V001", {"domains": ["금융"]}), 2)
        self.assertEqual(self.catalog.project_count("V001", {"skills": ["Java"], "domains": ["금융"]}), 1)
        self.assertEqual(self.catalog.project_count("V001", {"clients": ["신한은행"]}), 1)
        self.assertEqual(self.catalog.project_count("V003", {"domains": ["금융"]}), 0)
        for match in ({}, {"skills": ["없는기술"]}, {"teams": ["AI Lab"]}):
            with self.assertRaises(ValueError):
                self.catalog.project_count("V001", match)

    def test_terms_outside_the_standard_are_matched_in_project_names(self):
        # "결제" is not a standard skill/domain; it lives only in project names.
        self.assertEqual(self.catalog.project_count("V001", {"skills": ["Java"], "keywords": ["결제"]}), 1)
        self.assertEqual(self.catalog.project_count("V001", {"domains": ["결제"]}), 1)
        self.assertEqual(self.catalog.project_count("V003", {"keywords": ["결제"]}), 0)
        with self.assertRaises(ValueError):
            self.catalog.project_count("V001", {"keywords": ["어디에도없는말"]})

    def test_project_count_can_require_a_role_in_the_same_project(self):
        # "설계" maps to design roles such as AA; the role must be on the same participation.
        self.assertEqual(self.catalog.project_count("V001", {"skills": ["Java"], "roles": ["AA"]}), 1)
        self.assertEqual(self.catalog.project_count("V002", {"skills": ["Java"], "roles": ["AA"]}), 0)

    def test_search_filters_by_project_name_keywords(self):
        self.assertEqual(self.catalog.search({"keywords": ["결제"]})["candidateIds"], ["V001", "V002"])
        self.assertEqual(self.catalog.search({"skills": ["Kafka"], "keywords": ["결제"]})["candidateIds"], ["V001"])
        self.assertEqual(self.catalog.search({"keywords": ["어디에도없는말"]})["candidateIds"], [])

    def test_existence_uses_the_same_basis_as_search(self):
        # Holding the skill counts, like search does, even without a project using it.
        self.catalog._skills["V004"].add("MS124")
        self.assertIn("V004", self.catalog.search({"skills": ["Kafka"]})["candidateIds"])
        self.assertTrue(self.catalog.has_experience("V004", {"skills": ["Kafka"]}))
        self.assertEqual(self.catalog.project_count("V004", {"skills": ["Kafka"]}), 0)
        self.assertTrue(self.catalog.has_experience("V001", {"skills": ["Java"], "keywords": ["결제"]}))
        self.assertFalse(self.catalog.has_experience("V003", {"keywords": ["결제"]}))

    def test_truncation_total_and_minimum_career(self):
        result = self.catalog.search({}, limit=2)
        self.assertEqual(result["total"], 4)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["candidateIds"], ["V001", "V002"])
        self.assertIn("직원 ID 순", result["notes"][0])
        self.assertEqual(self.catalog.search({"minCareerYears": 10})["candidateIds"], ["V001", "V003"])
        with self.assertRaises(ValueError):
            self.catalog.search({}, limit=0)
        with self.assertRaises(ValueError):
            self.catalog.search({"minCareerYears": float("nan")})

    def test_aggregate_counts_unique_people_and_does_not_truncate_before_counting(self):
        result = self.catalog.aggregate("skill")
        rows = {r["name"]: r for r in result["rows"]}
        self.assertEqual(result["totalEmployees"], 4)
        self.assertEqual(rows["Java"]["count"], 2)  # HAS_SKILL + use still one person
        self.assertEqual(rows["Kafka"]["count"], 1)  # Apache/member name merged
        domains = self.catalog.aggregate("domain", filters={"skills": ["Java"]})
        self.assertEqual(domains["totalEmployees"], 2)
        self.assertEqual(next(r["count"] for r in domains["rows"] if r["name"] == "제1금융"), 2)
        self.assertEqual(self.catalog.aggregate("skill", employee_ids=[])["rows"], [])

    def test_evidence_refs_are_traceable_to_md_and_graph(self):
        result = self.catalog.evidence("V001", "Java 결제 설계")
        self.assertLessEqual(len(result["text"]), 16000)
        self.assertTrue(result["profileAvailable"])
        self.assertIn("profile:V001:L4", result["refs"])
        self.assertIn("graph:a1", result["refs"])
        for row in result["profileExcerpt"]:
            self.assertEqual(row["text"], self.catalog.markdown("V001").splitlines()[row["line"] - 1])
        self.assertIn("임의 연결하지", result["notes"][0])

    def test_evidence_puts_held_skills_first_then_projects_regardless_of_word_overlap(self):
        # Many project rows share generic words with the question; the held-skill row must still reach Jev.
        rows = "\n".join(f"| Java 결제 경험 사용 {i} | 금융 | 은행 | 개발 | 성과 | - | Java | 2020 | 2021 |" for i in range(80))
        (self.profiles / "V002.md").write_text(
            "# 구성원 V002\n## 프로필\n| 전체 경력 | 5년 |\n## 프로젝트 수행이력\n"
            "| 프로젝트 | 도메인 | 고객사 | 수행역할 | 주요성과 | 고객커버범위 | 보유기술 | 시작일 | 종료일 |\n" + rows +
            "\n## 보유역량 및 기술\n### 보유기술\n| 분류 | 기술 | 숙련도 |\n| 백엔드 개발_메시징 | Kafka | 상 |\n", encoding="utf-8")
        text = self.catalog.evidence("V002", "Java 결제 경험 Kafka 사용 경험이 있는 사람")["text"]
        self.assertIn("| 백엔드 개발_메시징 | Kafka | 상 |", text)
        self.assertLess(text.index("Kafka | 상"), text.index("Java 결제 경험 사용 0"))
        self.assertLessEqual(len(text), 16000)

    def test_missing_md_is_empty_but_mismatched_person_is_error(self):
        (self.profiles / "V004.md").unlink()
        self.assertEqual(self.catalog.markdown("V004"), "")
        self.assertFalse(self.catalog.evidence("V004")["profileAvailable"])
        (self.profiles / "V003.md").write_text("# 구성원 V999\nwrong profile", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "일치하지"):
            self.catalog.markdown("V003")

    def test_project_query_matches_within_one_record(self):
        self.assertEqual(self.catalog.search({"projectQuery": "결제 Java"})["total"], 4)
        self.assertEqual(self.catalog.search({"projectQuery": "결제 Kafka"})["total"], 0)


class ProvidedDataTest(unittest.TestCase):
    def test_export_join_and_profiles(self):
        graph = Path("/Users/choseonjeong/Downloads/graph-export.json")
        if not graph.is_file():
            self.skipTest("provided local graph unavailable")
        catalog = Catalog()
        self.assertEqual(len(catalog.ids), 200)
        self.assertEqual(len(catalog.nodes), 2073)
        self.assertEqual(len(catalog.links), 9042)
        java = catalog.search({"skills": ["자바"]}, limit=30)
        self.assertGreater(java["total"], 0)
        self.assertEqual(java["total"], catalog.search({"skills": ["Java"]}, limit=30)["total"])
        self.assertTrue(catalog.markdown("V113").startswith("# 구성원 V113"))
        evidence = catalog.evidence("V113", "Java 금융 설계")
        self.assertLessEqual(len(evidence["text"]), 16000)
        self.assertGreater(len(evidence["refs"]), 0)
        distribution = catalog.aggregate("domain")
        self.assertEqual(distribution["totalEmployees"], 200)
        self.assertTrue(all(row["count"] <= 200 for row in distribution["rows"]))


if __name__ == "__main__":
    unittest.main()
