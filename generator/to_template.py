"""생성 프로필 → 클라이언트 경력 템플릿(`<!-- JevRA career template v1 -->`) 형식으로 바꾼다. 내용은 그대로.

    python generator/to_template.py data/generated out/template/generated data/gold/gold_normalize.jsonl
    python generator/to_template.py out/generated_test data/test/profiles out/generated_test/gold.jsonl   # 시험용 → data/test

- 칸 안 | → &#124; (클라이언트 careerTemplate.ts가 | 로 칸을 나눈다), 줄바꿈은 <br> 그대로.
  & 는 그대로 둔다: 클라이언트는 & 그대로 읽고, AI 전처리는 기술 칸을 ; 로도 나눠 &amp; 가 `X &amp` + 빈 조각으로 깨진다
- 템플릿에 열이 없는 값: 직무 표준 정의·스킬셋 표준 역할 범위(standard 문장), 보유기술 분류, 프로젝트 기간 구분(최근 5년 등)은 뺀다.
  두 번째 직무 표(직무 및 스킬셋)의 설명·레벨사유는 첫 표 행 순서대로 `설명` 칸에 `<br>`로 잇는다
- 발령 기간 = 시작일~종료일 (`현재`는 기준일) 개월 수 `N년 M개월`
- 정답지를 주면 줄 번호·mention_id를 템플릿 파일에 맞춘 정답지를 <출력 폴더>/gold.jsonl 로 쓴다.
  두 번째 직무 표(템플릿에 없음)의 직무·직무등급·스킬셋 정답은 뺀다
- 같은 이름 보유기술(Java·JavaScript·Oracle·MySQL·node.js가 두 분류에 하나씩): 템플릿엔 분류가 없어 정규화가 대표 ID(작은 번호)
  하나로 저장한다 (src/normalize/candidates.py). 그래서 정답도 대표 ID로 바꾸고, 한 사람의 같은 보유기술 행은
  숙련도가 높은 행 하나만 남긴다 (같으면 먼저 나온 행). 정답지가 없으면 비교용 키가 같은 행끼리 합친다
"""
import glob
import json
import os
import re
import sys
from datetime import date

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__))]
from generate import BASE_DATE, ROOT, _standard, make_key, ym_text  # noqa: E402

sys.path[:0] = [os.path.join(ROOT, "src"), os.path.join(ROOT, "src", "preprocess")]
from parser import parse_profile  # noqa: E402

SECTIONS = [  # (제목, 키, 열) — client/app/web/src/config/careerFields 와 같은 순서·이름
    ("프로필", "profile", ["전체 경력", "근속연수"]),
    ("직무 및 스킬셋", "jobs", ["직무", "직무등급", "스킬셋", "스킬셋 수준", "직무별 경력", "스킬셋 부여일", "설명"]),
    ("핵심역량", "competencies", ["핵심역량"]),
    ("보유기술", "skills", ["보유 기술", "숙련도"]),
    ("프로젝트 수행이력", "projects", ["프로젝트명", "고객사", "도메인", "수행 역할", "시작일", "종료일", "프로젝트 사용 기술",
                               "고객 커버 범위", "주요성과 및 수행 내용"]),
    ("발령 이력", "assignments", ["팀 이름", "발령 기간", "시작일", "종료일", "수행 업무 및 조직 맥락"]),
    ("자격증", "certificates", ["자격증명", "발급기관", "구분", "취득일"]),
    ("전문가 활동", "activities", ["활동명", "구분 · 유형", "활동 기간", "활동 설명"]),
    ("포상", "awards", ["포상명", "수여 주체", "수상일", "포상 사유"]),
]
AWARD = re.compile(r"^(.*) \((\d{4}-\d{2}-\d{2}) / (.*)\)$")
PROF = {"하": 1, "중": 2, "상": 3}


def _canonical() -> dict[str, str]:
    """보유기술 ID → 같은 이름(비교용 키) 묶음의 대표 ID (가장 작은 번호)"""
    groups: dict[str, list[str]] = {}
    for m in _standard()["member_skill"]:
        groups.setdefault(make_key(m["name"]), []).append(m["id"])
    return {i: min(ids) for ids in groups.values() for i in ids}


CANONICAL = _canonical()


def merge_skills(rows: list, gold: dict[int, str]) -> list:
    """같은 보유기술 행 → 숙련도가 가장 높은 행 하나 (원래 순서 유지). gold: 원본 줄 → 정답 ID"""
    best: dict[str, object] = {}
    for r in rows:
        k = CANONICAL.get(gold.get(r.line), gold.get(r.line)) or make_key(r.cells.get("기술", ""))
        if k not in best or PROF.get(r.cells.get("숙련도"), 0) > PROF.get(best[k].cells.get("숙련도"), 0):
            best[k] = r
    keep = {id(r) for r in best.values()}
    return [r for r in rows if id(r) in keep]


def enc(value: str) -> str:
    return (value or "").replace("|", "&#124;")


def period(start: str, end: str) -> str:
    """발령 기간: 시작일~종료일 개월 수 (종료가 날짜가 아니면 기준일까지)"""
    s = date.fromisoformat(start)
    e = date.fromisoformat(end) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", end) else BASE_DATE
    return ym_text(max(0, round((e - s).days / 30.44)))


