"""P1. 파싱: 프로필 Markdown → 섹션별 표 행 (원문 위치 포함)

규칙만 사용하고 Jev는 호출하지 않는다.
출력하는 값은 모두 원문 그대로이며, 정리는 preprocess.py가 맡는다.
"""
from __future__ import annotations

import itertools
import os
import re
from dataclasses import dataclass, field

# 프로젝트 수행이력 표의 9개 칸
PROJECT_COLUMNS = {
    "프로젝트": "project",
    "도메인": "domain",
    "고객사": "client",
    "수행역할": "role",
    "주요성과": "achievement",
    "고객커버범위": "coverage",
    "보유기술": "skills",
    "시작일": "start_date",
    "종료일": "end_date",
}

# 발령 이력 표의 4개 칸
ASSIGNMENT_COLUMNS = {
    "팀 이름": "team",
    "시작일": "start_date",
    "종료일": "end_date",
    "수행업무 및 조직 맥락": "context",
}

# 클라이언트 경력 템플릿(`<!-- JevRA career template v1 -->`): `## 제목 [key]` 섹션 → ParsedProfile 필드
TEMPLATE_SECTIONS = {"profile": "career_summary", "jobs": "profile_jobs", "skills": "formal_skills",
                     "projects": "projects", "assignments": "assignments", "certificates": "certifications"}
# 템플릿 열 이름 → 기존 시드 MD 열 이름 (전처리는 기존 이름만 본다)
TEMPLATE_HEADERS = {
    "프로젝트명": "프로젝트", "수행 역할": "수행역할", "프로젝트 사용 기술": "보유기술",
    "고객 커버 범위": "고객커버범위", "주요성과 및 수행 내용": "주요성과",
    "수행 업무 및 조직 맥락": "수행업무 및 조직 맥락", "자격증명": "자격명", "보유 기술": "기술",
}

# 프로젝트 수행이력의 기간 구분 (### 제목)
PROJECT_PERIODS = {"최근 5년": "RECENT_5Y", "5~10년 전": "5_10Y", "10년 이전": "OVER_10Y"}


@dataclass
class TableRow:
    file_id: str
    line: int                 # 원문 파일의 줄 번호 (1부터)
    section: str              # ## 제목
    subsection: str | None    # ### 제목
    cells: dict[str, str]     # 머리글 → 원문 값

    @property
    def source_ref(self) -> str:
        return f"{self.file_id}:{self.line}"


@dataclass
class ParsedProfile:
    file_id: str
    person_id: str | None
    projects: list[TableRow] = field(default_factory=list)
    assignments: list[TableRow] = field(default_factory=list)
    formal_skills: list[TableRow] = field(default_factory=list)
    job_skillsets: list[TableRow] = field(default_factory=list)
    career_summary: list[TableRow] = field(default_factory=list)   # 프로필: 전체 경력·근속연수
    profile_jobs: list[TableRow] = field(default_factory=list)     # 프로필: 직무·스킬셋 요약
    certifications: list[TableRow] = field(default_factory=list)
    # 표가 아닌 목록 섹션: {line, ...} 원문 그대로
    competencies: list[dict] = field(default_factory=list)   # - 문장
    activities: list[dict] = field(default_factory=list)     # **제목** _(괄호)_ + - 설명 줄
    awards: list[dict] = field(default_factory=list)         # - 제목 (날짜 / 수여자) + 들여쓴 - 사유 줄
    warnings: list[str] = field(default_factory=list)


