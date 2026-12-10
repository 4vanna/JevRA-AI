"""Jev 판정 평가 (정답지 대조) — 개발용 가상 프로필 전용. 시험용 데이터에는 쓰지 않는다.

사용법 (저장소 루트에서):
    python eval/judge.py --target 100                    # 소량: Jev 판정 mention이 100건 이상 될 때까지 행을 무작위로 뽑는다
    python eval/judge.py --all --model jev               # 전체 평가 (fallback 끔: 모델 하나의 실력만 본다)
    python eval/judge.py --report out/judge/all.jsonl    # 저장된 결과로 다시 집계만 (호출 X)

    # 추가 실험
    python eval/judge.py --target 50 --seed 3 --no-cache --name repeat1   # 재현성: 같은 표본 두 번
    python eval/judge.py --target 50 --seed 3 --no-cache --name repeat2
    python eval/judge.py --compare out/judge/repeat1.jsonl out/judge/repeat2.jsonl
    python eval/judge.py --target 300 --seed 5 --no-context --name nocontext   # 행 문맥(state) 빼기
    python eval/judge.py --target 100 --model gemini_decision                 # 다른 모델만으로
    python eval/judge.py --target 100 --alias                                 # 별칭 재사용 켬 (기본은 끔: 외운 답 방지)
    python eval/judge.py --all --model jev --no-neighbors --name a   # #45 비교: 인접 행 빼기 (--no-t1: 기술 T1 질문 빼기)
    python eval/judge.py --target 1000 --seed 21 --model jev --version jev-preview --name preview   # 버전 비교

출력
    유형별 정답률, 확신도 구간별 정답률, 기준값별 자동화율·자동 확정 정밀도·위험한 오류,
    난이도·변형 규칙별 정답률, 토큰·비용, 틀린 예시
    out/judge/<name>.jsonl : mention별 판정 결과 + 정답 (--report로 다시 집계)
"""
import argparse
import collections
import concurrent.futures
import glob
import json
import os
import random
import statistics
import sys
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "preprocess"))
sys.path.insert(0, os.path.join(ROOT, "src", "normalize"))
from candidates import resolve  # noqa: E402
import judge  # noqa: E402
from parser import parse_profile  # noqa: E402
from preprocess import preprocess_profile  # noqa: E402

HR = ("HR_REVIEW:UNDECIDABLE", "HR_REVIEW:NEW")
BINS = [(0.9, 1.01), (0.8, 0.9), (0.7, 0.8), (0.6, 0.7), (0.5, 0.6), (0.0, 0.5)]
# 보기 언어 실험 (--ko-fields): 보기 설명의 칸 이름을 한국어로만
KO_FIELDS = {"legal_name": "법인명", "english_abbreviation": "영문 약칭", "group_name": "그룹", "business_type": "사업 유형",
             "stage": "단계", "project_year": "연도", "start_date": "시작", "end_date": "종료",
             "domain_id": "도메인", "kind": "종류",
             "cert_type": "자격 구분", "issuer": "발급기관", "job_id": "직무", "from_year": "사용 시작",
             "to_year": "사용 종료", "category": "분류"}
THRESHOLDS = [0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.99]


def pct(a: int, b: int) -> str:
    return f"{a / b:6.1%}" if b else "     -"


# ---------------------------------------------------------------------------
# 판정 실행
# ---------------------------------------------------------------------------

def load_rows(profiles: str, gold: dict) -> dict:
    rows = collections.defaultdict(list)
    for path in sorted(glob.glob(profiles)):
        for m in preprocess_profile(parse_profile(path))["mentions"]:
            if m["mention_id"] in gold:
                rows[m["row_id"]].append(m)
    return rows


def pick(rows: dict, target: int | None, seed: int) -> list[str]:
    """target 없으면 전체 행 (규칙만으로 끝나는 행 포함: 자동화율 분모). 있으면 Jev로 갈 행을 무작위로."""
    if target is None:
        return list(rows)
    order = list(rows)
    random.Random(seed).shuffle(order)
    picked, n = [], 0
    for rid in order:
        k = sum(resolve(m)["decision"] is None for m in rows[rid])
        if k:
            picked.append(rid)
            n += k
        if n >= target:
            break
    return picked