def rows_of(p) -> dict[str, list[list[str]]]:
    c = lambda r, k: r.cells.get(k, "")
    detail = ["<br>".join(x for x in (c(r, "설명"), c(r, "레벨사유")) if x) for r in p.job_skillsets]
    activities = []
    for a in p.activities:
        parts = a["meta"].split(" · ")
        activities.append([a["title"], " · ".join(parts[:-1]), parts[-1], "<br>".join(a["description"])])
    awards = []
    for a in p.awards:
        m = AWARD.match(a["head"])
        title, when, by = m.groups() if m else (a["head"], "", "")
        awards.append([title, by, when, "<br>".join(a["reasons"])])
    return {
        "profile": [[c(r, "전체 경력"), c(r, "근속연수")] for r in p.career_summary],
        "jobs": [[c(r, "직무"), c(r, "직무등급"), c(r, "스킬셋"), c(r, "스킬셋 수준"), c(r, "직무별 경력"), c(r, "스킬셋 부여일"),
                  detail[i] if i < len(detail) else ""] for i, r in enumerate(p.profile_jobs)],
        "competencies": [[x["text"]] for x in p.competencies],
        "skills": [[c(r, "기술"), c(r, "숙련도")] for r in p.formal_skills],
        "projects": [[c(r, "프로젝트"), c(r, "고객사"), c(r, "도메인"), c(r, "수행역할"), c(r, "시작일"), c(r, "종료일"),
                      c(r, "보유기술"), c(r, "고객커버범위"), c(r, "주요성과")] for r in p.projects],
        "assignments": [[c(r, "팀 이름"), period(c(r, "시작일"), c(r, "종료일")), c(r, "시작일"), c(r, "종료일"),
                         c(r, "수행업무 및 조직 맥락")] for r in p.assignments],
        "certificates": [[c(r, "자격명"), c(r, "발급기관"), c(r, "구분"), c(r, "취득일")] for r in p.certifications],
        "activities": activities,
        "awards": awards,
    }


SOURCE_ROWS = {"jobs": "profile_jobs", "skills": "formal_skills", "projects": "projects",   # 정답이 있는 표 → 원본 행
               "assignments": "assignments", "certificates": "certifications"}


def to_template(path: str, skill_gold: dict[int, str] | None = None) -> tuple[str, dict[int, int]]:
    """→ (템플릿 MD, 원본 줄 번호 → 템플릿 줄 번호). skill_gold: 보유기술 행 원본 줄 → 정답 ID (같은 기술 행 합치기)"""
    p = parse_profile(path)
    if p.warnings:
        raise ValueError(f"{path}: {p.warnings}")
    p.formal_skills = merge_skills(p.formal_skills, skill_gold or {})
    rows = rows_of(p)
    out = ["<!-- JevRA career template v1 -->", "# JevRA 경력 템플릿", "표의 열 이름과 섹션을 유지해 주세요. 행은 추가할 수 있습니다."]
    lines = {}
    for title, key, cols in SECTIONS:
        body = rows[key] or [[""] * len(cols)]          # 빈 섹션은 템플릿처럼 빈 행 하나
        out += ["", f"## {title} [{key}]", f"| {' | '.join(cols)} |", f"| {' | '.join('---' for _ in cols)} |"]
        for i, src in enumerate(getattr(p, SOURCE_ROWS[key]) if key in SOURCE_ROWS else ()):
            lines[src.line] = len(out) + 1 + i                  # 템플릿 행 순서 = 원본 행 순서
        out += [f"| {' | '.join(enc(v) for v in r)} |" for r in body]
    return "\n".join(out) + "\n", lines


def remap(record: dict, lines: dict[int, int]) -> dict | None:
    """정답 한 건의 줄 번호·mention_id를 템플릿 줄로. 템플릿에 없는 줄(두 번째 직무 표)이면 None"""
    if record["line"] not in lines:
        return None
    new = {**record, "line": lines[record["line"]]}
    if record["field"] == "member_skill" and record["gold"] in CANONICAL:
        new["gold"] = CANONICAL[record["gold"]]
    if record["mention_id"]:
        fid, _, field, i = record["mention_id"].split(":")
        new["mention_id"] = f"{fid}:{new['line']}:{field}:{i}"
    return new


def main(src: str, dst: str, gold: str | None = None) -> None:
    os.makedirs(dst, exist_ok=True)
    files = sorted(glob.glob(os.path.join(src, "*.md")))
    records = []
    if gold:
        with open(gold, encoding="utf-8") as f:
            records = [json.loads(line) for line in f]
    skill_gold: dict[str, dict[int, str]] = {}
    for g in records:
        if g["field"] == "member_skill" and isinstance(g["gold"], str):
            skill_gold.setdefault(g["file_id"], {})[g["line"]] = g["gold"]
    maps = {}
    for path in files:
        fid = os.path.basename(path)[:-3]
        text, maps[fid] = to_template(path, skill_gold.get(fid))
        with open(os.path.join(dst, os.path.basename(path)), "w", encoding="utf-8") as f:
            f.write(text)
    print(f"{len(files)}개 → {dst}")
    if gold:
        kept = [r for r in (remap(g, maps[g["file_id"]]) for g in records) if r]
        with open(os.path.join(dst, "gold.jsonl"), "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in kept)
        print(f"정답지 {len(records)}건 → {len(kept)}건 (두 번째 직무 표·합친 보유기술 행 {len(records) - len(kept)}건 뺌) → {dst}/gold.jsonl")


if __name__ == "__main__":
    main(*sys.argv[1:4])
