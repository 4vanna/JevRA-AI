"""후보 랭킹 평가 (JEV-136): 가상 프로필로 가짜 DB → 질문 세트 정답 query로 조회 → 정답 등급과 비교

    python eval/rank.py --set dev              # 자세히 (질문별 줄 포함)
    python eval/rank.py --set val --summary    # 검증용은 합계만

가짜 DB    개발용 가상 프로필 200건 + 정규화 정답지(표준 ID). 프로젝트 행 = projectId·roleIds·skillIds·기간,
           보유기술·직무·스킬셋, 총 경력. 투입 가능 시작 = 마지막 프로젝트 종료 다음 달 (기준일보다 이르면 기준일 달,
           진행 중이면 기준일 1~6개월 뒤로 사람마다 고정)
조회       정답 query의 역량 조건 중 하나라도 맞는 사람 (OR) 중 무작위 30명, 순서도 무작위 (= BE 순서)
           BE가 실제로 AND로 거르면 모두 '잘 맞음'이라 순위를 잴 수 없어서, 일부만 맞는 사람이 섞인 목록으로 잰다
정답 등급  규칙 (Jev와 별개 기준):
           GOOD     조건을 모두 충족하고, 기술은 프로젝트에서 직접 씀 (보유기술만으로는 GOOD 아님),
                    비슷한 프로젝트는 같은 프로젝트·같은 고객사 (같은 도메인만이면 PARTIAL)
           PARTIAL  조건 하나 이상 충족
           POOR     하나도 충족 못 함
지표       상위 10명 중 GOOD 비율 (GOOD이 10명 미만이면 그 수로 나눔), nDCG@10 (GOOD 2 · PARTIAL 1),
           Jev 등급과 정답 등급 일치, 적합도 구간별 GOOD 비율. 비교: BE 순서(무작위), 미충족 수 순 규칙

정답 등급이 규칙(reasons·unmet)으로 정해지므로 '미충족 수 순 규칙'은 상한에 가깝다. Jev는 이 상한에 얼마나 다가가는지와
적합도 눈금이 맞는지(GOOD 확률이 높으면 실제 GOOD인지)를 본다. 검증용은 합계만 보고 고치지 않는다.
"""
import argparse
import collections
import glob
import json
import math
import os
import random
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path[:0] = [os.path.join(ROOT, "src", d) for d in ("chatbot", "preprocess", "normalize")]
import rank  # noqa: E402
from parser import parse_profile  # noqa: E402
from preprocess import preprocess_profile  # noqa: E402

N = rank.MAX_JUDGED
TOP = 10
GAIN = {"GOOD": 2, "PARTIAL": 1, "POOR": 0}


def month(d):
    return d[:7] if d else None


def build_db(asked_at: str) -> list[dict]:
    gold = {}
    with open(os.path.join(ROOT, "data", "gold", "gold_normalize.jsonl"), encoding="utf-8") as f:
        for line in f:
            g = json.loads(line)
            if g.get("mention_id") and isinstance(g.get("gold"), str) and g["gold"][:1].isalpha() and ":" not in g["gold"] \
                    and g["gold"] != "EXCLUDED":
                gold[g["mention_id"]] = g["gold"]
    db = []
    for path in sorted(glob.glob(os.path.join(ROOT, "data", "generated", "*.md"))):
        pre = preprocess_profile(parse_profile(path))
        rows, c = {}, {"employeeId": pre["member_id"], "careerYears": (pre.get("profile_career") or {}).get("total_years"),
                       "jobIds": [], "skillsetIds": [], "memberSkillIds": [], "projects": []}
        for m in pre["mentions"]:
            sid = gold.get(m["mention_id"])
            if not sid:
                continue
            t = m["type"]
            if t in ("PROJECT", "ROLE", "SKILL"):
                ctx = m["context"]
                p = rows.setdefault(m["row_id"], {"projectId": None, "roleIds": [], "skillIds": [], "start": month(ctx.get("start")),
                                                  "end": None if ctx.get("ongoing") else month(ctx.get("end"))})
                if t == "PROJECT":
                    p["projectId"] = sid
                else:
                    p["roleIds" if t == "ROLE" else "skillIds"].append(sid)
            elif t == "MEMBER_SKILL":
                c["memberSkillIds"].append(sid)
            elif t == "SKILLSET" and sid not in c["skillsetIds"]:
                c["skillsetIds"].append(sid)
            elif t == "JOB" and sid not in c["jobIds"]:
                c["jobIds"].append(sid)
        c["projects"] = [p for p in rows.values() if p["projectId"]]
        last = max((p["end"] or "9999-12" for p in c["projects"]), default=None)
        if last == "9999-12":                    # 진행 중: 기준일 1~6개월 뒤 (사람마다 고정)
            avail = month(asked_at)
            for _ in range(random.Random(c["employeeId"]).randint(1, 6)):
                avail = _next_month(avail)
        else:
            avail = max(_next_month(last), month(asked_at)) if last else month(asked_at)
        c["availableFrom"] = avail
        db.append(c)
    return db


