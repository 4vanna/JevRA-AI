"""사람 찾기 도구 (#119). 준비된 사람별 상세를 검색하며 네트워크를 호출하지 않는다.

run(args, prev): JEVRA_PEOPLE_PATH의 JSON {candidates, projects?, teamEmployeeIds?, askedAt?} 사용.
search(args, candidates, ...): 같은 로직에 메모리 데이터를 직접 주입하는 진입점.
필드 간 AND, skillIds는 전부, roleIds는 대안 OR, personSkills는 그룹 간 AND/그룹 안 OR.
sameProject=True일 때 프로젝트 조건은 같은 참여 기록에서 충족해야 한다.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import math
import os
import re

ID_FIELDS = {'skillIds', 'memberSkillIds', 'roleIds', 'domainIds', 'clientIds', 'projectIds', 'jobIds', 'skillsetIds'}
FILTERS = ID_FIELDS | {'personSkills', 'minCareerYears', 'maxCareerYears', 'careerScope',
                       'availability', 'period', 'projectStatus', 'sameProject'}


def _month(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])(?:-\d{2})?', value):
        raise ValueError('기간은 YYYY-MM 또는 YYYY-MM-DD여야 합니다.')
    if len(value) == 10:
        dt.date.fromisoformat(value)
    if value.startswith('0000'):
        raise ValueError('연도가 잘못되었습니다.')
    return value[:7]


def _span(value):
    if not isinstance(value, dict) or set(value) != {'from', 'to'}:
        raise ValueError('기간에는 from, to가 필요합니다.')
    start, end = _month(value['from']), _month(value['to'])
    if start > end:
        raise ValueError('기간의 시작이 종료보다 늦습니다.')
    return start, end


def _ids(value):
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise ValueError('ID 조건은 비어 있지 않은 문자열의 목록이어야 합니다.')
    return set(value)


def _validate(args):
    if not isinstance(args, dict) or set(args) - {'filters', 'target', 'scope'}:
        raise ValueError('지원하지 않는 검색 인자입니다.')
    f, t = args.get('filters', {}), args.get('target', {})
    if not isinstance(f, dict) or set(f) - FILTERS:
        raise ValueError('지원하지 않는 검색 조건입니다.')
    if not isinstance(t, dict) or set(t) - {'employeeName', 'similarToProjectId'}:
        raise ValueError('지원하지 않는 검색 대상입니다.')
    for key in ID_FIELDS & f.keys():
        _ids(f[key])
    if 'personSkills' in f:
        if not isinstance(f['personSkills'], list):
            raise ValueError('personSkills는 OR 조건 그룹의 목록입니다.')
        for group in f['personSkills']:
            if not _ids(group):
                raise ValueError('빈 OR 조건은 사용할 수 없습니다.')
    for key in ('minCareerYears', 'maxCareerYears'):
        if key in f and (isinstance(f[key], bool) or not isinstance(f[key], (int, float))
                         or not math.isfinite(f[key]) or f[key] < 0):
            raise ValueError('경력은 0 이상의 유한한 숫자여야 합니다.')
    if f.get('minCareerYears', 0) > f.get('maxCareerYears', float('inf')):
        raise ValueError('경력 범위가 잘못되었습니다.')
    if f.get('careerScope', 'total') != 'total':
        raise ValueError('현재는 전체 경력(total)만 지원합니다.')
    if 'sameProject' in f and not isinstance(f['sameProject'], bool):
        raise ValueError('sameProject는 boolean이어야 합니다.')
    if 'projectStatus' in f and f['projectStatus'] not in ('ended', 'ongoing'):
        raise ValueError('projectStatus는 ended 또는 ongoing입니다.')
    for key in ('availability', 'period'):
        if key in f:
            _span(f[key])
    for value in t.values():
        if not isinstance(value, str) or not value.strip():
            raise ValueError('검색 대상은 비어 있지 않은 문자열이어야 합니다.')
    if args.get('scope', 'all') not in ('all', 'my_team'):
        raise ValueError('scope는 all 또는 my_team입니다.')
    return f, t


def _values(person, records):
    out = {key: set() for key in ID_FIELDS}
    out['skillIds'] = {s['skillId'] for s in person.get('skills', []) if s.get('skillId')}
    out['memberSkillIds'] = set(person.get('memberSkills', {}))
    out['skillsetIds'] = set(person.get('skillsets', {}))
    out['jobIds'] = set(person.get('jobIds', []))
    for p in records:
        out['projectIds'].add(p['projectId'])
        for key in ('skillIds', 'roleIds', 'domainIds', 'clientIds'):
            out[key].update(p.get(key, []))
    return out


def _matches(values, f):
    for key in ID_FIELDS:
        wanted = set(f.get(key, []))
        if key == 'roleIds':
            if wanted and not wanted & values[key]:
                return False
        elif not wanted <= values[key]:
            return False
    return all(set(group) & values['skillIds'] for group in f.get('personSkills', []))


def search(args, candidates, *, projects=(), team_employee_ids=None, asked_at=None):
    """상세를 보존해 전원을 반환한다. 정상 0명과 실행 실패를 구분한다."""
    try:
        f, target = _validate(args)
        if not isinstance(candidates, list):
            raise ValueError('candidates는 목록이어야 합니다.')
        people = copy.deepcopy(candidates)
        seen = set()
        for p in people:
            if not isinstance(p, dict) or not isinstance(p.get('employeeId'), str) or not p['employeeId'] or p['employeeId'] in seen:
                raise ValueError('후보 ID가 없거나 중복되었습니다.')
            seen.add(p['employeeId'])
            if not isinstance(p.get('projects'), list) or any(not isinstance(r, dict) or not r.get('projectId') for r in p['projects']):
                raise ValueError('후보마다 projects와 projectId가 필요합니다.')
            for r in p['projects']:
                for key in ('skillIds', 'roleIds', 'domainIds', 'clientIds'):
                    _ids(r.get(key, []))
                start, end = r.get('start'), r.get('end')
                if start:
                    _month(start)
                if end:
                    _month(end)
                if start and end and _month(start) > _month(end):
                    raise ValueError('프로젝트 시작이 종료보다 늦습니다.')
        if args.get('scope') == 'my_team':
            if team_employee_ids is None:
                raise ValueError('내 팀 범위를 확인할 수 없습니다. 전사로 확대하지 않습니다.')
            allowed = _ids(team_employee_ids)
            people = [p for p in people if p['employeeId'] in allowed]
        reference = None
        if pid := target.get('similarToProjectId'):
            reference = next((p for p in [*projects, *(r for c in candidates for r in c['projects'])]
                              if p.get('projectId') == pid), None)
            if reference is None or not (reference.get('clientIds') or reference.get('domainIds')):
                raise ValueError('기준 프로젝트의 고객사·도메인을 확인할 수 없습니다.')
        now = _month(asked_at or dt.date.today().isoformat())
        found, unknown = [], 0
        for person in people:
            if target.get('employeeName') and target['employeeName'].strip().casefold() not in (
                    person['employeeId'].casefold(), str(person.get('name', '')).strip().casefold()):
                continue
            years = person.get('careerYears')
            if 'minCareerYears' in f or 'maxCareerYears' in f:
                if isinstance(years, bool) or not isinstance(years, (int, float)) or not math.isfinite(years):
                    continue
                if not f.get('minCareerYears', 0) <= years <= f.get('maxCareerYears', float('inf')):
                    continue
            records = person['projects']
            if 'availability' in f:
                a, b = _span(f['availability'])
                periods = [(r.get('start'), r.get('end')) for r in records]
                if not periods or any(not start or not end for start, end in periods):
                    unknown += 1
                    continue
                if any(_month(start) <= b and _month(end) >= a for start, end in periods):
                    continue
            if reference:
                records = [r for r in records if any(set(r.get(k, [])) & set(reference.get(k, []))
                                                    for k in ('clientIds', 'domainIds'))]
            if f.get('projectStatus'):
                records = [r for r in records if r.get('start') and r.get('end')
                           and _month(r['start']) <= now and
                           ((_month(r['end']) < now) if f['projectStatus'] == 'ended' else (_month(r['end']) >= now))]
            if 'period' in f:
                a, b = _span(f['period'])
                records = [r for r in records if r.get('start') and r.get('end')
                           and _month(r['start']) <= b and _month(r['end']) >= a]
            if (reference or 'period' in f or f.get('projectStatus')) and not records:
                continue
            if f.get('sameProject'):
                # 보유 기술만으로 동일 프로젝트 사용 경험을 충족시키지 않는다.
                matched = any(_matches(_values({**person, 'skills': []}, [r]), f) for r in records)
            else:
                matched = _matches(_values(person, records), f)
            if matched:
                found.append(person)
        return {'status': 'ok', 'candidates': sorted(found, key=lambda p: p['employeeId']),
                'applied': copy.deepcopy(args), 'notes': ([f'가용성 근거가 부족한 {unknown}명을 제외했습니다.'] if unknown else [])}
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return {'status': 'error', 'error': str(exc)}


def run(args, prev):
    """도구 계약 진입점. 로컬 데이터 위치가 없으면 명시적으로 실패한다."""
    path = os.environ.get('JEVRA_PEOPLE_PATH')
    if not path:
        return {'status': 'error', 'error': 'JEVRA_PEOPLE_PATH에 준비된 사람별 상세 JSON을 지정하세요.'}
    try:
        with open(path, encoding='utf-8') as stream:
            data = json.load(stream)
        return search(args, data['candidates'], projects=data.get('projects', []),
                      team_employee_ids=data.get('teamEmployeeIds'), asked_at=data.get('askedAt'))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return {'status': 'error', 'error': str(exc)}
