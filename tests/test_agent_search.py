"""실제 네트워크·LLM 없이 준비된 사람별 상세로 검색 계약을 검증한다."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/chatbot'))
import agent
import search


def project(pid, skills, roles, **kw):
    return {'projectId': pid, 'skillIds': skills, 'roleIds': roles, 'clientIds': ['C1'],
            'domainIds': ['D1'], 'start': '2023-01', 'end': '2024-12', **kw}


def people():
    return [
        {'employeeId': 'V001', 'name': '김가', 'careerYears': 12, 'skills': [{'skillId': 'S1'}],
         'projects': [project('P1', ['S1'], ['AA']), project('P2', ['S2'], ['TA'])]},
        {'employeeId': 'V002', 'name': '이가', 'careerYears': 7, 'skills': [],
         'projects': [project('P3', ['S1', 'S2'], ['AA'])]},
        {'employeeId': 'V003', 'name': '박가', 'careerYears': None, 'skills': [], 'projects': []},
    ]


class SearchTest(unittest.TestCase):
    def find(self, filters=None, target=None, **kw):
        return search.search({'filters': filters or {}, 'target': target or {}}, people(), **kw)

    def test_detail_contract_and_no_mutation(self):
        args, data = {'filters': {'skillIds': ['S1']}, 'target': {}}, people()
        before = copy.deepcopy((args, data))
        result = search.search(args, data)
        self.assertEqual([p['employeeId'] for p in result['candidates']], ['V001', 'V002'])
        self.assertEqual(result['candidates'][0]['projects'], data[0]['projects'])
        self.assertEqual(result['applied'], args)
        self.assertIsNone(agent.check({'tool': 'search_people', 'args': args}, result))
        self.assertEqual((args, data), before)

    def test_all_skill_conditions_and_role_alternatives(self):
        self.assertEqual(len(self.find({'skillIds': ['S1', 'S2'], 'roleIds': ['AA', 'DA']})['candidates']), 2)
        self.assertEqual(self.find({'skillIds': ['S1', 'S9']})['candidates'], [])

    def test_same_project_preserves_relation(self):
        result = self.find({'skillIds': ['S1', 'S2'], 'sameProject': True})
        self.assertEqual([p['employeeId'] for p in result['candidates']], ['V002'])
        data = people()
        data[0]['skills'].append({'skillId': 'S9'})
        self.assertEqual(search.search({'filters': {'skillIds': ['S9'], 'sameProject': True}}, data)['candidates'], [])

    def test_or_groups(self):
        self.assertEqual(len(self.find({'personSkills': [['S1', 'S9'], ['S2']]})['candidates']), 2)

    def test_name_and_career(self):
        self.assertEqual(self.find(target={'employeeName': 'V002'})['candidates'][0]['name'], '이가')
        self.assertEqual(self.find({'minCareerYears': 10, 'maxCareerYears': 15})['candidates'][0]['employeeId'], 'V001')
        self.assertEqual(self.find(target={'employeeName': '없는사람'})['status'], 'ok')
        self.assertEqual(self.find(target={'employeeName': '없는사람'})['candidates'], [])

    def test_similar_project_and_unknown_reference(self):
        self.assertEqual(len(self.find(target={'similarToProjectId': 'P1'})['candidates']), 2)
        self.assertEqual(self.find(target={'similarToProjectId': 'unknown'})['status'], 'error')

    def test_team_empty_is_not_all_and_unknown_fails(self):
        args = {'scope': 'my_team', 'filters': {}}
        self.assertEqual(search.search(args, people())['status'], 'error')
        self.assertEqual(search.search(args, people(), team_employee_ids=[])['candidates'], [])
        self.assertEqual(search.search(args, people(), team_employee_ids=['V002'])['candidates'][0]['employeeId'], 'V002')

    def test_availability_unknown_and_overlap(self):
        span = {'from': '2024-12', 'to': '2025-01'}
        self.assertEqual(self.find({'availability': span})['candidates'], [])
        r = self.find({'availability': {'from': '2025-01', 'to': '2025-02'}})
        self.assertEqual(len(r['candidates']), 2)
        self.assertTrue(r['notes'])

    def test_period_and_status(self):
        self.assertEqual(len(self.find({'projectStatus': 'ended'}, asked_at='2025-01-01')['candidates']), 2)
        self.assertEqual(self.find({'projectStatus': 'ended'}, asked_at='2024-12-01')['candidates'], [])
        self.assertEqual(self.find({'period': {'from': '2022-01', 'to': '2022-12'}})['candidates'], [])

    def test_invalid_conditions_fail_instead_of_relaxing(self):
        for filters in ({'unknown': 1}, {'skillIds': 'S1'}, {'minCareerYears': True},
                        {'maxCareerYears': float('nan')}, {'personSkills': [[]]},
                        {'availability': {'from': '2025-13', 'to': '2026-01'}}, {'careerScope': 'job'}):
            with self.subTest(filters=filters):
                self.assertEqual(self.find(filters)['status'], 'error')

    def test_configured_run_and_no_default_dataset(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(search.run({}, {})['status'], 'error')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'people.json'
            path.write_text(json.dumps({'candidates': people()}))
            with patch.dict(os.environ, {'JEVRA_PEOPLE_PATH': str(path)}):
                self.assertEqual(len(search.run({'filters': {}}, {})['candidates']), 3)

    def test_agent_executes_registered_search_and_skips_after_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'people.json'
            path.write_text(json.dumps({'candidates': people()}))
            query = {'type': 'query', 'intent': 'employee_search', 'filters': {'skillIds': ['S404']}, 'target': {}}
            with patch.dict(os.environ, {'JEVRA_PEOPLE_PATH': str(path)}), \
                    patch.object(agent, 'respond', return_value=query):
                result = agent.run({'question': '없는 기술 경험자'})
            self.assertEqual(result['type'], 'answer')
            self.assertEqual(result['repairs'], 0)
            self.assertEqual(result['steps'][1]['status'], 'skipped')

    def test_malformed_or_duplicate_data_fails(self):
        for data in ([people()[0]] * 2, [{'employeeId': 'V1', 'projects': None}],
                     [{'employeeId': 'V1', 'projects': [project('P1', [], [], start='2025-01', end='2024-01')]}]):
            self.assertEqual(search.search({}, data)['status'], 'error')


if __name__ == '__main__':
    unittest.main()