def _next_month(ym: str) -> str:
    y, m = map(int, ym.split("-"))
    return f"{y + m // 12}-{m % 12 + 1:02d}"


def label(c: dict, query: dict, asked_at: str) -> str:
    reasons, unmet = rank.match(c, query, asked_at)
    if not reasons:
        return "POOR"
    direct = all(r.get("projectIds") for r in reasons if r["field"] == "skillIds") \
        and all(r["basis"] != "domain" for r in reasons if r["field"] == "similarToProjectId")   # 같은 도메인만은 '비슷함' 약함
    return "GOOD" if not unmet and direct else "PARTIAL"


def ndcg(labels: list[str], ideal: list[str]) -> float:
    dcg = lambda xs: sum(GAIN[x] / math.log2(i + 2) for i, x in enumerate(xs[:TOP]))
    best = dcg(sorted(ideal, key=lambda x: -GAIN[x]))
    return dcg(labels) / best if best else 1.0


def precision(labels: list[str], ideal: list[str]) -> float | None:
    good = ideal.count("GOOD")
    return labels[:TOP].count("GOOD") / min(TOP, good) if good else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="dev")
    ap.add_argument("--summary", action="store_true", help="합계만 (검증용)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--good-only", action="store_true", help="조건을 모두 충족한 사람끼리만: 경험이 많은 사람을 위로 올리는지")
    ap.add_argument("--max-projects", type=int, help=f"후보 한 명당 근거 프로젝트 수 (기본 {rank.MAX_PROJECTS})")
    args = ap.parse_args()
    if args.max_projects:
        rank.MAX_PROJECTS = args.max_projects
    sizes = []                                  # 요청 글자 수 (state + 질문들)
    real_call = rank.jev_call
    def sized_call(state, questions, **kw):
        sizes.append(len(state) + len(json.dumps(questions, ensure_ascii=False)))
        return real_call(state, questions, **kw)
    rank.jev_call = sized_call
    summary = args.summary or args.set in ("val", "test")
    if args.set == "test":
        sys.exit("시험용은 이 스크립트로 보지 않는다")

    items = [json.loads(l) for l in open(os.path.join(ROOT, "data", "questions", f"{args.set}.jsonl"), encoding="utf-8")]
    items = [x for x in items if x["gold"]["type"] == "query" and x["gold"]["query"]["intent"] in rank.TARGET_INTENTS
             and rank.has_competency(x["gold"]["query"])]
    db = build_db(items[0]["asked_at"]) if items else []
    rng = random.Random(args.seed)
    scores = collections.defaultdict(list)
    agree, bins, used, skipped = collections.Counter(), collections.defaultdict(collections.Counter), 0, 0
    if args.good_only:
        return good_only(items, db, rng, summary, args.set, sizes)
    for x in items:
        q, asked = x["gold"]["query"], x["asked_at"]
        pool = [c for c in db if label(c, q, asked) != "POOR"]
        pool += rng.sample([c for c in db if c not in pool], min(len(db) - len(pool), max(0, N // 3)))   # 안 맞는 사람도 섞음
        if len(pool) < 2:
            skipped += 1
            continue
        cands = rng.sample(pool, min(N, len(pool)))
        gold = {c["employeeId"]: label(c, q, asked) for c in cands}
        ideal = list(gold.values())
        if ideal.count("GOOD") == 0 or ideal.count("GOOD") == len(ideal):
            skipped += 1                      # 다 같으면 순위를 잴 수 없음
            continue
        used += 1
        out = rank.rank({"question": x["question"], "askedAt": asked, "query": q, "candidates": cands})
        orders = {"jev": [r["employeeId"] for r in out["ranked"]],
                  "be": [c["employeeId"] for c in cands],
                  "rule": [c["employeeId"] for c in sorted(cands, key=lambda c: len(rank.match(c, q, asked)[1]))]}
        for name_, order in orders.items():
            labels = [gold[e] for e in order]
            scores[(name_, "ndcg")].append(ndcg(labels, ideal))
            if (p := precision(labels, ideal)) is not None:
                scores[(name_, "p10")].append(p)
        scores[("jev", "fallback")].append(out["method"] != "jev")
        for r in out["ranked"]:
            if r["fitLabel"]:
                agree[(gold[r["employeeId"]], r["fitLabel"])] += 1
                b = min(int(r["fitScore"] * 5), 4) / 5
                bins[b][gold[r["employeeId"]]] += 1
        if not summary:
            print(f"{x['id']} {q['intent']:<19} GOOD {ideal.count('GOOD'):>2}/{len(ideal)}  "
                  f"nDCG jev {scores[('jev', 'ndcg')][-1]:.2f} rule {scores[('rule', 'ndcg')][-1]:.2f} be {scores[('be', 'ndcg')][-1]:.2f}  "
                  f"{x['question'][:40]}")

    avg = lambda k: sum(scores[k]) / len(scores[k]) if scores[k] else float("nan")
    print_sizes(sizes)
    print(f"\n== {args.set}: 질문 {used}개 (대상 목적·역량 조건 {len(items)}개 중, 등급이 다 같거나 후보 부족 {skipped}개 제외)")
    print(f"{'':6} {'상위10 GOOD':>11} {'nDCG@10':>8}")
    for name_, title in (("jev", "Jev"), ("rule", "규칙"), ("be", "BE순서")):
        print(f"{title:6} {avg((name_, 'p10')):>11.1%} {avg((name_, 'ndcg')):>8.3f}")
    print(f"Jev 실패(BE 순서로 대체) {sum(scores[('jev', 'fallback')])}건")
    total = sum(agree.values())
    same = sum(v for (g, j), v in agree.items() if g == j)
    print(f"\nJev 등급 = 정답 등급 {same}/{total} ({same / total:.1%})" if total else "")
    if total:
        print("정답\\Jev  " + "  ".join(f"{j:>7}" for j in GAIN))
        for g in GAIN:
            print(f"{g:<9} " + "  ".join(f"{agree[(g, j)]:>7}" for j in GAIN))
        print("\n적합도 구간  후보 수  GOOD 비율  POOR 비율")
        for b in sorted(bins, reverse=True):
            n = sum(bins[b].values())
            print(f"{b:.1f}~{b + 0.2:.1f}    {n:>6}  {bins[b]['GOOD'] / n:>8.1%}  {bins[b]['POOR'] / n:>8.1%}")


def print_sizes(sizes):
    if sizes:
        sizes = sorted(sizes)
        print(f"요청 크기(글자): 중간 {sizes[len(sizes) // 2]:,} · 최대 {sizes[-1]:,}")


def strength(c: dict, q: dict, asked: str) -> int:
    """경험 많음: 조건의 근거가 된 프로젝트 수 (조건을 모두 충족한 사람끼리 비교할 때 정답)"""
    reasons, _ = rank.match(c, q, asked)
    return len({p for r in reasons for p in r.get("projectIds") or []})


def good_only(items, db, rng, summary, set_name, sizes):
    """조건을 모두 충족한 사람(GOOD)만 넣었을 때: 근거 프로젝트가 많은 사람을 위로 올리는지 (BE가 AND로 거른 경우)"""
    res = collections.defaultdict(list)
    for x in items:
        q, asked = x["gold"]["query"], x["asked_at"]
        good = [c for c in db if label(c, q, asked) == "GOOD"]
        if len(good) < 5:
            continue
        cands = rng.sample(good, min(N, len(good)))
        gain = {c["employeeId"]: strength(c, q, asked) for c in cands}
        if len(set(gain.values())) == 1:
            continue
        out = rank.rank({"question": x["question"], "askedAt": asked, "query": q, "candidates": cands})
        ideal = sorted(gain.values(), reverse=True)
        dcg = lambda xs: sum(g / math.log2(i + 2) for i, g in enumerate(xs[:TOP]))
        for name_, order in (("jev", [r["employeeId"] for r in out["ranked"]]), ("be", [c["employeeId"] for c in cands])):
            res[name_].append(dcg([gain[e] for e in order]) / dcg(ideal))
        res["n"].append(len(cands))
        if not summary:
            print(f"{x['id']} {q['intent']:<19} GOOD {len(cands):>2}명  근거 수 {min(gain.values())}~{max(gain.values())}  "
                  f"nDCG jev {res['jev'][-1]:.2f} be {res['be'][-1]:.2f}  {x['question'][:40]}")
    avg = lambda k: sum(res[k]) / len(res[k]) if res[k] else float("nan")
    print(f"\n== {set_name} (모두 충족한 사람끼리): 질문 {len(res['jev'])}개, 평균 {avg('n'):.1f}명")
    print(f"근거 프로젝트 수 기준 nDCG@10  Jev {avg('jev'):.3f} · BE순서 {avg('be'):.3f}")
    print_sizes(sizes)


if __name__ == "__main__":
    main()
