"""경력 근거·관계 펼치기 (#121). MD는 원문 데이터로만 읽으며 모델을 호출하지 않는다.

run(args, prev) -> {status, evidence: [{employeeId, markdown, nodes, ...}]}.
추천 rows만 처리하고 검색 상세의 실제 관계와 MD 표의 항목을 별도 출처로 반환한다.
MD 항목의 표준 연결은 정확한 이름/ID 일치만 사용한다. 의미 추정·재정규화는 하지 않는다.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re

import yaml

from src.preprocess.parser import parse_profile

ROOT = Path(__file__).resolve().parents[2]
KINDS = {'skill', 'role', 'domain', 'client', 'project'}
PROJECT_FIELDS = {'skill': 'skillIds', 'role': 'roleIds', 'domain': 'domainIds', 'client': 'clientIds'}
MD_FIELDS = {'skill': '보유기술', 'role': '수행역할', 'domain': '도메인', 'client': '고객사', 'project': '프로젝트'}


def _catalog(standard):
    names, lookup = {}, {}
    for kind in KINDS:
        for row in standard.get(kind, []):
            sid = row.get('id')
            label = row.get('name') or row.get(kind) or sid
            if not isinstance(sid, str) or not isinstance(label, str):
                continue
            names[kind, sid] = label
            for text in (sid, label):
                lookup.setdefault((kind, text.casefold().strip()), set()).add(sid)
    # 보유기술(MS)과 프로젝트 사용 기술(S)은 서로 다른 표준 ID로 보존한다.
    for row in standard.get('member_skill', []):
        sid, label = row.get('id'), row.get('skill')
        if isinstance(sid, str) and isinstance(label, str):
            names['skill', sid] = label
            lookup.setdefault(('skill', label.casefold().strip()), set()).add(sid)
    return names, lookup


def _cells(text):
    for value in re.split(r'<br\s*/?>|[,;\n]', text, flags=re.I):
        value = value.strip().removeprefix('- ').strip()
        if value and value not in ('-', '없음'):
            yield value


def collect(args, prev, *, profiles_dir, standard):
    """부작용 없이 추천 인원의 전체 MD 및 펼칠 관계를 구성한다."""
    try:
        if not isinstance(args, dict) or set(args) - {'expand'}:
            raise ValueError('지원하지 않는 근거 인자입니다.')
        expand = args.get('expand', [])
        if not isinstance(expand, list) or any(not isinstance(k, str) or k not in KINDS for k in expand):
            raise ValueError('expand는 skill, role, domain, client, project의 목록이어야 합니다.')
        search = prev.get('search_people', {})
        evaluation = prev.get('evaluate_candidates', {})
        if search.get('status') != 'ok' or evaluation.get('status') != 'ok':
            raise ValueError('정상 검색·평가 결과가 필요합니다.')
        candidates = search['candidates']
        people = {p['employeeId']: p for p in candidates}
        if len(people) != len(candidates):
            raise ValueError('검색 후보 ID가 중복되었습니다.')
        rows = evaluation['ranked']['rows']
        if not isinstance(rows, list) or any(not isinstance(r.get('recommended'), bool) for r in rows):
            raise ValueError('평가 rows와 boolean recommended가 필요합니다.')
        ids = [r['employeeId'] for r in rows if r['recommended']]
        if len(ids) > 10 or len(ids) != len(set(ids)) or any(eid not in people for eid in ids):
            raise ValueError('추천 인원은 검색 후보 중 중복 없는 최대 10명이어야 합니다.')
        names, lookup = _catalog(standard)
        directory = Path(profiles_dir).resolve()
        output = []
        for eid in ids:
            if not isinstance(eid, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', eid):
                raise ValueError('직원 ID 형식이 잘못되었습니다.')
            path = (directory / f'{eid}.md').resolve()
            if path.parent != directory:
                raise ValueError('경력 MD 경로가 데이터 디렉터리를 벗어납니다.')
            markdown = path.read_text(encoding='utf-8') if path.is_file() else ''
            if markdown:
                header = re.search(r'^#\s+구성원\s+(\S+)', markdown, re.M)
                if not header or header[1] != eid:
                    raise ValueError(f'경력 MD의 직원 ID가 {eid}와 일치하지 않습니다.')
            nodes, graph_names = {}, set()

            def graph_node(kind, sid, label=None):
                if kind not in expand:
                    return
                if not isinstance(sid, str) or not sid:
                    raise ValueError('관계 항목 ID는 문자열이어야 합니다.')
                name = label or names.get((kind, sid), sid)
                nodes[kind, sid, 'graph'] = {'type': kind, 'id': sid, 'name': name, 'source': 'graph'}
                graph_names.add((kind, name.casefold().strip()))

            person = people[eid]
            for skill in person.get('skills', []):
                graph_node('skill', skill['skillId'])
            for project in person.get('projects', []):
                graph_node('project', project['projectId'], project.get('name'))
                for kind, field in PROJECT_FIELDS.items():
                    for sid in project.get(field, []):
                        graph_node(kind, sid)

            def md_node(kind, value, line):
                if kind not in expand or (kind, value.casefold().strip()) in graph_names:
                    return
                matched = lookup.get((kind, value.casefold().strip()), set())
                # 같은 이름의 표준이 여럿이면 임의로 첫 ID를 고르지 않는다.
                sid = next(iter(matched)) if len(matched) == 1 else 'md:' + hashlib.sha256(
                    f'{eid}:{kind}:{value}'.encode()).hexdigest()[:20]
                if (kind, sid, 'graph') in nodes:
                    return
                key = kind, sid, 'md'
                node = nodes.setdefault(key, {'type': kind, 'id': sid, 'name': value, 'source': 'md',
                                               'refs': [], 'standardId': sid if len(matched) == 1 else None})
                ref = f'profile:{eid}:L{line}'
                if ref not in node['refs']:
                    node['refs'].append(ref)

            if markdown:
                parsed = parse_profile(str(path), file_id=eid)
                for row in parsed.projects:
                    for kind, column in MD_FIELDS.items():
                        for value in _cells(row.cells.get(column, '')):
                            md_node(kind, value, row.line)
                for row in parsed.formal_skills:
                    for value in _cells(row.cells.get('기술', '')):
                        md_node('skill', value, row.line)
            notes = []
            if not markdown:
                notes.append('원문 경력 MD가 없거나 비어 있습니다.')
            if any(n['source'] == 'md' for n in nodes.values()):
                notes.append('MD 전용 항목은 원문 표에서 확인한 값이며 그래프 관계로 간주하지 않습니다.')
            output.append({'employeeId': eid, 'markdown': markdown,
                           'profileStatus': 'available' if markdown else 'missing',
                           'nodes': list(nodes.values()), 'notes': notes})
        return {'status': 'ok', 'evidence': output}
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return {'status': 'error', 'error': str(exc)}


def run(args, prev):
    """모든 경로는 저장소 기준 기본값 또는 환경 변수로 받는다."""
    try:
        standard_path = Path(os.environ.get('JEVRA_STANDARD_PATH', ROOT / 'config/standard.yml'))
        with standard_path.open(encoding='utf-8') as stream:
            standard = yaml.safe_load(stream) or {}
        return collect(args, prev, profiles_dir=os.environ.get('JEVRA_PROFILES_PATH', ROOT / 'data/generated'),
                       standard=standard)
    except (OSError, ValueError, TypeError) as exc:
        return {'status': 'error', 'error': str(exc)}
