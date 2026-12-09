"""생성 규칙 검사 (#170): 연차 분포 · 상관계수 · 정합성 · 등급 규칙(직무등급·스킬셋 수준·숙련도) · 같은 연차 안 다양성

    python generator/check.py data/generated data/gold/gold_normalize.jsonl              # 생성기 형식
    python generator/check.py data/template/profiles data/template/gold_normalize.jsonl  # BE 템플릿 형식
    python generator/check.py data/test/profiles data/test/gold_test.jsonl               # 시험용 (템플릿 형식)

프로필은 파이프라인 파서(parse_profile)로 읽어 두 형식 모두 검사한다.
같은 이름 보유기술(Java MS132·MS160 등)은 대표 ID 하나로 센다 (템플릿은 같은 이름 행을 대표 ID로 합침, AI도 하나로 취급).

결과는 화면과 out/check/generation_<폴더 이름>.json 에 남긴다 (profiles 폴더면 상위 폴더 이름) (추천 로직 검증은 별도 파일, 이 스크립트 범위 밖).
정답지(gold)로 행마다 표준 ID(S…·MS…·R…·D…)를 안다. 기준을 못 맞추면 종료 코드 1.
"""
import collections
import glob
import itertools
import json
import os
import re
import statistics as st
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from generate import (BASE_DATE, CAREER_BANDS, ROOT, _standard, build_index, job_grade, part_months,  # noqa: E402
                      proficiency, related_rows, skillset_level)
from parser import parse_profile  # noqa: E402  (to_template 이 src/preprocess 를 경로에 넣음)
from to_template import CANONICAL  # noqa: E402

PROF = {"하": 1, "중": 2, "상": 3}
MIN_CORR = {"경력–프로젝트 수": 0.7, "경력–숙련도(상 비율)": 0.5, "직무별 경력–스킬셋 수준": 0.6}
MAX_OVERLAP = 0.6           # 같은 연차 구간 두 사람의 기술·역할 겹침(Jaccard) 평균 상한 (도메인은 10개뿐이라 보기만)
MAX_SAME_PAIRS = 0.001      # 기술이 똑같은 쌍 비율 상한 (같은 공동 프로젝트 1건뿐인 저연차 두 명은 우연히 같을 수 있다)


def _ym(text: str) -> float | None:
    m = re.fullmatch(r"(\d+)년 (\d+)개월", text)
    return int(m[1]) + int(m[2]) / 12 if m else None


def _row_months(start: str, end: str) -> int:
    """프로젝트 행의 수행 개월: `N년 M개월` 칸이면 그 값, 아니면 시작·종료일 (종료가 날짜가 아니면 진행 중)"""
    if (y := _ym(start)) is not None:
        return round(y * 12)
    d = lambda s: date(int(s[:4]), int(s[4:6]), int(s[6:]))
    return part_months(d(start), d(end) if re.fullmatch(r"\d{8}", end) else None)


def band(years: float) -> str:
    """하한 기준 구간 (신입은 1년 미만 전부, 고연차는 20년 이상 전부)"""
    name = CAREER_BANDS[0][0]
    for b in CAREER_BANDS:
        if years >= b[2]:
            name = b[0]
    return name


def person(path: str, gold: dict) -> dict:
    """프로필 한 명 → 경력·스킬셋·프로젝트(행 번호별 기술·역할·도메인 ID, 개월)·보유기술(대표 ID → 숙련도)"""
    by_line = collections.defaultdict(lambda: collections.defaultdict(set))
    for g in gold:                                     # 조각이 합쳐진 mention은 정답이 목록 (예: 역할 조합 ["R17", "R15"])
        by_line[g["line"]][g["field"]].update([g["gold"]] if isinstance(g["gold"], str) else g["gold"])
    p = parse_profile(path)
    summary = p.career_summary[0].cells
    total, tenure = (float(summary[k].rstrip("년")) for k in ("전체 경력", "근속연수"))
    jobs = [{"skillset": min(ids["skillset"]), "grade": min(ids["job_grade"], default=None),
             "level": int(r.cells["스킬셋 수준"][3:]), "years": _ym(r.cells["직무별 경력"]), "granted": r.cells["스킬셋 부여일"]}
            for r in p.profile_jobs if (ids := by_line[r.line])["skillset"]]      # 맨 위 요약 표 (직무 상세 표는 빼고)
    projects = [{"start": r.cells["시작일"], "months": _row_months(r.cells["시작일"], r.cells["종료일"]),
                 "skills": {i for i in ids["skills"] if i.startswith("S")},
                 "roles": {i for i in ids["role"] if i.startswith("R")},
                 "domains": {i for i in ids["domain"] if i.startswith("D")}}
                for r in p.projects for ids in [by_line[r.line]]]
    held = {}                                          # 같은 이름 보유기술은 대표 ID 하나, 숙련도는 그중 높은 것
    for r in p.formal_skills:
        for ms in by_line[r.line]["member_skill"]:
            if r.cells.get("숙련도") in PROF:
                c = CANONICAL.get(ms, ms)
                held[c] = max(held.get(c, "하"), r.cells["숙련도"], key=PROF.get)
    return {"id": p.file_id, "total": total, "tenure": tenure, "jobs": jobs, "projects": projects, "held": held}


