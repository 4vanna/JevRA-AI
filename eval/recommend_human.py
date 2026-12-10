"""#188 범위 변경 전 사람 평가 초안의 보관용 생성기. 현재 검증은 recommend_rules.py를 사용한다.

개발용만 사용하며 LLM·Jev 호출이나 정답 순위 생성은 하지 않는다.

    python eval/recommend_human.py --out out/eval/recommend-human-draft

평가자에게 raters 아래 자료만 전달한다. coordinator.json에는 시스템 순위가 있어 전달하지 않는다.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import random
import shutil
import subprocess

from recommend import ASKED, DATA, QUESTIONS, ROOT, evaluate, people, query, search

SEED = 20261210
CASES = list(QUESTIONS.items()) + [
    ("Python 경험자", ([("Python", "skillIds", "S002")], {})),
    ("React 경험자", ([("React", "skillIds", "S033")], {})),
    ("제1금융 도메인 DA", ([("제1금융", "domainIds", "D07"), ("DA", "roleIds", "R08")], {})),
    ("SQL + TA", ([("SQL", "skillIds", "S025"), ("TA", "roleIds", "R07")], {})),
]
CASES[0] = ("Java 경험자", CASES[0][1])  # 직무 조건을 걸지 않으므로 별도 개발자 직무를 요구하지 않는다.


def select(rows: list[dict], limit: int, seed: int) -> list[dict]:
    """전체 검색 결과에서 매긴 순위를 고정하고 상·중·하위 3구간에서 균등 추출한다."""
    ranked = [r for r in rows if r.get("rank") is not None]
    if len(ranked) <= limit:
        chosen = list(ranked)
    else:
        rng = random.Random(seed)
        chosen = []
        for i in range(3):
            group = ranked[len(ranked) * i // 3:len(ranked) * (i + 1) // 3]
            count = limit // 3 + (i < limit % 3)
            chosen.extend(rng.sample(group, count))
    random.Random(seed + 1).shuffle(chosen)
    return chosen


def prepare(everyone: list[dict], cases=CASES, *, seed=SEED) -> list[dict]:
    out = []
    for number, (name, (conditions, extra)) in enumerate(cases, 1):
        qid = f"Q{number:02d}"
        q = query(conditions, extra)
        found = search.search({"filters": q["filters"], "askedAt": ASKED}, everyone)
        if found["status"] != "ok":
            raise ValueError(f"{qid}: 검색 실패 {found}")
        result = evaluate.run({"query": q, "askedAt": ASKED}, {"search_people": found})
        if result["status"] != "ok":
            raise ValueError(f"{qid}: 평가 실패")
        ranked = result["ranked"]
        chosen = select(ranked["rows"], 15, seed + number)
        if len(chosen) < 2:
            raise ValueError(f"{qid}: 순위를 매길 수 있는 후보가 2명 미만")
        out.append({"id": qid, "question": name, "query": q, "matchedCount": len(found["candidates"]),
                    "scorableCount": sum(r["rank"] is not None for r in ranked["rows"]),
                    "axes": ranked["axes"], "conditions": ranked["conditions"],
                    "candidates": [{"id": f"{qid}-C{i:02d}", "system": copy.deepcopy(row)}
                                   for i, row in enumerate(chosen, 1)]})
    return out


def fingerprint() -> dict:
    root = Path(ROOT).resolve()
    files = [*Path(DATA).glob("profiles/*.md"), Path(DATA) / "gold_normalize.jsonl",
             *root.glob("src/**/*.py"), *root.glob("config/*.yml"), root / "eval/recommend.py", Path(__file__)]
    hashes = {str(p.resolve().relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(files)}
    return {"commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
            "worktreeDirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=root, text=True).strip()),
            "files": hashes}


def write_pack(destination: Path, cases: list[dict], provenance: dict, *, seed=SEED) -> None:
    """기존 답변을 덮어쓰지 않고, 평가자 수가 정해지기 전 공통 양식을 만든다."""
    if destination.exists():
        raise ValueError("출력 폴더가 이미 있습니다. 답변 보존을 위해 새 --out을 지정하세요.")
    # 인원이 정해지면 template을 평가자별로 복사한다. 시스템 순위는 별도 파일에 둔다.
    docs = {}
    for case in cases:
        rows, dossiers = [], []
        candidates = list(case["candidates"])
        random.Random(seed + int(case["id"][1:]) + 100).shuffle(candidates)
        for candidate in candidates:
            cid, eid = candidate["id"], candidate["system"]["employeeId"]
            markdown = (Path(DATA) / "profiles" / f"{eid}.md").read_text(encoding="utf-8")
            rows.append(f"| [{cid}](#{cid.lower()}) |  |  |")
            dossiers.append(f"<a id=\"{cid.lower()}\"></a>\n\n## {cid}\n\n{markdown}")
        docs[case["id"] + ".md"] = (
            f"# {case['id']}: {case['question']}\n\n"
            f"기준일: {ASKED}. 후보 {len(candidates)}명. 같은 질문의 후보 전원을 비교해 주세요.\n\n"
            "| 후보 | 순위(입력) | 판단 이유·정보 부족(입력) |\n|---|---|---|\n" + "\n".join(rows) +
            "\n\n" + "\n\n".join(dossiers))
    destination.mkdir(parents=True)
    (destination / "coordinator.json").write_text(json.dumps(
        {"schemaVersion": 1, "stage": "draft-awaiting-human-ranks", "askedAt": ASKED, "seed": seed,
         "selection": "ranked candidates sampled equally from three rank bands; no reranking after sampling",
         "provenance": provenance, "cases": cases}, ensure_ascii=False, indent=2), encoding="utf-8")
    template = destination / "raters" / "template"
    template.mkdir(parents=True)
    for name, text in docs.items():
        (template / name).write_text(text, encoding="utf-8")
    (template / "README.md").write_text(
        "# 추천 순위 사람 평가 — 초안\n\n"
        "평가자: ______ / 평가일: ______\n\n"
        "질문에 더 추천할 후보부터 1위로 적어 주세요. 각 질문의 모든 후보를 평가하며 동점을 허용합니다. "
        "동점 다음 순위는 건너뜁니다(예: 1, 1, 3). 정보가 부족하면 이유를 적고 순위는 비워 두세요. "
        "모든 후보가 동점이어도 됩니다. 다른 평가자의 답을 보거나 상의하지 마세요.\n\n"
        "각 질문 파일의 첫 표에 순위와 이유를 입력합니다. 아래에는 후보의 원문 경력서가 있습니다. "
        "나이·성별 등 질문과 관계없는 개인 속성은 추천 기준에 넣지 않습니다. "
        "이 자료는 가상 개발용 프로필이며 질문 해석 정확도는 이번 평가 범위 밖입니다.\n\n" +
        "\n".join(f"- [{c['id']}: {c['question']}]({c['id']}.md)" for c in cases) + "\n", encoding="utf-8")
    shutil.make_archive(str(destination / "evaluation-template"), "zip", root_dir=template)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(ROOT) / "out/eval/recommend-human-draft")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("출력 폴더가 이미 있습니다. 기존 답변을 보존하도록 새 --out을 지정하세요.")
    cases = prepare(people())
    write_pack(args.out, cases, fingerprint())
    for case in cases:
        print(f"{case['id']} {case['question']}: 검색 {case['matchedCount']}명 → 평가 {len(case['candidates'])}명")
    print(f"초안: {args.out / 'raters/template/README.md'}")


if __name__ == "__main__":
    main()
