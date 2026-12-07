"""항목별 평가 도구(src/chatbot/evaluate.py) 실험: Noul 노이즈 · Jev 평가 인원 상한

    python eval/evaluate_tool.py noise            # 같은 사람·조건을 캐시 없이 3번 → 표준편차 (evaluate.NOISE 근거)
    python eval/evaluate_tool.py limit            # 전원 1번 평가 → 앞 30·60·120명만 평가했다면 축·상위 10명이 얼마나 바뀌나

후보: 가상 프로필 200명 (data/generated + 정답지 data/gold, 로컬 seed.py 와 같은 방식) → 서버 사람별 상세 모양
검색: 사람 찾기 도구가 아직 없어서, 질문 조건 표준 ID 중 하나라도 맞는 사람을 직원 ID 순으로 (실험용 근사)
질문: QUESTIONS 를 질문 해석(query.respond, LLM)으로 돌려 조건을 만든다 (LLM 답은 캐시)
결과: out/eval/evaluate_tool_<모드>.json
"""
import collections
import concurrent.futures
import json
import os
import re
import statistics as st
import sys
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "chatbot"))
import query  # noqa: E402  (src 하위 경로도 넣는다)
import evaluate  # noqa: E402
import judge  # noqa: E402

ASKED = "2026-12-04"
QUESTIONS = ["결제 시스템 설계 경험 있는 Java 개발자", "금융 도메인에서 PM 해본 사람", "SK텔레콤 프로젝트 해본 데이터 엔지니어",
             "Kubernetes랑 AWS 둘 다 써본 사람", "물류 정산 시스템 구축해 본 백엔드 개발자"]
REPEAT, NOISE_PEOPLE = 3, 20
LIMITS = (30, 60, 120)


def day(s):
    m = re.fullmatch(r"(\d{4})-?(\d{2})-?(\d{2})", s or "")
    return "-".join(m.groups()) if m else None


def people() -> list[dict]:
    """정답지 → 사람별 상세 [{employeeId, careerYears, skills, projects}] (seed.py 와 같은 칸 해석)"""
    gold = collections.defaultdict(lambda: collections.defaultdict(lambda: collections.defaultdict(list)))
    for line in open(os.path.join(ROOT, "data", "gold", "gold_normalize.jsonl"), encoding="utf-8"):
        g = json.loads(line)
        if re.fullmatch(r"[A-Z]{1,3}\d{1,4}", str(g["gold"])):
            gold[g["file_id"]][g["line"]][g["field"]].append(g["gold"])
    out = []
    for fid in sorted(gold):
        md = open(os.path.join(ROOT, "data", "generated", f"{fid}.md"), encoding="utf-8").read().splitlines()
        career = re.search(r"\|\s*([\d.]+)년\s*\|", "\n".join(md))
        projects = []
        for n, r in gold[fid].items():
            if r.get("project"):
                cells = [c.strip() for c in md[n - 1].strip().strip("|").split("|")]
                projects.append({"projectId": r["project"][0], "roleIds": r.get("role", []), "skillIds": r.get("skills", []),
                                 "start": day(cells[1] if len(cells) == 4 else cells[-2]),
                                 "end": day(cells[2] if len(cells) == 4 else cells[-1])})
        skills = sorted({i for r in gold[fid].values() for i in r.get("member_skill", [])})
        out.append({"employeeId": fid, "careerYears": float(career[1]) if career else None,
                    "skills": [{"skillId": s} for s in skills], "projects": projects})
    return out


def search(all_people: list[dict], q: dict) -> list[dict]:
    """실험용 검색: 질문 조건 표준 ID 중 하나라도 프로젝트(또는 그 고객사·도메인)에 있는 사람"""
    from score import project_links
    clients, domains = project_links()
    want = {i for r in q.get("resolved") or [] if r.get("status") == "linked" for i in r.get("standardIds") or []}
    hit = lambda p: want & ({p["projectId"], *p["roleIds"], *p["skillIds"], *clients.get(p["projectId"], []), *domains.get(p["projectId"], [])})
    return [d for d in all_people if any(hit(p) for p in d["projects"])]


