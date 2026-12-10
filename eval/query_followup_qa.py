"""#182 실제 LLM 회귀 평가. 원문·바꿔 쓴 요청·반대 사례를 함께 확인한다.
기술 교체·비교 기준 교체(1번)를 본다.

python eval/query_followup_qa.py
CHATBOT_PARSE_MODEL=<모델> python eval/query_followup_qa.py   (2번: 질문 해석 모델을 바꿔 비교)
네트워크/LLM 호출이 있다. 개발용 평가이며 시험용 데이터는 읽지 않는다.
단위 테스트의 mock과 별도로, query.respond의 전체 질문 해석을 실행한다.
결과: out/eval/query_followup_qa.jsonl. 기대값은 모델 입력에 넣지 않는다.
BE 검색·배포 서버 동작을 검증하는 평가는 아니다.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src/chatbot'))
import query

BASE = {'type': 'query', 'intent': 'employee_search', 'filters': {'skillIds': ['S002'], 'minCareerYears': 5,
        'careerScope': 'total'}, 'target': {}, 'limit': 3}
GROWTH = {'type': 'query', 'intent': 'growth_check', 'filters': {'skillIds': ['S001']},
          'target': {'employeeName': '남연주'}, 'comparisonBasis': 'memberSkill'}
SKILLSET = {'type': 'query', 'intent': 'growth_check', 'filters': {'skillsetIds': ['SS10']},
            'target': {'employeeName': '유경은'}, 'comparisonBasis': 'skillset'}


def case(name, question, expected, previous=None, absent=()):
    return dict(name=name, question=question, expected=expected, previous=previous, absent=absent)


CASES = [
    case('month-availability', '5월에 투입 가능한 Java 개발자 한 명', {'type': 'query', 'filters.availability': {'from': '2027-05', 'to': '2027-05'}}, absent=('filters.period',)),
    case('month-experience', '5월에 금융 고객사의 대규모 결제 시스템 고도화를 진행한 Java 개발자', {'filters.period': {'from': '2026-05', 'to': '2026-05'}}, absent=('filters.availability',)),
    case('month-explicit-year', '2023년 5월에 진행한 프로젝트에서 Java 쓴 사람', {'type': 'query', 'filters.period': {'from': '2023-05', 'to': '2023-05'}}, absent=('filters.availability',)),
    case('replace-original', '기술만 Java로 바꿔서 같은 조건으로 찾아줘.', {'type': 'query', 'filters.skillIds': ['S001'], 'filters.minCareerYears': 5, 'limit': 3}, BASE),
    case('replace-paraphrase', '앞서 지정한 언어 요건은 폐기하고 Java 경험을 요구해 줘. 연수와 인원은 유지해.', {'type': 'query', 'filters.skillIds': ['S001'], 'filters.minCareerYears': 5, 'limit': 3}, BASE),
    case('replace-paraphrase2', '이전 언어 경험은 더 이상 요구하지 않을게. Java를 경험한 분들을 동일한 경력과 인원으로 알아봐줘.', {'type': 'query', 'filters.skillIds': ['S001'], 'limit': 3}, BASE),
    case('add-counterexample', '기존 조건은 바꾸지 말고 Java 경험까지 갖춘 사람으로 더 좁혀줘.', {'type': 'query', 'filters.skillIds': ['S001', 'S002'], 'limit': 3}, BASE),
    case('add-paraphrase', '지금 조건을 모두 충족하면서 Java도 다뤄 본 분들만 남겨줘.', {'type': 'query', 'filters.skillIds': ['S001', 'S002']}, BASE),
    case('growth-original', '이번에는 같은 사람의 Python 숙련도로 비교해줘.', {'type': 'query', 'intent': 'growth_check', 'filters.skillIds': ['S002'], 'target.employeeName': '남연주'}, GROWTH),
    case('growth-paraphrase', '대상은 그대로 두고 평가할 언어를 Python으로 삼아 다른 보유자들과 견줘 줘.', {'type': 'query', 'intent': 'growth_check', 'filters.skillIds': ['S002']}, GROWTH),
    case('generic-growth-original', '류유민 기술로 바꿔 줘.', {'type': 'query', 'comparisonBasis': 'memberSkill', 'target.employeeName': '류유민'}, SKILLSET, absent=('filters.skillsetIds',)),
    case('generic-growth-paraphrase', '스킬셋 평가는 그만하고 류유민이 가진 개별 보유기술의 숙련도를 알고 싶어. 비교할 기술은 아직 정하지 않았어.', {'type': 'query', 'comparisonBasis': 'memberSkill', 'target.employeeName': '류유민'}, SKILLSET, absent=('filters.skillsetIds',)),
]


def field(obj, key):
    for part in key.split('.'):
        if not isinstance(obj, dict) or part not in obj:
            return None
        obj = obj[part]
    return obj


def run(c):
    req = {'question': c['question'], 'askedAt': '2026-12-09', 'history': [
        {'role': 'assistant', 'text': '이전 요청의 결과입니다.', 'query': c['previous']}] if c['previous'] else []}
    try:
        out = query.respond(req)
        errors = []
        for key, expected in c['expected'].items():
            actual = field(out, key)
            if (sorted(actual) if isinstance(actual, list) else actual) != (sorted(expected) if isinstance(expected, list) else expected):
                errors.append(f'{key}: expected={expected!r}, actual={actual!r}')
        errors += [f'{key} should be absent' for key in c['absent'] if field(out, key)]
        return {**c, 'response': out, 'errors': errors, 'ok': not errors}
    except Exception as e:
        return {**c, 'errors': [f'{type(e).__name__}: {e}'], 'ok': False}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--workers', type=int, default=4)
    args = ap.parse_args()
    with ThreadPoolExecutor(args.workers) as ex:
        rows = list(ex.map(run, CASES))
    path = ROOT / 'out/eval/query_followup_qa.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows))
    print(f"실제 LLM({query.PARSE_MODEL}) {sum(r['ok'] for r in rows)}/{len(rows)} 통과")
    for r in rows:
        if not r['ok']:
            print(r['name'] + ': ' + '; '.join(r['errors']))
    print(path)
    return 0 if all(r['ok'] for r in rows) else 1


if __name__ == '__main__':
    raise SystemExit(main())
