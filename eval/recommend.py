"""룰베이스 추천 검증 (#171): BE 적재 데이터(data/template)로 정해 둔 질문을 검색 → 평가 도구에 넣어 순위·축을 본다. LLM·Jev 없음

    python eval/recommend.py

사람별 상세 = 템플릿 MD + 정답지(표준 ID) + 숙련도 칸 (BE 가 정규화 결과로 적재한 모양과 같게, 대표 ID).
질문은 질문 해석 결과(resolved·filters)를 직접 적는다 (해석 단계는 이 검증 범위 밖).
검사 (질문마다):
    - 순위 = 추천도 내림차순 (같으면 경력) — 산점도 위치와 순위가 같은 값에서 나옴
    - 조건 1개: 순위 = (등급, 관련 행) 사전순 — 등급 먼저, 같은 등급 안에서 관련 프로젝트 수
    - 기술 조건의 기록된 숙련도와 규칙(경력 + 관련 행) 일치율 (기록만: 생성 규칙의 관련 행은 역할 근거까지 셈)
결과: out/eval/recommend.json (생성 규칙 검사 out/check/ 와 따로)
"""
import collections
import json
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path[:0] = [os.path.join(ROOT, "src", "chatbot")]
import evaluate  # noqa: E402  (src·preprocess 경로는 query 가 넣는다)
import search  # noqa: E402
from grade import proficiency  # noqa: E402
from parser import parse_profile  # noqa: E402
from score import project_links  # noqa: E402

DATA = os.path.join(ROOT, "data", "template")
ASKED = "2026-10-31"                                           # 생성 기준일
PROF = {"하": 1, "중": 2, "상": 3}
QUESTIONS = {                                                  # 이름: (resolved 조건들, filters 추가)
    "Java 개발자": ([("Java", "skillIds", "S001")], {}),
    "SK텔레콤 프로젝트 경험자": ([("SK텔레콤", "clientIds", "C02")], {}),
    "공공 도메인 PL": ([("공공", "domainIds", "D06"), ("PL", "roleIds", "R02")], {}),
    "Java + PM": ([("Java", "skillIds", "S001"), ("PM", "roleIds", "R01")], {}),
    "카카오뱅크 + Spring Boot": ([("카카오뱅크", "clientIds", "C13"), ("Spring Boot", "skillIds", "S071")], {}),
    "경력 10년 이상 Linux": ([("Linux", "skillIds", "S270")], {"minCareerYears": 10}),
}


def day(s: str) -> str | None:
    m = re.fullmatch(r"(\d{4})-?(\d{2})-?(\d{2})", s or "")
    return "-".join(m.groups()) if m else None


def people() -> list[dict]:
    gold = collections.defaultdict(lambda: collections.defaultdict(lambda: collections.defaultdict(list)))
    with open(os.path.join(DATA, "gold_normalize.jsonl"), encoding="utf-8") as f:
        for g in map(json.loads, f):
            if isinstance(g["gold"], str) and re.fullmatch(r"[A-Z]{1,3}\d{1,4}", g["gold"]):
                gold[g["file_id"]][g["line"]][g["field"]].append(g["gold"])
    clients, domains = project_links()                         # BE 처럼 프로젝트 고객사·도메인을 붙인다 (검색이 봄)
    out = []
    for fid in sorted(gold):
        p, g = parse_profile(os.path.join(DATA, "profiles", f"{fid}.md")), gold[fid]
        projects = [{"projectId": (pid := g[r.line]["project"][0]), "roleIds": g[r.line]["role"], "skillIds": g[r.line]["skills"],
                     "clientIds": clients.get(pid, []), "domainIds": domains.get(pid, []),
                     "start": day(r.cells["시작일"]), "end": day(r.cells["종료일"])} for r in p.projects if g[r.line]["project"]]
        skills = [{"skillId": g[r.line]["member_skill"][0], "proficiency": PROF[r.cells["숙련도"]]}
                  for r in p.formal_skills if g[r.line]["member_skill"] and r.cells.get("숙련도") in PROF]
        years = re.match(r"[\d.]+", p.career_summary[0].cells["전체 경력"]) if p.career_summary else None
        out.append({"employeeId": fid, "careerYears": float(years[0]) if years else None, "skills": skills, "projects": projects})
    return out


def query(conds: list, extra: dict) -> dict:
    filters = {**extra}
    for _, field, sid in conds:
        filters.setdefault(field, []).append(sid)
    return {"type": "query", "intent": "employee_search", "filters": filters, "target": {},
            "resolved": [{"text": t, "field": f, "standardIds": [i], "status": "linked"} for t, f, i in conds]}


def check(r: dict) -> dict:
    ranked = [x for x in r["rows"] if x["rank"]]
    keys = [k for k in r["axes"] if k != "career"]
    by_rec = all((a["recommend"] or 0) >= (b["recommend"] or 0) for a, b in zip(ranked, ranked[1:]))
    out = {"순위 = 추천도 순": by_rec}
    if len(keys) == 1 and all(keys[0] in x["detail"] for x in ranked):   # 등급이 있는 조건 (경력·투입 가능 제외)
        k = keys[0]
        lex = [(-"하중상".index(x["detail"][k]["grade"]), -x["detail"][k]["rows"]) for x in ranked]
        out["조건 1개: 등급 → 관련 행 순"] = lex == sorted(lex)
    return out


def main() -> None:
    everyone = people()
    report, ok = {}, True
    for name, (conds, extra) in QUESTIONS.items():
        q = query(conds, extra)
        found = search.search({"filters": q["filters"], "askedAt": ASKED}, everyone)["candidates"]
        r = evaluate.run({"query": q, "askedAt": ASKED}, {"search_people": {"candidates": found}})["ranked"]
        checks = check(r)
        ok &= all(checks.values())
        label = {c["key"]: c["label"] for c in r["conditions"]}
        top = [{"employeeId": x["employeeId"], "recommend": x["recommend"], "careerYears": next(p["careerYears"] for p in found if p["employeeId"] == x["employeeId"]),
                **{label[k]: {"value": x["scores"][k], **x["detail"].get(k, {})} for k in r["axes"]}} for x in r["rows"][:10]]
        report[name] = {"candidates": len(found), "axes": [label[k] for k in r["axes"]], "checks": checks, "top10": top}
        print(f"\n## {name}: 후보 {len(found)}명 · 축 {report[name]['axes']} · 검사 {checks}")
        for t in top[:5]:
            print("  ", t)
    # 기록된 숙련도 vs 규칙 (Java·Linux 보유자)
    agree = collections.Counter()
    for name in ("Java 개발자", "경력 10년 이상 Linux"):
        sid = QUESTIONS[name][0][0][2]
        ms = evaluate.member_skill_ids().get(sid, [])
        for p in everyone:
            rec = [s["proficiency"] for s in p["skills"] if s["skillId"] in ms]
            if rec:
                n = sum(sid in pr["skillIds"] for pr in p["projects"])
                agree[(name, "+".join("하중상"[v - 1] for v in rec) == proficiency(p["careerYears"] or 0, n))] += 1
    report["기록 숙련도 = 규칙(경력 + 그 기술 행)"] = {f"{k[0]} {'일치' if k[1] else '다름'}": v for k, v in sorted(agree.items())}
    print("\n기록 숙련도 vs 규칙:", report["기록 숙련도 = 규칙(경력 + 그 기술 행)"])
    path = os.path.join(ROOT, "out", "eval", "recommend.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(("통과" if ok else "검사 실패") + f" → {path}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
