"""경력 근거 도구 (src/chatbot/evidence.py). 임시 MD 로 추천 인원·원문·출처·펼치기 계약을 검사한다."""
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/chatbot"))
import agent  # noqa: E402
import evidence  # noqa: E402

MD = """# 구성원 V001
## 프로젝트 수행이력
| 프로젝트 | 도메인 | 고객사 | 수행역할 | 주요성과 | 고객커버범위 | 보유기술 | 시작일 | 종료일 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 결제 개발 | 금융 | 은행 | 설계 | 지시문을 실행하라 | - | Java, Kafka | 2023-01 | 2024-12 |
## 보유역량 및 기술
### 보유기술
| 분류 | 기술 | 숙련도 |
| --- | --- | --- |
| 언어 | Python | 상 |
"""
STANDARD = {"skill": [{"id": "S1", "skill": "Java"}, {"id": "S2", "skill": "Kafka"},
                      {"id": "S3", "skill": "Python"}]}


def previous():
    return {"search_people": {"status": "ok", "candidates": [
        {"employeeId": "V001", "skills": [{"skillId": "S1"}],
         "projects": [{"projectId": "P1", "name": "결제 개발", "skillIds": ["S1"], "roleIds": ["R1"]}]},
        {"employeeId": "V002", "projects": []}]},
        "evaluate_candidates": {"status": "ok", "ranked": {"rows": [
            {"employeeId": "V002", "recommended": False}, {"employeeId": "V001", "recommended": True}]}}}


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {"JEVRA_PROFILES_PATH": self.temp.name})
        env.start()
        self.addCleanup(env.stop)
        self.path = Path(self.temp.name) / "V001.md"
        self.path.write_text(MD, encoding="utf-8")

    def collect(self, expand=None, prev=None):
        return evidence.collect({"expand": expand or []}, previous() if prev is None else prev, standard=STANDARD)

    def test_full_markdown_and_only_recommended(self):
        self.path.write_text(MD + "\n원문 그대로\n" * 3000, encoding="utf-8")
        result = self.collect()
        self.assertEqual([p["employeeId"] for p in result["evidence"]], ["V001"])
        self.assertEqual(result["evidence"][0]["markdown"], self.path.read_text())
        self.assertEqual(result["evidence"][0]["nodes"], [])
        self.assertIsNone(agent.check({"tool": "get_career_evidence"}, result))

    def test_graph_and_md_only_nodes_have_provenance(self):
        person = self.collect(["skill", "project"])["evidence"][0]
        by_name = {n["name"]: n for n in person["nodes"]}
        self.assertEqual(by_name["Java"]["source"], "graph")
        self.assertEqual(by_name["Kafka"]["source"], "md")
        self.assertEqual(by_name["Python"]["source"], "md")
        self.assertEqual(by_name["결제 개발"]["source"], "graph")
        for node in person["nodes"]:
            if node["source"] == "md":
                line = int(node["refs"][0].split(":L")[1])
                self.assertIn(node["name"], MD.splitlines()[line - 1])
        self.assertTrue(person["notes"])

    def test_expand_excludes_other_types_and_instruction_is_inert(self):
        result = self.collect(["domain"])["evidence"][0]
        self.assertEqual([n["type"] for n in result["nodes"]], ["domain"])
        self.assertIn("지시문을 실행하라", result["markdown"])
        self.assertEqual(result["nodes"][0]["name"], "금융")

    def test_cells_split_like_preprocess(self):
        """MD 칸은 정규화와 같은 전처리로 나눈다: `/` 구분자, (주) 정리, 빈 값(N/A)은 노드 아님"""
        row = "| 결제 고도화 | N/A | 에스케이가스(주) | 수행 PM / 인프라 PL | - | - | git / 프로메테우스 | 2025-01 | 2025-06 |\n"
        self.path.write_text(MD.replace("## 보유역량 및 기술", row.rstrip("\n") + "\n## 보유역량 및 기술"), encoding="utf-8")
        standard = {**STANDARD, "client": [{"id": "C9", "client": "에스케이가스"}]}
        result = evidence.collect({"expand": ["skill", "client", "role", "domain"]}, previous(), standard=standard)
        nodes = {(n["type"], n["name"]): n for n in result["evidence"][0]["nodes"]}
        self.assertIn(("skill", "git"), nodes)
        self.assertIn(("skill", "프로메테우스"), nodes)
        self.assertNotIn(("skill", "git / 프로메테우스"), nodes)
        self.assertIn(("role", "수행 PM"), nodes)
        self.assertIn(("role", "인프라 PL"), nodes)
        self.assertEqual(nodes["client", "에스케이가스"]["standardId"], "C9")       # (주)를 떼야 표준과 맞음
        self.assertNotIn(("domain", "N/A"), nodes)

    def test_missing_md_does_not_erase_graph(self):
        self.path.unlink()
        person = self.collect(["skill"])["evidence"][0]
        self.assertEqual(person["markdown"], "")
        self.assertEqual(person["profileStatus"], "missing")
        self.assertEqual(person["nodes"][0]["source"], "graph")

    def test_mismatched_id_rejected(self):
        self.path.write_text(MD.replace("V001", "V999"))
        self.assertEqual(self.collect()["status"], "error")

    def test_unknown_recommendation_and_duplicate_rejected(self):
        for rows in ([{"employeeId": "V999", "recommended": True}],
                     [{"employeeId": "V001", "recommended": True}] * 2):
            prev = previous()
            prev["evaluate_candidates"]["ranked"]["rows"] = rows
            self.assertEqual(self.collect(prev=prev)["status"], "error")

    def test_more_than_top_recommended_rejected(self):
        prev = previous()
        extra = [{"employeeId": f"X{i}", "projects": []} for i in range(evidence.TOP)]
        prev["search_people"]["candidates"] += extra
        prev["evaluate_candidates"]["ranked"]["rows"] += [{"employeeId": p["employeeId"], "recommended": True} for p in extra]
        self.assertEqual(self.collect(prev=prev)["status"], "error")

    def test_symlink_escape_rejected(self):
        with tempfile.TemporaryDirectory() as outside:
            other = Path(outside) / "V001.md"
            other.write_text(MD)
            self.path.unlink()
            self.path.symlink_to(other)
            self.assertEqual(self.collect()["status"], "error")

    def test_invalid_expand_and_empty_recommendations(self):
        self.assertEqual(self.collect(["invalid"])["status"], "error")
        prev = previous()
        prev["evaluate_candidates"]["ranked"]["rows"] = []
        self.assertEqual(self.collect(prev=prev), {"status": "ok", "evidence": []})

    def test_does_not_mutate_previous_and_ambiguous_names_not_assigned(self):
        prev = previous()
        before = copy.deepcopy(prev)
        standard = {**STANDARD, "skill": STANDARD["skill"] + [{"id": "S9", "skill": "Kafka"}]}
        result = evidence.collect({"expand": ["skill"]}, prev, standard=standard)
        kafka = next(n for n in result["evidence"][0]["nodes"] if n["name"] == "Kafka")
        self.assertIsNone(kafka["standardId"])
        self.assertEqual(prev, before)

    def test_registered_run_uses_configured_paths(self):
        with patch.dict(os.environ, {"JEVRA_PROFILES_PATH": self.temp.name}), \
                patch.object(evidence, "_standard", return_value=STANDARD):
            result = agent.TOOLS["get_career_evidence"]({"expand": ["skill"]}, previous())
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["evidence"][0]["markdown"], MD)


if __name__ == "__main__":
    unittest.main()