def run(rows: dict, picked: list[str], gold: dict, out_path: str, workers: int, near: bool = True,
        use_alias: bool = False) -> tuple[list[dict], collections.Counter]:
    records, usage = [], collections.Counter()
    by_file = collections.defaultdict(list)
    for ms in rows.values():
        by_file[ms[0]["row_id"].split(":")[0]] += ms
    near_of = lambda r: judge.neighbors(by_file[r.split(":")[0]], r)
    with open(out_path, "w", encoding="utf-8") as out, \
            concurrent.futures.ThreadPoolExecutor(workers) as pool:
        for i, (rid, (results, u)) in enumerate(zip(picked, pool.map(lambda r: judge.judge_row(rows[r], near_of(r) if near else None, use_alias), picked)), 1):
            usage.update(u)
            ms = {m["mention_id"]: m for m in rows[rid]}
            for r in results:
                m, g = ms[r["mention_id"]], gold[r["mention_id"]]
                rec = {**r, "type": m["type"], "raw": m["raw"], "gold": g["gold"], "rules": g["rules"], "level": g["level"],
                       "unseen": g.get("unseen")}      # 시험용 정답지만: 개발용 정답지에 없던 표기
                records.append(rec)
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            print(f"\r{i}/{len(picked)}행", end="", flush=True)
    print()
    return records, usage


# ---------------------------------------------------------------------------
# 집계
# ---------------------------------------------------------------------------

def route(r: dict, t: float) -> str:
    """기준값 t에서 이 판정이 어디로 가는지: auto(자동 확정) / hr(사람 검토)"""
    if r["by"] == "rule":
        return "auto"
    if r["by"] == "error" or r["decision"] in HR or r["confidence"] < t:
        return "hr"
    return "auto"


def report(records: list[dict], show_wrong: int):
    model = [r for r in records if r["by"] != "rule"]

    # 1. 유형별
    s = collections.defaultdict(collections.Counter)
    for r in records:
        by = "rule" if r["by"] == "rule" else "model"
        s[r["type"]][by] += 1
        s[r["type"]][f"{by} 정답"] += r["decision"] == r["gold"]
    total = collections.Counter()
    print(f"{'유형':<12}{'모델':>6}{'모델정답':>9}{'규칙':>7}{'규칙정답':>9}{'전체정답':>9}")
    for t, st in list(s.items()) + [("합계", None)]:
        if st is None:
            st = total
        else:
            total.update(st)
        print(f"{t:<12}{st['model']:>6}{pct(st['model 정답'], st['model']):>9}{st['rule']:>7}{pct(st['rule 정답'], st['rule']):>9}"
              f"{pct(st['model 정답'] + st['rule 정답'], st['model'] + st['rule']):>9}")
    print("판정 주체:", dict(collections.Counter(r["by"] for r in records)))

    # 2. 확신도 구간별 (모델 판정의 1순위가 맞는 비율 → review 기준값 근거)
    print("\n확신도 구간별 (모델 판정):")
    for lo, hi in BINS:
        b = [r for r in model if r["by"] != "error" and lo <= r["confidence"] < hi]
        print(f"  {lo:.1f} 이상 {min(hi, 1.0):.1f} 미만: {len(b):>5}건, 1순위 정답 {pct(sum(r['decision'] == r['gold'] for r in b), len(b))}")

    # 3. 기준값별 (auto 기준값 근거). 위험한 오류 = 자동 확정했는데 틀림 (틀린 ID·틀린 EXCLUDED → 사람이 못 봄)
    print("\n기준값별 (auto 이상 자동 확정, 미만·HR 라벨은 사람 검토):")
    print(f"  {'기준':>5}{'자동화율':>9}{'자동정밀도':>10}{'위험오류':>8}{'|':>3}{'모델 자동':>9}{'모델정밀도':>10}{'HR건수':>8}{'HR 제안정답':>11}")
    for t in THRESHOLDS:
        auto = [r for r in records if route(r, t) == "auto"]
        auto_m = [r for r in model if route(r, t) == "auto"]
        hr = [r for r in model if route(r, t) == "hr" and r["gold"] not in HR]   # 사람이 고를 표준값이 있는 건
        bad = sum(r["decision"] != r["gold"] for r in auto)
        print(f"  {t:>5.2f}{pct(len(auto), len(records)):>9}{pct(len(auto) - bad, len(auto)):>10}{bad:>8}{'|':>3}"
              f"{pct(len(auto_m), len(model)):>9}{pct(sum(r['decision'] == r['gold'] for r in auto_m), len(auto_m)):>10}"
              f"{len(hr):>8}{pct(sum(r['decision'] == r['gold'] for r in hr), len(hr)):>11}")

    # 4. 오류 종류 (기준값 없이 모델 답 그대로 쓸 때)
    kinds = collections.Counter()
    for r in model:
        if r["decision"] == r["gold"]:
            continue
        if r["decision"] in HR or r["by"] == "error":
            kinds["안전 (HR로 감)"] += 1
        elif r["decision"] == "EXCLUDED":
            kinds["위험 (틀린 EXCLUDED)"] += 1
        else:
            kinds["위험 (틀린 ID)"] += 1
    print("\n모델 오답 종류 (기준값 적용 전):", dict(kinds))

    # 5. 난이도·변형 규칙별 (모델 판정만)
    lv, rl = collections.Counter(), collections.Counter()
    for r in model:
        ok = r["decision"] == r["gold"]
        lv[(r["level"], "n")] += 1
        lv[(r["level"], "ok")] += ok
        for x in r["rules"] or ["(변형 없음)"]:
            rl[(x, "n")] += 1
            rl[(x, "ok")] += ok
    print("\n난이도별 (모델 판정):", ", ".join(f"{k} {pct(lv[(k, 'ok')], lv[(k, 'n')]).strip()} ({lv[(k, 'n')]})"
                                         for k in sorted({k for k, _ in lv}, key=str)))
    print("변형 규칙별 (모델 판정, 정답률 낮은 순 15개):")
    rules = sorted({k for k, _ in rl}, key=lambda k: rl[(k, "ok")] / rl[(k, "n")])
    for k in rules[:15]:
        print(f"  {k:<22}{rl[(k, 'n')]:>6}건  {pct(rl[(k, 'ok')], rl[(k, 'n')])}")

    # 6. 처음 보는 표기 (시험용 정답지의 unseen): 개발용에서 본 표기와 나눠 본다
    if any(r.get("unseen") is not None for r in records):
        auto_t = lambda r: judge.auto_threshold(None, r["type"]) or 0.8   # 실제 운영 기준 (프로젝트 0.7, 나머지 0.8)
        print("\n처음 보는 표기 (개발용 정답지에 없던 표기, 유형별 기준값):")
        print(f"  {'구분':<10}{'건수':>7}{'전체정답':>9}{'자동화율':>9}{'자동정밀도':>10}{'위험오류':>8}")
        for name, part in (("처음 봄", [r for r in records if r.get("unseen")]),
                           ("본 적 있음", [r for r in records if r.get("unseen") is False])):
            auto = [r for r in part if route(r, auto_t(r)) == "auto"]
            bad = sum(r["decision"] != r["gold"] for r in auto)
            print(f"  {name:<10}{len(part):>7}{pct(sum(r['decision'] == r['gold'] for r in part), len(part)):>9}"
                  f"{pct(len(auto), len(part)):>9}{pct(len(auto) - bad, len(auto)):>10}{bad:>8}")

    wrong = [r for r in model if r["decision"] != r["gold"]]
    wrong.sort(key=lambda r: -r["confidence"])          # 확신도 높은 오답부터 (기준값을 깨는 건)
    print(f"\n틀린 예시 {len(wrong)}건 중 확신도 높은 {min(len(wrong), show_wrong)}건:")
    for r in wrong[:show_wrong]:
        print("  ", (r["type"], r["raw"], r["decision"], r["gold"], round(r["confidence"], 2), r["rules"]))