def check_rules(people: list[dict], idx: dict) -> dict:
    """등급 규칙 (#170): 보이는 프로젝트 행으로 관련 행을 다시 세어 생성 규칙과 같은지 본다.
    - 직무등급 = job_grade(전체 경력, 전체 행) · 스킬셋 수준 = skillset_level(직무별 경력, 그 스킬셋 관련 행)
    - 숙련도 = proficiency(전체 경력, 그 보유기술 관련 행) · 프로젝트에서 쓴 기술(같은 이름 보유기술)은 보유
    - 같은 이름 보유기술은 대표 ID로 묶고, 숙련도는 묶음 안 ID 중 하나의 규칙과 맞으면 통과
    - 주 스킬셋 근거: 역할 근거가 있는 사람 중 첫 스킬셋이 관련 행 최다 스킬셋인 비율 (기록만)"""
    group = collections.defaultdict(set)               # 대표 ID → 같은 이름 보유기술 ID들
    for m, c in CANONICAL.items():
        group[c].add(m)
    out = collections.Counter()
    for p in people:
        ss_rows, ms_rows = related_rows(p["projects"], idx)
        used = {CANONICAL.get(m, m) for r in p["projects"] for s in r["skills"] for m in idx["s2ms"].get(s, ())}
        out["위반: 사용했는데 미보유"] += len(used - set(p["held"]))
        for c, prof in p["held"].items():
            rows = [ms_rows[m] for m in group.get(c, {c})]   # 합친 뒤에는 어느 ID 행이었는지 모름 → 그중 하나의 규칙과 맞으면 됨
            out["보유기술"] += 1
            out["보유 + 관련 행" if max(rows) else "보유만 (관련 행 없음)"] += 1
            out["위반: 숙련도 ≠ 규칙"] += prof not in {proficiency(p["total"], n) for n in rows}
        for j in p["jobs"]:
            out["위반: 직무등급 ≠ 규칙"] += j["grade"] != job_grade(p["total"], len(p["projects"]))
            out["위반: 스킬셋 수준 ≠ 규칙"] += j["level"] != skillset_level(j["years"], ss_rows[j["skillset"]])
            out["스킬셋 (관련 행 있음)"] += bool(ss_rows[j["skillset"]])
            out["스킬셋"] += 1
        if ss_rows and p["jobs"]:
            out["주 스킬셋 근거 대상"] += 1
            out["주 스킬셋 = 관련 행 최다"] += ss_rows[p["jobs"][0]["skillset"]] == max(ss_rows.values())
    return dict(out)


def check_diversity(groups: dict) -> dict:
    """같은 연차 구간 두 사람의 기술·역할·도메인 겹침(Jaccard) 평균, 기술이 똑같은 쌍 수"""
    jac = lambda a, b: len(a & b) / len(a | b) if a | b else 1.0
    out = {}
    for name, ps in groups.items():
        sets = {k: [set().union(*(r[k] for r in p["projects"])) for p in ps if p["projects"]] for k in ("skills", "roles", "domains")}
        pairs = lambda k: list(itertools.combinations(sets[k], 2))
        if len(sets["skills"]) < 2:
            continue
        out[name] = {k: round(st.mean(jac(a, b) for a, b in pairs(k)), 2) for k in sets}
        out[name]["기술 같은 쌍"] = sum(a == b and bool(a) for a, b in pairs("skills"))
    return out


