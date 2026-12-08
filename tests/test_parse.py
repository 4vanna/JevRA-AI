"""파싱·전처리 검사: 원문 md의 표 행·목록 항목이 빠짐없이 읽히는지, 실패한 파일이 다른 파일을 막지 않는지

    python -m unittest tests/test_parse.py

실제 샘플(저장소 밖)은 SAMPLE_DIR 환경 변수 또는 ../../Test/masked_profiles_10이 있을 때만 검사한다.
"""
import collections
import glob
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path[:0] = [os.path.join(ROOT, "src"), os.path.join(ROOT, "src", "preprocess")]
from parser import load_parsed, parse_profile  # noqa: E402
from preprocess import assignment_items, preprocess_profile, preprocess_roles, preprocess_skills  # noqa: E402
import run  # noqa: E402

SAMPLE_DIR = os.environ.get("SAMPLE_DIR", os.path.join(ROOT, "..", "..", "Test", "masked_profiles_10"))
TABLES = ("projects", "assignments", "formal_skills", "job_skillsets", "career_summary", "profile_jobs", "certifications")


def raw_counts(text: str) -> collections.Counter:
    """원문에서 직접 센 수: 표 데이터 행(머리글·구분선 제외), 핵심역량·전문가활동·포상 항목"""
    c = collections.Counter()
    sub, header = None, None
    for line in text.split("\n"):
        if line.startswith("### "):
            sub = line[4:].strip()
        if line.startswith("#"):
            header = None
            continue
        if not line.startswith("|"):
            header = None
            if sub == "핵심역량" and line.startswith("- "):
                c["competencies"] += 1
            elif sub == "전문가활동" and line.startswith("**"):
                c["activities"] += 1
            elif sub == "포상" and line.startswith("- "):
                c["awards"] += 1
            continue
        if re.fullmatch(r"\|[\s:\-|]+\|", line.strip()):
            continue
        if header is None:
            header = line
            continue
        c["table_rows"] += 1
    return c


def parsed_counts(path: str) -> collections.Counter:
    p = parse_profile(path)
    return collections.Counter(table_rows=sum(len(getattr(p, t)) for t in TABLES), competencies=len(p.competencies),
                               activities=len(p.activities), awards=len(p.awards))


class ParseCoverageTest(unittest.TestCase):
    def check(self, paths: list[str]):
        self.assertTrue(paths, "검사할 파일이 없음")
        for path in paths:
            with open(path, encoding="utf-8") as f:
                want = raw_counts(f.read())
            got = parsed_counts(path)
            for k in ("table_rows", "competencies", "activities", "awards"):
                self.assertEqual(got[k], want[k], f"{os.path.basename(path)} {k}")
            self.assertEqual(parse_profile(path).warnings, [], os.path.basename(path))

    def test_generated(self):
        self.check(sorted(glob.glob(os.path.join(ROOT, "data", "generated", "*.md")))[:50])

    @unittest.skipUnless(os.path.isdir(SAMPLE_DIR), "실제 샘플 없음 (저장소 밖)")
    def test_real_samples(self):
        self.check(sorted(glob.glob(os.path.join(SAMPLE_DIR, "*.md"))))


class AssignmentItemTest(unittest.TestCase):
    def test_tag_blocks(self):
        cell = ("[본인 작성 · 성과노트 과제]<br>- 고객 만족도 개선<br><br>"
                "[공식 PMS 투입이력]<br>- 차세대 시스템 구축 — 사업관리자<br>- 경영정보 고도화 – 단위업무 PL<br>"
                "[근거 없음 · 발령기간 18일(30일 미만)]")
        self.assertEqual(assignment_items(cell), ["사업관리자", "단위업무 PL"])    # 역할 없는 줄·꼬리표는 저장 X

    def test_empty(self):
        self.assertEqual(assignment_items(""), [])
        self.assertEqual(assignment_items("[당시 조직 업무 · 동료 근거 기반 추정 · 본인 수행 미확인]<br>- 시스템 운영"), [])