def interpret(text: str) -> dict:
    r = query.respond({"question": text, "askedAt": ASKED})
    if r.get("type") != "query":
        raise SystemExit(f"질문 해석이 query 가 아님: {text} → {r}")
    return r


def conditions(q: dict) -> list[dict]:
    return [{"key": f"c{i}", **c} for i, c in enumerate(evaluate.base_conditions(q))]


def score_all(found: list[dict], q: dict, conds: list[dict]) -> list[dict]:
    with concurrent.futures.ThreadPoolExecutor(evaluate.WORKERS) as pool:
        scores = list(pool.map(lambda d: evaluate.judge_one(d, q, conds, ASKED), found))
    return [{"employeeId": d["employeeId"], "scores": s} for d, s in zip(found, scores)]


def noise(all_people):
    """캐시를 끄고 같은 사람·조건을 REPEAT 번 → (사람, 조건)마다 표준편차"""
    judge.USE_CACHE = False
    sds, report = [], []
    for text in QUESTIONS:
        q = interpret(text)
        conds, found = conditions(q), search(all_people, q)[:NOISE_PEOPLE]
        runs = [score_all(found, q, conds) for _ in range(REPEAT)]
        part = []
        for i in range(len(found)):
            for c in conds:
                vals = [run[i]["scores"][c["key"]] for run in runs]
                if None not in vals:
                    part.append(st.pstdev(vals))
        sds += part
        report.append({"question": text, "conditions": [c["label"] for c in conds], "people": len(found),
                       "pairs": len(part), "meanSd": round(st.mean(part), 4) if part else None, "maxSd": round(max(part), 4) if part else None})
        print(f"{text}: 조건 {[c['label'] for c in conds]} · {len(found)}명 · 평균 SD {report[-1]['meanSd']} · 최대 {report[-1]['maxSd']}")
    q90 = sorted(sds)[int(len(sds) * 0.9)] if sds else None
    summary = {"pairs": len(sds), "meanSd": round(st.mean(sds), 4), "p90Sd": round(q90, 4), "maxSd": round(max(sds), 4),
               "currentNoise": evaluate.NOISE}
    print(f"\n전체 {len(sds)}쌍: 평균 SD {summary['meanSd']} · 상위 10% {summary['p90Sd']} · 최대 {summary['maxSd']} (지금 NOISE {evaluate.NOISE})")
    return {"summary": summary, "questions": report}


def limit(all_people):
    """전원 평가 1번 (캐시) → 앞 N명만 평가했다면: 축이 같은지, 상위 10명이 얼마나 겹치는지"""
    report = []
    for text in QUESTIONS:
        q = interpret(text)
        conds, found = conditions(q), search(all_people, q)
        t = time.time()
        rows = score_all(found, q, conds)
        secs = round(time.time() - t, 1)
        full_axes, _ = evaluate.pick_axes(conds, rows)
        full_top = [r["employeeId"] for r in evaluate.order([dict(r) for r in rows], full_axes)[:evaluate.TOP]]
        line = {"question": text, "conditions": [c["label"] for c in conds], "people": len(found), "secondsAll": secs,
                "axesAll": full_axes, "limits": {}}
        for n in LIMITS:
            cut = [dict(r) if i < n else {**r, "scores": {k: None for k in r["scores"]}} for i, r in enumerate(rows)]
            axes, _ = evaluate.pick_axes(conds, cut)
            top = [r["employeeId"] for r in evaluate.order(cut, axes)[:evaluate.TOP]]
            line["limits"][n] = {"axes": axes, "sameAxes": axes == full_axes, "top10Overlap": len(set(top) & set(full_top))}
        report.append(line)
        cells = " · ".join(f"{n}명: 축 {'같음' if v['sameAxes'] else '다름'} 상위10 {v['top10Overlap']}/10" for n, v in line["limits"].items())
        print(f"{text}: {len(found)}명 ({secs}초, 축 {full_axes}) | {cells}")
    return {"questions": report}


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "limit"
    result = {"noise": noise, "limit": limit}[mode](people())
    os.makedirs(os.path.join(ROOT, "out", "eval"), exist_ok=True)
    with open(os.path.join(ROOT, "out", "eval", f"evaluate_tool_{mode}.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