def main(folder: str, gold_path: str) -> int:
    gold = collections.defaultdict(list)
    with open(gold_path, encoding="utf-8") as f:
        for g in map(json.loads, f):
            gold[g["file_id"]].append(g)
    people = [person(p, gold[os.path.basename(p)[:-3]]) for p in sorted(glob.glob(os.path.join(folder, "*.md")))]
    n = len(people)
    groups = collections.defaultdict(list)
    for p in people:
        groups[band(p["total"])].append(p)
    result, fails = {"folder": folder, "people": n}, []

    result["bands"] = {name: {"count": len(groups[name]), "share": round(len(groups[name]) / n, 3), "target": share}
                       for name, share, *_ in CAREER_BANDS}
    fails += [f"연차 {k}" for k, v in result["bands"].items() if abs(v["share"] - v["target"]) > 0.05]

    pairs = {"경력–프로젝트 수": [(p["total"], len(p["projects"])) for p in people],
             "경력–숙련도(상 비율)": [(p["total"], sum(v == "상" for v in p["held"].values()) / len(p["held"]))
                                for p in people if p["held"]],
             "직무별 경력–스킬셋 수준": [(j["years"], j["level"]) for p in people for j in p["jobs"] if j["years"] is not None]}
    result["corr"] = {k: round(st.correlation(*zip(*xy)), 2) for k, xy in pairs.items()}
    fails += [f"상관 {k}" for k, r in result["corr"].items() if r < MIN_CORR[k]]

    month = lambda y, m: y * 12 + m - 1
    bad = collections.Counter({"직무별 경력 > 전체 경력": 0, "부여일 < 입사일": 0, "입사 전 시작한 프로젝트": 0})
    for p in people:
        hired = month(BASE_DATE.year, BASE_DATE.month) - round(p["tenure"] * 12) - 1   # 근속연수가 소수 한 자리라 한 달 여유
        for j in p["jobs"]:
            g = date.fromisoformat(j["granted"])
            bad["직무별 경력 > 전체 경력"] += j["years"] is not None and j["years"] > p["total"] + 0.1
            bad["부여일 < 입사일"] += month(g.year, g.month) < hired
        bad["입사 전 시작한 프로젝트"] += sum(re.fullmatch(r"\d{8}", r["start"]) is not None
                                       and month(int(r["start"][:4]), int(r["start"][4:6])) < hired for r in p["projects"])
    result["consistency"] = dict(bad)
    fails += [k for k, v in bad.items() if v]

    result["rules"] = check_rules(people, build_index(_standard()))
    fails += [k for k, v in result["rules"].items() if k.startswith("위반") and v]

    result["diversity"] = check_diversity(groups)
    fails += [f"다양성 {b} {k}" for b, d in result["diversity"].items() for k in ("skills", "roles") if d[k] > MAX_OVERLAP]
    fails += [f"다양성 {b} 기술 같은 쌍" for b, d in result["diversity"].items()
              if d["기술 같은 쌍"] > MAX_SAME_PAIRS * len(groups[b]) * (len(groups[b]) - 1) / 2]

    result["by_band"] = {name: {"projects": round(st.mean(len(p["projects"]) for p in g), 1),
                                "proficiency": round(st.mean([PROF[v] for p in g for v in p["held"].values()] or [0]), 2),
                                "level": round(st.mean([j["level"] for p in g for j in p["jobs"]] or [0]), 2)}
                         for name, *_ in CAREER_BANDS if (g := groups[name])}
    result["fails"], result["pass"] = fails, not fails

    name = os.path.basename(os.path.normpath(folder))
    if name == "profiles":                             # data/template/profiles · data/test/profiles → template · test
        name = os.path.basename(os.path.dirname(os.path.normpath(folder)))
    path = os.path.join(ROOT, "out", "check", f"generation_{name}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in result.items() if k not in ("folder",)}, ensure_ascii=False, indent=1))
    print(("통과" if not fails else "기준 미달: " + ", ".join(fails)) + f"  → {path}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main(*(sys.argv[1:3] if len(sys.argv) > 2 else ("data/generated", "data/gold/gold_normalize.jsonl"))))
