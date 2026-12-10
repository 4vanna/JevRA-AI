"""LLM 전면 사용 기준선: 규칙·별칭·후보 없이 원문 표기 + 그 유형의 표준 목록 전체를 LLM에 주고 바로 고르게 한다

지금 구조(규칙 → 후보 → Jev)와 같은 표본에서 정확도·비용·시간을 비교하려는 기준선이다.
    표본: eval/judge.py와 같은 행 뽑기 (--target 2000 --seed 7 이면 정규화 실험 A의 모델 비교 표본)
          그 행의 모든 표기를 LLM이 판정한다 (지금 구조에서 규칙이 끝내는 표기도)
    질문: 유형별 표준 목록 전체(보기 설명은 Jev와 같은 describe) + 같은 기준 문구(entity_types.yml) + 표기 N개와 행 문맥
          표준 목록을 요청 앞에 두어 같은 유형 요청끼리 OpenAI 프롬프트 캐시를 받는다
    답  : 표기마다 표준 ID 또는 라벨(EXCLUDED·HR_REVIEW:NEW·HR_REVIEW:UNDECIDABLE) + 확신도(모델이 스스로 적은 값)
    기준값: 비교를 위해 Jev 기준값(유형별)을 똑같이 적용

사용법 (저장소 루트에서):
    python eval/llm_baseline.py --target 2000 --seed 7 --profiles 'data/template/profiles/*.md' --gold data/template/gold_normalize.jsonl
    (모델 설정은 config/models.yml의 gpt. 셸에 다른 OPENAI_API_KEY가 있으면 env -u OPENAI_API_KEY 를 앞에 붙인다)

출력: 정확도(전체·유형별)·자동화율·위험 오류·비용·시간, out/eval/llm_baseline.jsonl (+ .summary.json)
"""
import argparse
import collections
import concurrent.futures
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("eval_judge", os.path.join(ROOT, "eval", "judge.py"))   # 표본 뽑기를 같게
ej = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ej)
judge = ej.judge

LABELS = ("EXCLUDED", "HR_REVIEW:NEW", "HR_REVIEW:UNDECIDABLE")
CACHED_PRICE = 0.25        # 캐시된 입력 토큰 단가 비율 (OpenAI gpt-4.1 계열: 입력의 1/4, 2026-12 기준)


def system_prompt(kind: str) -> str:
    d = judge.decisions()
    spec = judge.entity_types()[kind]
    lines = [f"너는 인사 데이터 정규화 판정기다. 원문 {judge.TYPE_NAMES[kind]} 표기마다 아래 표준 목록에서 같은 항목의 ID를 고른다.",
             "같은 항목이 없으면 라벨을 고른다: " + "; ".join(f"{k} = {d['decisions'][k]}" for k in LABELS),
             "기준:"] + [f"- {c}" for c in d["common_criteria"] + spec["criteria"]]
    lines.append("confidence는 그 답이 맞을 확률(0~1)이다. 답은 JSON 객체 하나.")
    ids = [x["id"] for x in judge._standard()[spec["candidates"]]]
    lines.append(f"\n표준 목록 ({len(ids)}개, ID: 설명):")
    lines += [f"{i}: {judge.describe(kind, i)}" for i in ids]
    return "\n".join(lines)