def _split_row(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    # "\\|"는 칸 구분자가 아니라 값 안의 글자
    return [c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", body)]


def _is_separator(cells: list[str]) -> bool:
    return all(re.fullmatch(r":?-{3,}:?", c) for c in cells if c) and any(cells)


ACTIVITY_HEAD = r"^\*\*(.+?)\*\*\s*_\((.*)\)_\s*$"   # **제목** _(사내 전문가 활동 · 강의 · 기간)_


def _parse_list_line(profile: ParsedProfile, subsection: str | None, line: str, no: int) -> None:
    """핵심역량·전문가활동·포상의 목록 줄. 설명·사유 줄은 바로 앞 항목에 붙인다."""
    if subsection == "핵심역량" and line.startswith("- "):
        profile.competencies.append({"line": no, "text": line[2:].strip()})
    elif subsection == "전문가활동":
        m = re.match(ACTIVITY_HEAD, line)
        if m:
            profile.activities.append({"line": no, "title": m.group(1).strip(), "meta": m.group(2), "description": []})
        elif line.startswith("- ") and profile.activities:
            profile.activities[-1]["description"].append(line[2:].strip())
    elif subsection == "포상":
        if line.startswith("- "):
            profile.awards.append({"line": no, "head": line[2:].strip(), "reasons": []})
        elif re.match(r"^\s+-\s", line) and profile.awards:
            profile.awards[-1]["reasons"].append(re.sub(r"^\s+-\s*", "", line))


def _br_lines(value: str) -> list[str]:
    return re.split(r"<br\s*/?>", value, flags=re.I)


def _add_template_row(profile: ParsedProfile, key: str, row: TableRow) -> None:
    """클라이언트 템플릿 표 행. 표 섹션은 기존 필드로, 목록 섹션(핵심역량·전문가 활동·포상)은 목록 항목 모양으로."""
    c, no = row.cells, row.line
    if key in TEMPLATE_SECTIONS:
        getattr(profile, TEMPLATE_SECTIONS[key]).append(row)
    elif key == "competencies":
        profile.competencies.append({"line": no, "text": c.get("핵심역량", "")})
    elif key == "activities":
        profile.activities.append({"line": no, "title": c.get("활동명", ""), "meta": c.get("구분 · 유형", ""),
                                   "period": c.get("활동 기간", ""), "description": _br_lines(c.get("활동 설명", ""))})
    elif key == "awards":
        profile.awards.append({"line": no, "head": c.get("포상명", ""), "date": c.get("수상일", ""),
                               "by": c.get("수여 주체", ""), "reasons": _br_lines(c.get("포상 사유", ""))})


def parse_markdown(text: str, file_id: str) -> ParsedProfile:
    lines = text.split("\n")

    profile = ParsedProfile(file_id=file_id, person_id=None)
    section = subsection = key = None   # key: 클라이언트 템플릿 섹션 키 (`## 프로필 [profile]` → profile)
    header: list[str] | None = None

    for no, raw in enumerate(lines, start=1):
        line = raw.rstrip()

        m = re.match(r"^#\s+구성원\s+(\S+)", line)
        if m:
            profile.person_id = m.group(1)
            continue
        if line.startswith("## "):
            section, subsection, header = line[3:].strip(), None, None
            m = re.fullmatch(r"(.+?)\s*\[(\w+)\]", section)
            section, key = (m.group(1), m.group(2)) if m else (section, None)
            continue
        if line.startswith("### "):
            subsection, header = line[4:].strip(), None
            continue
        if not line.startswith("|"):
            header = None  # 표가 끝남
            _parse_list_line(profile, subsection, line, no)
            continue

        cells = _split_row(line)
        if _is_separator(cells):
            continue
        if header is None:
            header = [TEMPLATE_HEADERS.get(h, h) for h in cells] if key else cells
            continue

        if len(cells) != len(header):
            profile.warnings.append(
                f"{file_id}:{no} 칸 수 불일치 (머리글 {len(header)}칸, 행 {len(cells)}칸)"
            )
            cells = (cells + [""] * len(header))[: len(header)]

        row = TableRow(file_id, no, section or "", subsection, dict(zip(header, cells)))
        if key:
            if any(cells):   # 템플릿의 빈 입력 행은 건너뛴다
                _add_template_row(profile, key, row)
            continue

        if section == "프로젝트 수행이력" and "프로젝트" in header:
            profile.projects.append(row)
        elif "팀 이름" in header and "수행업무 및 조직 맥락" in header:
            profile.assignments.append(row)
        elif subsection == "보유기술" and "분류" in header and "기술" in header:
            profile.formal_skills.append(row)
        elif "직무" in header and "스킬셋" in header and section == "보유역량 및 기술":
            profile.job_skillsets.append(row)
        elif section == "프로필" and "전체 경력" in header:
            profile.career_summary.append(row)
        elif section == "프로필" and "직무" in header and "스킬셋" in header:
            profile.profile_jobs.append(row)
        elif subsection == "자격증" and "자격명" in header:
            profile.certifications.append(row)

    if not profile.projects:
        profile.warnings.append(f"{file_id}: 프로젝트 수행이력 행이 없음")
    return profile


def parse_profile(path: str, file_id: str | None = None) -> ParsedProfile:
    file_id = file_id or os.path.splitext(os.path.basename(path))[0]
    with open(path, encoding="utf-8") as f:
        return parse_markdown(f.read(), file_id)


# 폼 입력 ------------------------------------------------------------------
TABLE_SECTIONS = ("projects", "assignments", "formal_skills", "job_skillsets",
                  "career_summary", "profile_jobs", "certifications")
LIST_SECTIONS = {"competencies": {"text": ""}, "activities": {"title": "", "meta": "", "description": []},
                 "awards": {"head": "", "reasons": []}}


def load_parsed(data: dict) -> ParsedProfile:
    """파싱 후 JSON 모양의 입력(폼 입력 포함) → ParsedProfile. 파싱을 건너뛰고 바로 전처리할 때 쓴다.
    줄 번호(line)가 없으면 입력 순서대로 매긴다 (row_id·mention_id가 겹치지 않게)."""
    file_id = data["file_id"]
    reserved = set()
    for name in (*TABLE_SECTIONS, *LIST_SECTIONS):
        for row in data.get(name, []):
            line = row.get("line")
            if line is None:
                continue
            if isinstance(line, bool) or not isinstance(line, int) or line < 1:
                raise ValueError("line은 1 이상의 정수여야 합니다")
            if line in reserved:
                raise ValueError(f"중복된 line: {line}")
            reserved.add(line)
    numbers = itertools.count(1)

    def line_of(row: dict) -> int:
        if row.get("line") is not None:
            return row["line"]
        line = next(numbers)
        while line in reserved:
            line = next(numbers)
        reserved.add(line)
        return line

    profile = ParsedProfile(file_id=file_id, person_id=data.get("person_id"),
                            warnings=list(data.get("warnings", [])))
    for name in TABLE_SECTIONS:
        setattr(profile, name, [TableRow(file_id, line_of(r), r.get("section", ""),
                                         r.get("subsection"), r["cells"]) for r in data.get(name, [])])
    for name, defaults in LIST_SECTIONS.items():
        setattr(profile, name, [{**defaults, **x, "line": line_of(x)}
                                for x in data.get(name, [])])
    return profile
