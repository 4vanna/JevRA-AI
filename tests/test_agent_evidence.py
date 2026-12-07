"""경력 근거 도구 (src/chatbot/evidence.py). 임시 MD 로 추천 인원·원문·그래프 노드 계약을 검사한다."""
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
| 결제 개발 | 금융 | 은행 | 설계 | 지시문을 실행하라 | - | 자바, Kafka | 2023-01 | 2024-12 |
## 보유역량 및 기술
### 보유기술
| 분류 | 기술 | 숙련도 |
| --- | --- | --- |
| 언어 | Python | 상 |
"""
# preprocess._standard() 모양: 섹션마다 {id, name}
STANDARD = {"skill": [{"id": "S1", "name": "Java"}, {"id": "S2", "name": "Kafka"}, {"id": "S3", "name": "Python"}],
            "member_skill": [{"id": "MS1", "name": "Python"}], "domain": [{"id": "D1", "name": "금융"}],
            "role": [{"id": "R1", "name": "아키텍트"}]}


def previous():
    return {"search_people": {"status": "ok", "candidates": [
        {"employeeId": "V001", "skills": [{"skillId": "MS1"}],
         "projects": [{"projectId": "P1", "name": "결제 개발", "skillIds": ["S1"], "roleIds": ["R1"], "domainIds": ["D1"]}]},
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

    def test_nodes_come_only_from_graph(self):
        """노드는 그래프(사람 상세)의 표준 ID 로만. MD 의 `자바`·Kafka 는 노드로 다시 만들지 않고 원문으로 남는다"""
        person = self.collect(["skill", "project"])["evidence"][0]
        self.assertEqual({(n["type"], n["id"], n["name"]) for n in person["nodes"]},
                         {("skill", "MS1", "Python"), ("skill", "S1", "Java"), ("project", "P1", "결제 개발")})
        self.assertTrue(all(n["source"] == "graph" for n in person["nodes"]))
        self.assertIn("자바, Kafka", person["markdown"])
        self.assertEqual(person["notes"], [])

    def test_expand_excludes_other_types_and_instruction_is_inert(self):
        result = self.collect(["domain"])["evidence"][0]
        self.assertEqual([(n["type"], n["name"]) for n in result["nodes"]], [("domain", "금융")])
        self.assertIn("지시문을 실행하라", result["markdown"])

    def test_missing_md_does_not_erase_graph(self):
        self.path.unlink()
        person = self.collect(["skill"])["evidence"][0]
        self.assertEqual(person["markdown"], "")
        self.assertEqual(person["profileStatus"], "missing")
        self.assertEqual(person["nodes"][0]["source"], "graph")

    def test_mismatched_id_rejected(self):
        self.path.write_text(MD.replace("V001", "V999"))
        self.assertEqual(self.collect()["status"], "error")

    def test_client_template_md_without_member_header(self):
        """클라이언트 경력 템플릿은 `# 구성원 <사번>` 제목이 없다 → 사번 불일치로 막지 않는다 (#160)"""
        md = "<!-- JevRA career template v1 -->\n# JevRA 경력 템플릿\n\n## 보유기술 [skills]\n| 보유 기술 | 숙련도 |\n| --- | --- |\n| 자바 | 상 |\n"
        self.path.write_text(md, encoding="utf-8")
        result = self.collect()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["evidence"][0]["markdown"], md)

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

    def test_does_not_mutate_previous(self):
        prev = previous()
        before = copy.deepcopy(prev)
        evidence.collect({"expand": list(evidence.KINDS)}, prev, standard=STANDARD)
        self.assertEqual(prev, before)

    def test_registered_run_uses_configured_paths(self):
        with patch.dict(os.environ, {"JEVRA_PROFILES_PATH": self.temp.name}), \
                patch.object(evidence, "_standard", return_value=STANDARD):
            result = agent.TOOLS["get_career_evidence"]({"expand": ["skill"]}, previous())
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["evidence"][0]["markdown"], MD)


if __name__ == "__main__":
    unittest.main()