def ask(cfg: dict, key: str, kind: str, batch: list[dict]) -> tuple[dict, dict, float]:
    """표기 묶음 하나 → ({mention_id: (choice, confidence)}, usage, 걸린 초)"""
    user = json.dumps([{"id": m["mention_id"], "raw": m["raw"], "context": judge.state_text(m["context"])} for m in batch],
                      ensure_ascii=False)
    item = {"type": "object", "additionalProperties": False, "required": ["id", "choice", "confidence"],
            "properties": {"id": {"type": "string"}, "choice": {"type": "string"}, "confidence": {"type": "number"}}}
    schema = {"type": "object", "additionalProperties": False, "required": ["answers"],
              "properties": {"answers": {"type": "array", "items": item}}}
    body = {"model": cfg["model"], "temperature": 0,
            "response_format": {"type": "json_schema", "json_schema": {"name": "answers", "strict": True, "schema": schema}},
            "messages": [{"role": "system", "content": system_prompt(kind)},
                         {"role": "user", "content": "판정할 표기 (id마다 하나씩 답):\n" + user}]}
    req = urllib.request.Request(cfg["endpoint"], data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    t = time.perf_counter()
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                resp = json.loads(r.read())
            break
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == 3:
                raise
            time.sleep(2 ** attempt * 3)
    got = {a["id"]: (a["choice"], a["confidence"]) for a in json.loads(resp["choices"][0]["message"]["content"])["answers"]}
    return got, resp.get("usage") or {}, time.perf_counter() - t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profiles", default=os.path.join(ROOT, "data", "template", "profiles", "*.md"))
    ap.add_argument("--gold", default=os.path.join(ROOT, "data", "template", "gold_normalize.jsonl"))
    ap.add_argument("--target", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--model", default="gpt", help="config/models.yml의 chat 모델 키")
    ap.add_argument("--batch", type=int, default=20, help="요청 하나에 넣을 표기 수 (같은 유형끼리)")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--name", default="llm_baseline")
    args = ap.parse_args()

    with open(args.gold, encoding="utf-8") as f:
        gold = {g["mention_id"]: g for g in map(json.loads, f) if g["mention_id"]}
    rows = ej.load_rows(args.profiles, gold)
    picked = ej.pick(rows, args.target, args.seed)
    mentions = [m for r in picked for m in rows[r]]
    by_type = collections.defaultdict(list)
    for m in mentions:
        by_type[m["type"]].append(m)
    jobs = [(t, ms[i:i + args.batch]) for t, ms in by_type.items() for i in range(0, len(ms), args.batch)]
    cfg, key = judge.model_config(args.model), judge.api_key(args.model)
    print(f"표본 {len(picked)}행 · 표기 {len(mentions)}건 · 요청 {len(jobs)}번 ({args.model}: {cfg['model']})")

    answers, usage, lat = {}, collections.Counter(), []
    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        for got, u, sec in pool.map(lambda j: ask(cfg, key, *j), jobs):
            answers.update(got)
            usage["input"] += u.get("prompt_tokens", 0)
            usage["cached"] += (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
            usage["output"] += u.get("completion_tokens", 0)
            lat.append(sec)
    wall = time.perf_counter() - t0

    records = []
    for m in mentions:
        choice, conf = answers.get(m["mention_id"], ("HR_REVIEW:UNDECIDABLE", 0.0))   # 답이 빠지면 판단 불가 (사람이 봄)
        valid = choice in LABELS or choice in judge._by_id()
        records.append({"mention_id": m["mention_id"], "type": m["type"], "raw": m["raw"], "gold": gold[m["mention_id"]]["gold"],
                        "decision": choice if valid else "HR_REVIEW:UNDECIDABLE", "confidence": float(conf) if valid else 0.0,
                        "by": args.model, "invalid": not valid, "missing": m["mention_id"] not in answers})
    out_path = os.path.join(ROOT, "out", "eval", f"{args.name}.jsonl")
    with open(out_path, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in records)

    t = lambda r: judge.auto_threshold(None, r["type"])          # Jev 기준값을 똑같이
    auto = [r for r in records if ej.route(r, t(r)) == "auto"]
    bad = sum(r["decision"] != r["gold"] for r in auto)
    acc = lambda rs: sum(r["decision"] == r["gold"] for r in rs) / max(1, len(rs))
    cost = ((usage["input"] - usage["cached"] + usage["cached"] * CACHED_PRICE) * cfg["price_per_m_input"]
            + usage["output"] * cfg.get("price_per_m_output", 0)) / 1e6
    summary = {"model": args.model, "version": cfg["model"], "rows": len(picked), "mentions": len(records), "requests": len(jobs),
               "accuracy": acc(records), "auto_rate": len(auto) / len(records), "precision": (len(auto) - bad) / max(1, len(auto)),
               "bad": bad, "hr": len(records) - len(auto), "invalid": sum(r["invalid"] for r in records),
               "missing": sum(r["missing"] for r in records), "input_tokens": usage["input"], "cached_tokens": usage["cached"],
               "output_tokens": usage["output"], "cost_usd": round(cost, 4), "wall_s": round(wall, 1),
               "call_p50_s": round(statistics.median(lat), 2), "call_p95_s": round(statistics.quantiles(lat, n=20)[18], 2),
               "by_type": {k: {"n": len(v), "accuracy": acc([r for r in records if r["type"] == k])} for k, v in by_type.items()}}
    with open(out_path.replace(".jsonl", ".summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)

    print(f"정확도 {summary['accuracy']:.1%} · 자동화율 {summary['auto_rate']:.1%} · 자동 정밀도 {summary['precision']:.2%} · "
          f"위험 오류 {bad}건 · HR {summary['hr']}건 · 목록 밖 답 {summary['invalid']}건 · 답 빠짐 {summary['missing']}건")
    print("유형별 정확도:", ", ".join(f"{k} {v['accuracy']:.1%} ({v['n']})" for k, v in
                               sorted(summary["by_type"].items(), key=lambda x: -x[1]["n"])))
    print(f"토큰: 입력 {usage['input']:,} (캐시 {usage['cached']:,}) / 출력 {usage['output']:,} → ${cost:.4f}")
    print(f"시간: 전체 {wall:.0f}초 (동시 {args.workers}) · 요청 1번 중앙값 {summary['call_p50_s']}초 · p95 {summary['call_p95_s']}초")
    print("결과:", out_path)


if __name__ == "__main__":
    main()