def compare(a_path: str, b_path: str):
    """재현성: 같은 mention의 두 결과가 같은지"""
    def load(p):
        with open(p, encoding="utf-8") as f:
            return {r["mention_id"]: r for r in map(json.loads, f) if r["by"] != "rule"}
    a, b = load(a_path), load(b_path)
    both = sorted(a.keys() & b.keys())
    if not both:
        return print("겹치는 판정 없음")
    same = sum(a[k]["decision"] == b[k]["decision"] for k in both)
    gap = sorted(abs(a[k]["confidence"] - b[k]["confidence"]) for k in both)
    print(f"모델 판정 {len(both)}건: 같은 답 {pct(same, len(both)).strip()}, "
          f"확신도 차이 중앙값 {gap[len(gap) // 2]:.3f} / 최대 {gap[-1]:.3f}")
    for k in both:
        if a[k]["decision"] != b[k]["decision"]:
            print("  ", (a[k]["type"], a[k]["raw"], a[k]["decision"], round(a[k]["confidence"], 2),
                         b[k]["decision"], round(b[k]["confidence"], 2), "정답", a[k]["gold"]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=int, default=100, help="Jev로 판정할 mention 수 (대략)")
    ap.add_argument("--all", action="store_true", help="전체 행 (규칙만으로 끝나는 행 포함)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--name", help="결과 파일 이름 (기본: --all이면 all, 아니면 seed)")
    ap.add_argument("--profiles", default=os.path.join(ROOT, "data", "generated", "*.md"))
    ap.add_argument("--gold", default=os.path.join(ROOT, "data", "gold", "gold_normalize.jsonl"))
    ap.add_argument("--show-wrong", type=int, default=15)
    ap.add_argument("--model", help="models.yml의 모델 키. 지정하면 그 모델만 쓴다 (fallback 끔)")
    ap.add_argument("--version", help="모델 버전만 바꿔 비교 (예: jev-latest, jev-preview). 기본은 models.yml")
    ap.add_argument("--workers", type=int, default=8, help="동시 요청 수")
    ap.add_argument("--no-cache", action="store_true", help="캐시를 읽지 않고 새로 호출 (재현성 시험)")
    ap.add_argument("--no-context", action="store_true", help="행 문맥(state)을 비우고 묻기 (문맥 효과 실험)")
    ap.add_argument("--ko-fields", action="store_true", help="보기 설명 칸 이름을 한국어로만 (언어 실험)")
    ap.add_argument("--no-neighbors", action="store_true", help="인접 행 프로젝트명 빼기 (비교용)")
    ap.add_argument("--alias", action="store_true", help="별칭 읽기·쓰기 켬 (기본 끔: 외운 답 방지)")
    ap.add_argument("--no-t1", action="store_true", help="기술 조각 T1 질문 끄기 (비교용)")
    ap.add_argument("--report", metavar="JSONL", help="저장된 결과로 집계만 (호출 X)")
    ap.add_argument("--compare", nargs=2, metavar="JSONL", help="두 결과의 답이 같은지 (재현성)")
    args = ap.parse_args()

    if args.compare:
        return compare(*args.compare)
    if args.report:
        with open(args.report, encoding="utf-8") as f:
            return report([json.loads(x) for x in f], args.show_wrong)

    if args.model:
        judge.models().update(default=args.model, fallback=None)
    if args.version:
        judge.model_config()["model"] = args.version
    if args.no_cache:
        judge.USE_CACHE = False
    if args.ko_fields:
        describe = judge.describe
        def ko(kind, cid):
            text = describe(kind, cid)
            for en, k in KO_FIELDS.items():
                text = text.replace(f"{en}: ", f"{k}: ")
            return text
        judge.describe = ko
    if args.no_t1:
        judge.T1_SPLIT = False
    if args.no_context:
        judge.state_text = lambda ctx: ""       # 실험 전용: 질문(instructions)은 그대로, 행 문맥만 뺀다

    with open(args.gold, encoding="utf-8") as f:
        gold = {g["mention_id"]: g for g in map(json.loads, f) if g["mention_id"]}
    rows = load_rows(args.profiles, gold)
    picked = pick(rows, None if args.all else args.target, args.seed)

    os.makedirs(os.path.join(ROOT, "out", "judge"), exist_ok=True)
    out_path = os.path.join(ROOT, "out", "judge", f"{args.name or ('all' if args.all else args.seed)}.jsonl")
    lat, post = [], judge._post                 # 호출 시간: 캐시에 없어 실제로 보낸 요청만 (재시도·대기 포함)
    def timed(*a, **k):
        t = time.perf_counter()
        try:
            return post(*a, **k)
        finally:
            lat.append(time.perf_counter() - t)
    judge._post = timed
    t0 = time.perf_counter()
    records, usage = run(rows, picked, gold, out_path, args.workers, not args.no_neighbors, args.alias)
    wall = time.perf_counter() - t0
    report(records, args.show_wrong)

    cfg = judge.model_config()
    n_model = sum(r["by"] != "rule" for r in records)
    cost = (usage["input_tokens"] * cfg.get("price_per_m_input", 0)
            + usage["output_tokens"] * cfg.get("price_per_m_output", 0)) / 1e6   # ponytail: fallback 섞이면 default 단가로 근사
    q = statistics.quantiles(lat, n=20) if len(lat) > 1 else [0] * 19
    summary = {"model": args.model or "default", "version": cfg["model"], "cache": not args.no_cache, "workers": args.workers,
               "mentions": len(records), "model_mentions": n_model, "calls": len(lat),
               "failed": sum(r["by"] == "error" for r in records),
               "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"], "cost_usd": round(cost, 4),
               "wall_s": round(wall, 1), "call_p50_s": round(statistics.median(lat), 3) if lat else None,
               "call_p95_s": round(q[18], 3) if lat else None}
    print(f"\n토큰(캐시 제외 새 호출만): 입력 {usage['input_tokens']:,} / 출력 {usage['output_tokens']:,} → 약 ${cost:.4f}"
          f" (모델 판정 1건당 입력 {usage['input_tokens'] // max(1, n_model):,} 토큰)")
    print(f"시간: 전체 {wall:.0f}초 (동시 {args.workers}) · 새 호출 {len(lat):,}번 · 1번당 중앙값 {summary['call_p50_s']}초 · p95 {summary['call_p95_s']}초")
    with open(out_path.replace(".jsonl", ".summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    print(f"결과: {out_path}")


if __name__ == "__main__":
    main()
