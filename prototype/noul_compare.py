"""Compare the original Noul plan (per-requirement fit probability) with project counts on the same people.

Real Jev calls: one per candidate with every requirement batched. Writes out/prototype/noul-compare.{json,md}.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
from pathlib import Path

from .data import Catalog
from .evaluation import evaluate_candidates, noul_questions, rank_and_visualize
from .runtime import JevModel, ROOT


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--question', required=True)
    parser.add_argument('--filters', required=True, help='search filters JSON, same as the agent used')
    parser.add_argument('--requirement', action='append', required=True, help='Noul item, e.g. "Java 기반 결제 시스템 설계 경험이 풍부하다"')
    parser.add_argument('--count', action='append', default=[], help='project-count match JSON per item, same order')
    args = parser.parse_args()
    catalog, jev = Catalog(), JevModel()
    ids = catalog.search(json.loads(args.filters))['candidateIds']
    questions = noul_questions(args.requirement)

    def one(eid):
        evidence = catalog.evidence(eid, focus=' '.join([args.question, *args.requirement]))
        state = json.dumps({"employeeId": eid, "evidence": (evidence.get("text") or "")[:16000],
                            "sourceRefs": evidence.get("refs", [])}, ensure_ascii=False)
        try:
            response = jev(state, questions)
        except Exception as error:
            return eid, None, {}, type(error).__name__
        answers = response.get('answers') or {}
        values = [(answers.get(f'noul_{i}') or {}).get('noul') for i in range(len(args.requirement))]
        return eid, values, response.get('usage') or {}, None

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        done = list(pool.map(one, ids))
    usage, rows, failed = {}, [], []
    for eid, values, part, error in done:
        for k, v in part.items():
            usage[k] = usage.get(k, 0) + v
        if error or values is None or any(not isinstance(v, (int, float)) for v in values):
            failed.append(eid)
            continue
        rows.append({"employeeId": eid, "evaluations": [
            {"criterionId": f"noul_{i}", "score": round(100 * v, 1), "status": "evaluated"} for i, v in enumerate(values)]})
    noul_criteria = [{"id": f"noul_{i}", "label": req} for i, req in enumerate(args.requirement)]
    noul_ranked = rank_and_visualize(rows, noul_criteria) if len(rows) > 1 else {"results": rows, "scatter": None}

    counted = {}
    if args.count:
        criteria = [{"id": f"count_{i}", "label": f"count_{i}", "requirement": req, "rubricId": "experience_richness",
                     "match": json.loads(m)} for i, (req, m) in enumerate(zip(args.requirement, args.count))]
        evaluated = evaluate_candidates(catalog, ids, criteria, args.question, None)
        count_ranked = rank_and_visualize(evaluated['candidates'], evaluated['criteria'])
        counted = {r['employeeId']: (r.get('rank'), [e.get('projectCount') for e in r['evaluations']]) for r in count_ranked['results']}

    head = ['Noul 순위', '직원'] + [f'Noul: {r}' for r in args.requirement]
    if counted:
        head += [f'프로젝트 수: {r}' for r in args.requirement] + ['프로젝트 수 순위']
    lines = ['| ' + ' | '.join(head) + ' |', '|' + '---|' * len(head)]
    for row in noul_ranked['results']:
        cells = [str(row.get('rank', '-')), row['employeeId']] + [f"{e['score']:.1f}%" for e in row['evaluations']]
        if counted:
            rank, counts = counted.get(row['employeeId'], ('-', []))
            cells += [f'{c}건' for c in counts] + [str(rank)]
        lines.append('| ' + ' | '.join(cells) + ' |')
    scatter = noul_ranked.get('scatter')
    summary = {"question": args.question, "filters": json.loads(args.filters), "candidates": len(ids),
               "evaluated": len(rows), "failed": failed, "jevCalls": len(ids), "usage": usage,
               "axes": scatter and [scatter['xCriterionId'], scatter['yCriterionId']],
               "noulStd": noul_ranked.get('axisStats')}
    out = ROOT / 'out/prototype'
    out.mkdir(parents=True, exist_ok=True)
    (out / 'noul-compare.json').write_text(json.dumps({**summary, "rows": noul_ranked['results']}, ensure_ascii=False, indent=1))
    (out / 'noul-compare.md').write_text('\n'.join(lines))
    print(json.dumps(summary, ensure_ascii=False))
    print('\n'.join(lines))


if __name__ == '__main__':
    main()
