"""생성 규칙 검사 (#232): 연차 분포 · 상관계수 · 정합성 · 보유/사용/숙련도 · 같은 연차 안 다양성

    python generator/check.py data/generated data/gold/gold_normalize.jsonl
    python generator/check.py data/test/profiles data/test/gold_test.jsonl

결과는 화면과 out/check/generation_<폴더 이름>.json 에 남긴다 (추천 로직 검증은 별도 파일, 이 스크립트 범위 밖).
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
from generate import BASE_DATE, CAREER_BANDS, ROOT, _standard, build_index, part_months, proficiency  # noqa: E402

PROF = {"하": 1, "중": 2, "상": 3}
MIN_CORR = {"경력–프로젝트 수": 0.7, "경력–숙련도(상 비율)": 0.5, "직무별 경력–스킬셋 수준": 0.6}
MAX_OVERLAP = 0.6           # 같은 연차 구간 두 사람의 기술·역할 겹침(Jaccard) 평균 상한 (도메인은 10개뿐이라 보기만)


def _section(text: str, head: str, nxt: str) -> str:
    return text.split(head, 1)[1].split(nxt, 1)[0] if head in text else ""


def _cells(block: str) -> list[list[str]]:
    rows = [[c.strip() for c in ln.strip().strip("|").split(" | ")] for ln in block.splitlines() if ln.startswith("| ")]
    return [r for r in rows[2:] if r]          # 머리줄·구분줄 빼기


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
    """프로필 한 명 → 경력·스킬셋·프로젝트(행 번호별 기술·역할·도메인 ID, 개월)·보유기술(ID → 숙련도)"""
    lines = open(path, encoding="utf-8").read().splitlines()
    t = "\n".join(lines)
    total, tenure = map(float, re.search(r"\| ([\d.]+)년 \| ([\d.]+)년 \|", t).groups())
    jobs = _cells("| 직무 | 직무등급 |" + _section(t, "| 직무 | 직무등급 |", "## 경력 및 이력"))
    by_line = collections.defaultdict(lambda: collections.defaultdict(set))
    for g in gold:
        if isinstance(g["gold"], str):
            by_line[g["line"]][g["field"]].add(g["gold"])
    projects, held = [], {}
    in_proj = False
    for no, ln in enumerate(lines, 1):
        in_proj = (in_proj or ln.startswith("## 프로젝트 수행이력")) and not ln.startswith("## 보유역량")
        cells = [c.strip() for c in ln.strip().strip("|").split(" | ")] if ln.startswith("| ") else []
        if in_proj and len(cells) == 9 and cells[0] != "프로젝트" and not cells[0].startswith("---"):
            ids = by_line[no]
            projects.append({"start": cells[7], "months": _row_months(cells[7], cells[8]),
                             "skills": {i for i in ids["skills"] if i.startswith("S")},
                             "roles": {i for i in ids["role"] if i.startswith("R")},
                             "domains": {i for i in ids["domain"] if i.startswith("D")}})
        if len(cells) == 3 and cells[2] in PROF and by_line[no]["member_skill"]:
            for ms in by_line[no]["member_skill"]:
                held[ms] = cells[2]
    return {"id": os.path.basename(path)[:-3], "total": total, "tenure": tenure,
            "jobs": [{"level": int(r[3][3:]), "years": _ym(r[4]), "granted": r[5]} for r in jobs],
            "projects": projects, "held": held}


def check_usage(people: list[dict], s2ms: dict) -> dict:
    """보유 여부 · 프로젝트 사용 이력 · 숙련도 값을 따로 센다.
    사용했는데 미보유 · 숙련도가 사용 이력과 어긋남 = 위반. 보유만 하고 사용 이력 없음 = 허용 (비율만 기록)."""
    ms2s = collections.defaultdict(set)
    for s, ms in s2ms.items():
        for m in ms:
            ms2s[m].add(s)
    out = collections.Counter()
    for p in people:
        rows, months = collections.Counter(), collections.Counter()
        for r in p["projects"]:
            rows.update(r["skills"])
            months.update({s: r["months"] for s in r["skills"]})
        used = {s for s in rows if s2ms.get(s)}                     # 보유기술과 이어지는 기술만
        out["사용 기술 (보유기술과 이어지는 것)"] += len(used)
        out["위반: 사용했는데 미보유"] += sum(not any(m in p["held"] for m in s2ms[s]) for s in used)
        for m, prof in p["held"].items():
            out["보유기술"] += 1
            hits = [s for s in ms2s.get(m, ()) if rows[s]]
            if not hits:
                out["보유만 (사용 이력 없음)"] += 1
                continue
            out["보유 + 사용 이력"] += 1
            want = max((proficiency(rows[s], months[s]) for s in hits), key="하중상".index)
            out["위반: 숙련도가 사용 이력과 다름"] += prof != want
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

    result["usage"] = check_usage(people, build_index(_standard())["s2ms"])
    fails += [k for k, v in result["usage"].items() if k.startswith("위반") and v]

    result["diversity"] = check_diversity(groups)
    fails += [f"다양성 {b} {k}" for b, d in result["diversity"].items() for k in ("skills", "roles") if d[k] > MAX_OVERLAP]
    fails += [f"다양성 {b} 기술 같은 쌍" for b, d in result["diversity"].items() if d["기술 같은 쌍"]]

    result["by_band"] = {name: {"projects": round(st.mean(len(p["projects"]) for p in g), 1),
                                "proficiency": round(st.mean([PROF[v] for p in g for v in p["held"].values()] or [0]), 2),
                                "level": round(st.mean([j["level"] for p in g for j in p["jobs"]] or [0]), 2)}
                         for name, *_ in CAREER_BANDS if (g := groups[name])}
    result["fails"], result["pass"] = fails, not fails

    path = os.path.join(ROOT, "out", "check", f"generation_{os.path.basename(os.path.normpath(folder))}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in result.items() if k not in ("folder",)}, ensure_ascii=False, indent=1))
    print(("통과" if not fails else "기준 미달: " + ", ".join(fails)) + f"  → {path}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main(*(sys.argv[1:3] if len(sys.argv) > 2 else ("data/generated", "data/gold/gold_normalize.jsonl"))))