class CellSplitTest(unittest.TestCase):
    def test_html_entity_before_split(self):
        """템플릿의 `&amp;`가 기술 칸 `;` 구분자에 걸려 깨지지 않는다"""
        self.assertEqual([s["raw"] for s in preprocess_skills("마이바티스 &amp; maven<br>Ansible")],
                         ["마이바티스", "maven", "Ansible"])

    def test_generic_role_core_not_merged(self):
        """일반 핵심어(엔지니어)만 같은 다른 역할은 따로, standard 역할 핵심어(PM)는 합친다"""
        roles = preprocess_roles("AI 엔지니어<br>시스템 엔지니어")
        self.assertEqual([(r["raw"], r["merged_raws"]) for r in roles], [("AI 엔지니어", []), ("시스템 엔지니어", [])])
        self.assertEqual([(r["raw"], r["merged_raws"]) for r in preprocess_roles("운영 PM<br>PM")], [("운영 PM", ["PM"])])


class FormLineTest(unittest.TestCase):
    def test_explicit_lines_are_reserved_across_all_sections(self):
        data = {"file_id": "F", "projects": [{"cells": {}}],
                "formal_skills": [{"line": 1, "cells": {"기술": "Java"}},
                                  {"cells": {"기술": "Python"}}],
                "competencies": [{"line": 3, "text": "역량"}, {"text": "다른 역량"}]}
        parsed = load_parsed(data)
        lines = [parsed.projects[0].line, *(r.line for r in parsed.formal_skills),
                 *(r["line"] for r in parsed.competencies)]
        self.assertEqual(lines, [2, 1, 4, 3, 5])

    def test_duplicate_and_invalid_explicit_lines_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "중복된 line"):
            load_parsed({"file_id": "F", "projects": [{"line": 1, "cells": {}}],
                         "competencies": [{"line": 1, "text": "역량"}]})
        for line in (0, -1, True, "1", 1.5):
            with self.subTest(line=line), self.assertRaises(ValueError):
                load_parsed({"file_id": "F", "projects": [{"line": line, "cells": {}}]})

    def test_mixed_lines_preserve_normalized_mentions(self):
        import pipeline
        data = {"file_id": "F", "formal_skills": [
            {"line": 1, "cells": {"분류": "언어", "기술": "Java"}},
            {"cells": {"분류": "언어", "기술": "Python"}}]}
        out = pipeline.run(form=data, use_alias=False)["output"]["mentions"]
        self.assertEqual([m["raw"] for m in out], ["Java", "Python"])
        self.assertEqual(len({m["mention_id"] for m in out}), 2)


class FailureTest(unittest.TestCase):
    def test_bad_file_does_not_stop_others(self):
        good = sorted(glob.glob(os.path.join(ROOT, "data", "generated", "*.md")))[0]
        with tempfile.TemporaryDirectory() as d:
            bad = os.path.join(d, "BAD.md")
            with open(bad, "wb") as f:
                f.write(b"\xff\xfe not utf-8 \x80")
            with self.assertRaises(Exception) as ctx:
                run.process(bad)
            self.assertEqual(ctx.exception.stage, "parse")
            parsed, result = run.process(good)
            self.assertTrue(result["mentions"])
            run.save_failures([{"file": bad, "stage": "parse", "error": "x"}], d, 1)
            self.assertTrue(os.path.exists(os.path.join(d, "errors.json")))
            run.save_failures([], d, 2)                 # 다시 돌려 실패가 없으면 이전 목록을 지운다
            self.assertFalse(os.path.exists(os.path.join(d, "errors.json")))

    def test_pipeline_stage(self):
        import pipeline
        with tempfile.TemporaryDirectory() as d:
            bad = os.path.join(d, "BAD.md")
            with open(bad, "wb") as f:
                f.write(b"\xff\xfe not utf-8 \x80")
            with self.assertRaises(pipeline.StageError) as ctx:
                pipeline.run(bad, use_alias=False)
            self.assertEqual(ctx.exception.stage, "parse")
            failures = pipeline.run_files([bad], d, use_alias=False)
            self.assertEqual([(x["file"], x["stage"]) for x in failures], [(bad, "parse")])


if __name__ == "__main__":
    unittest.main()
