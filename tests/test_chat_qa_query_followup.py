"""JEV-262: 이어 묻기의 기술 교체와 성장 비교 기준 교체를 대화 흐름에서 검증한다. 외부 호출 없음."""
import copy
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src', 'chatbot'))
import agent
import backend
import compare
import query as Q
import search

ASKED = '2026-12-09'


def condition(text, field='skillIds', **extra):
    return {'text': text, 'field': field, **extra}


def history(q):
    return [{'role': 'assistant', 'text': '결과입니다.', 'query': q}]


class QueryFollowupQATest(unittest.TestCase):
    def respond(self, question, conditions=(), previous=None, **parsed):
        req = {'question': question, 'askedAt': ASKED, 'history': history(previous) if previous else []}
        answer = {'branch': 'QUERY', 'intent': 'employee_search', 'conditions': list(conditions), **parsed}
        with mock.patch.object(Q, 'llm_json', side_effect=[answer, {}]), \
                mock.patch.object(Q, 'jev_candidates', side_effect=AssertionError('No model calls')):
            return Q.respond(req)

    def test_skill_replacement_preserves_career_limit_and_client(self):
        old = {'type': 'query', 'intent': 'employee_search', 'filters': {
            'skillIds': ['S002'], 'memberSkillIds': ['MS200'], 'personSkills': [['S002', 'S003']],
            'anyOf': [{'skillIds': ['S004']}, {'clientIds': ['C02', 'C03']}],
            'clientIds': ['C02'], 'minCareerYears': 5, 'careerScope': 'total'}, 'target': {}, 'limit': 3,
            'resolved': [{'field': 'skillIds', 'text': 'Python', 'standardIds': ['S002'], 'status': 'linked'}]}
        before = copy.deepcopy(old)
        q = self.respond('기술만 Java로 바꿔서 같은 조건으로 찾아줘.', [condition('Java')], previous=old, replaceFields=['skillIds'])
        self.assertEqual(q['filters']['skillIds'], ['S001'])
        self.assertNotIn('personSkills', q['filters'])
        self.assertEqual(q['filters']['memberSkillIds'], ['MS132'])
        self.assertEqual(q['filters']['anyOf'], [{'clientIds': ['C02', 'C03']}])
        self.assertEqual((q['filters']['minCareerYears'], q['filters']['clientIds'], q['limit']), (5, ['C02'], 3))
        self.assertFalse(any(r['text'] == 'Python' for r in q['resolved']))
        self.assertEqual(old, before)

    def test_addition_keeps_previous_technology(self):
        old = {'intent': 'employee_search', 'filters': {'skillIds': ['S001']}, 'target': {}, 'limit': 3}
        q = self.respond('그중 Python도 쓰는 사람만', [condition('Python')], previous=old)
        self.assertEqual(q['filters']['skillIds'], ['S001', 'S002'])
        self.assertEqual(q['limit'], 3)

    def test_replacement_that_cannot_resolve_does_not_reuse_previous_technology(self):
        old = {'intent': 'employee_search', 'filters': {'skillIds': ['S001']}, 'target': {}, 'limit': 3}
        unknown = {'text': '없는기술', 'field': 'skillIds', 'standardIds': [], 'status': 'unresolved', 'suggestions': []}
        with mock.patch.object(Q, 'link_conditions', return_value=([unknown], None)):
            q = self.respond('기술을 없는기술로 바꿔줘', [condition('없는기술')], previous=old, replaceFields=['skillIds'])
        self.assertEqual(q, {'type': 'notice', 'reason': 'NOT_FOUND'})

    def test_growth_replaces_technology_and_removes_old_skillset(self):
        for filters in ({'skillIds': ['S001'], 'memberSkillIds': ['MS132']}, {'skillsetIds': ['SS10']}):
            with self.subTest(old=filters):
                old = {'intent': 'growth_check', 'filters': filters, 'target': {'employeeName': '남연주'}}
                q = self.respond('이번에는 같은 사람의 Python 숙련도로 비교해줘.', [condition('Python')], previous=old, intent='growth_check')
                focus = agent.route(q, '')['focus']
                self.assertEqual(focus['skillIds'], ['S002'])
                self.assertNotIn('MS132', focus['memberSkillIds'])
                self.assertEqual(focus['skillsetIds'], [])
                self.assertEqual(q['target']['employeeName'], '남연주')

    def test_selected_comparison_basis_replaces_previous_basis(self):
        old = {'intent': 'growth_check', 'filters': {'skillIds': ['S001'], 'memberSkillIds': ['MS132'], 'skillsetIds': ['SS10']},
               'target': {'employeeName': '남연주'}, 'resolved': [{'field': 'skillIds', 'text': 'Java'}]}
        out = agent.resume({'pending': {'clarify': 'basis', 'resume': {'query': old}},
                            'option': {'field': 'skillIds', 'standardId': 'S002', 'label': 'Python'}})['query']
        self.assertEqual(out['filters'], {'skillIds': ['S002']})
        self.assertEqual(out['target'], old['target'])
        self.assertEqual(old['filters']['skillIds'], ['S001'])

    def test_generic_technology_comparison_asks_instead_of_using_previous_skillset(self):
        old = {'intent': 'growth_check', 'filters': {'skillsetIds': ['SS10']}, 'target': {'employeeName': '유경은'}}
        q = self.respond('류유민 기술로 바꿔 줘.', [condition('류유민', 'employeeName')], previous=old,
                         intent='growth_check', comparisonBasis='memberSkill', replaceFields=['employeeName', 'skillIds'])
        self.assertNotIn('skillsetIds', q['filters'])
        self.assertEqual(q['target']['employeeName'], '류유민')
        focus = agent.route(q, '')['focus']
        me = {'employeeId': 'A', 'memberSkills': {'MS132': 3}, 'skillsets': {'SS10': {'level': 4, 'years': 10}}}
        with mock.patch.object(backend, 'capabilities', return_value=me):
            out = compare.run({'focus': focus}, {'search_people': {'candidates': [{'employeeId': 'A'}]}})
        self.assertEqual((out['status'], out['ask']['about']), ('ask', 'basis'))

    def test_generic_comparison_basis_survives_missing_person_clarification(self):
        q = self.respond('어떤 기술을 잘하는지 비교해줘', intent='growth_check', comparisonBasis='memberSkill')
        self.assertEqual((q['type'], q['about']), ('clarify', 'target'))
        chosen = Q.choose({'pending': q['pending'], 'option': {'employeeName': '류유민'}})
        self.assertEqual(chosen['comparisonBasis'], 'memberSkill')

    def test_growth_can_change_from_technology_to_skillset(self):
        old = {'intent': 'growth_check', 'comparisonBasis': 'memberSkill', 'filters': {'skillIds': ['S001']},
               'target': {'employeeName': '남연주'}}
        q = self.respond('이번에는 Software Architect 스킬셋으로 비교해줘', [condition('Software Architect', 'skillsetIds')],
                         previous=old, intent='growth_check')
        self.assertEqual(q['comparisonBasis'], 'skillset')
        self.assertEqual(q['filters']['skillsetIds'], ['SS10'])
        self.assertNotIn('skillIds', q['filters'])

    def test_same_target_keeps_previous_person(self):
        old = {'intent': 'growth_check', 'filters': {'skillIds': ['S001']}, 'target': {'employeeName': '남연주'}}
        for span in ('같은 사람', '그분', '이 사람', '대상 그대로', '류유민'):
            for source in ('history', 'pending'):
                with self.subTest(span=span, source=source):
                    req = {'question': f'{span} Python 숙련도로 비교해줘', 'askedAt': ASKED}
                    req.update({'pending': old} if source == 'pending' else {'history': history(old)})
                    answer = {'branch': 'QUERY', 'intent': 'growth_check', 'sameTarget': True,
                              'replaceFields': ['employeeName'],
                              'conditions': [condition(span, 'employeeName'), condition('Python')]}
                    with mock.patch.object(Q, 'llm_json', return_value=answer):
                        q = Q.respond(req)
                    self.assertEqual(q['target'], old['target'])
                    self.assertFalse(any(r['field'] == 'employeeName' for r in q['resolved']))

    def test_unlinked_followup_is_not_found_even_with_previous_resolved(self):
        """이전 턴 연결 조건(carried)으로 NOT_FOUND가 꺼지지 않는다 (#198). 실제 BE history query에는 resolved가 있다"""
        old = {'intent': 'employee_search', 'filters': {'clientIds': ['C02'], 'skillIds': ['S001']}, 'target': {}, 'limit': 3,
               'resolved': [{'field': 'clientIds', 'text': 'SK텔레콤', 'standardIds': ['C02'], 'status': 'linked'},
                            {'field': 'skillIds', 'text': 'Java', 'standardIds': ['S001'], 'status': 'linked'}]}
        unknown = {'text': '없는기술', 'field': 'skillIds', 'standardIds': [], 'status': 'unresolved', 'suggestions': []}
        for question, replace in (('기술을 없는기술로 바꿔줘', ['skillIds']), ('그중 없는기술 하는 사람', [])):
            with self.subTest(question=question), mock.patch.object(Q, 'link_conditions', return_value=([dict(unknown)], None)):
                q = self.respond(question, [condition('없는기술')], previous=old, replaceFields=replace)
                self.assertEqual(q, {'type': 'notice', 'reason': 'NOT_FOUND'})

    def test_skip_option_with_only_carried_conditions_is_not_found(self):
        pending = {'intent': 'employee_search', 'filters': {'clientIds': ['C02']}, 'target': {}, 'clarify': 'candidate',
                   'resolved': [{'field': 'clientIds', 'text': 'SK텔레콤', 'standardIds': ['C02'], 'status': 'linked', 'carried': True}]}
        out = Q.choose({'pending': pending, 'option': {'label': '「스프링」 빼고 찾기'}})
        self.assertEqual(out, {'type': 'notice', 'reason': 'NOT_FOUND'})

    def test_carried_conditions_are_marked(self):
        old = {'intent': 'employee_search', 'filters': {'clientIds': ['C02']}, 'target': {},
               'resolved': [{'field': 'clientIds', 'text': 'SK텔레콤', 'standardIds': ['C02'], 'status': 'linked'}]}
        q = self.respond('그중 Java 쓰는 사람', [condition('Java')], previous=old)
        self.assertEqual([(r['text'], r.get('carried', False)) for r in q['resolved']], [('SK텔레콤', True), ('Java', False)])
