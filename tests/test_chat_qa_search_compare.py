"""JEV-261: 실제 QA에서 발견한 검색 조건·비교 기준의 회귀 테스트. 네트워크 호출 없음."""
import os
import unittest
from unittest import mock

from src.chatbot import agent
from src.chatbot import backend
from src.chatbot import compare
from src.chatbot import evaluate
from src.chatbot import query as Q
from src.chatbot import search


class SearchCompareQATest(unittest.TestCase):
    def interpret(self, question, conditions, **extra):
        answer = {'branch': 'QUERY', 'intent': 'employee_search', 'conditions': conditions, **extra}
        with mock.patch.object(Q, 'llm_json', return_value=answer), \
                mock.patch.object(Q, 'jev_candidates', side_effect=AssertionError('No model calls')):
            return Q.build_query({'question': question, 'askedAt': '2026-12-09'})

    def test_same_project_survives_interpretation_and_search_plan(self):
        q = self.interpret('SK텔레콤 프로젝트에서 Java를 사용한 사람', [
            {'field': 'clientIds', 'text': 'SK텔레콤'}, {'field': 'skillIds', 'text': 'Java'}], sameProject=True)
        f = agent.plan_steps(q, agent.route(q, ''), '2026-12-09')[0]['args']['filters']
        self.assertTrue(f['sameProject'])
        def project(pid, client, skills):
            return {'projectId': pid, 'clientIds': [client], 'skillIds': skills}
        def person(eid, projects):
            return {'employeeId': eid, 'skills': [{'skillId': 'MS132'}], 'projects': projects}
        people = [person('split', [project('p1', 'C02', []), project('p2', 'C01', ['S001'])]),
                  person('together', [project('p3', 'C02', ['S001'])])]
        out = search.search({'filters': f}, people)
        self.assertEqual([p['employeeId'] for p in out['candidates']], ['together'])

    def test_independent_experience_does_not_force_same_project(self):
        q = self.interpret('SK텔레콤 경험도 있고 Java도 아는 사람', [
            {'field': 'clientIds', 'text': 'SK텔레콤'}, {'field': 'skillIds', 'text': 'Java'}], sameProject=False)
        self.assertNotIn('sameProject', agent.search_filters(q))

    def test_optional_skill_is_not_a_search_filter_and_changes_ranking(self):
        q = self.interpret('Java는 필수고 Kubernetes는 있으면 좋아', [
            {'field': 'skillIds', 'text': 'Java'}, {'field': 'skillIds', 'text': 'Kubernetes', 'preferred': True}])
        self.assertEqual(q['filters']['skillIds'], ['S001'])
        pref = next(r for r in q['resolved'] if r.get('preferred'))
        self.assertNotIn(pref['standardIds'][0], str(agent.search_filters(q)))
        preferred_id = pref['standardIds'][0]
        people = [
            {'employeeId': 'senior', 'careerYears': 20, 'skills': [{'skillId': 'MS132', 'proficiency': 3}],
             'projects': [{'projectId': 'P0001', 'skillIds': ['S001']}]},
            {'employeeId': 'preferred', 'careerYears': 5, 'skills': [{'skillId': 'MS132', 'proficiency': 2}],
             'projects': [{'projectId': 'P0001', 'skillIds': ['S001', preferred_id]}]}]
        found = search.search({'filters': agent.search_filters(q)}, people)
        self.assertEqual(len(found['candidates']), 2)
        with mock.patch.object(evaluate, 'project_links', return_value=({}, {})):
            ranked = evaluate.run({'query': q}, {'search_people': found})['ranked']
        self.assertEqual([r['employeeId'] for r in ranked['rows']], ['preferred', 'senior'])
        self.assertEqual(len(ranked['rows']), 2)

    def test_impossible_career_is_preserved_and_matches_no_people(self):
        q = self.interpret('Java 경력 100년 이상', [{'field': 'skillIds', 'text': 'Java'}], career={'min': 100})
        f = agent.search_filters(q)
        self.assertEqual(f['minCareerYears'], 100)
        out = search.search({'filters': f}, [{'employeeId': 'A', 'careerYears': 29,
                                             'skills': [{'skillId': 'MS132'}], 'projects': []}])
        self.assertEqual(out['candidates'], [])

    def test_display_name_is_not_job_id_when_fields_are_reordered(self):
        agent.names.cache_clear()
        self.addCleanup(agent.names.cache_clear)
        with mock.patch('src.chatbot.catalog._standard', return_value={'skillset': [
                {'id': 'SS10', 'job_id': 'J03', 'name': 'Software Architect'}]}):
            self.assertEqual(agent.names()['SS10'], 'Software Architect')

    def test_exact_member_skill_wins_over_other_technology(self):
        for text, expected in [('LLM 활용 서비스 개발', 'MS013'), ('테스트 자동화', 'MS077')]:
            with self.subTest(text=text):
                q = self.interpret(text + ' 수준 비교', [{'field': 'skillIds', 'text': text}], intent='growth_check')
                self.assertEqual(q['filters']['memberSkillIds'], [expected])
                with mock.patch.object(agent, 'respond', return_value=q):
                    q = agent.interpret({'req': {}})['query']
                route = agent.route(q, '')
                self.assertEqual(route['focus']['memberSkillIds'], [expected])
                me = {'employeeId': 'A', 'careerYears': 5, 'memberSkills': {expected: 3},
                      'skillsets': {'SS10': {'level': 4, 'years': 5}}}
                with mock.patch.object(backend, 'capabilities', return_value=me), \
                        mock.patch.object(backend, 'holders', return_value=[]):
                    out = compare.run({'focus': route['focus']}, {'search_people': {'candidates': [{'employeeId': 'A'}]}})
                self.assertEqual(out['basis']['id'], expected)
                self.assertEqual(out['basis']['name'], text)
                self.assertEqual(out['table']['people'][0]['values']['level'], 3)

    def test_multiple_candidates_prefer_the_skill_target_actually_has(self):
        q = {'intent': 'growth_check', 'filters': {'personSkills': [['S001', 'S002']]}}
        with mock.patch.object(agent, 'member_skill_ids', return_value={'S001': ['MS1'], 'S002': ['MS2']}):
            focus = agent.route(q, '')['focus']
        self.assertEqual(focus['memberSkillIds'], ['MS1', 'MS2'])
        with mock.patch.object(backend, 'holders', return_value=[{'employeeId': 'B', 'level': 2}]):
            b = compare._basis({'memberSkills': {'MS2': 3}, 'careerYears': 5}, focus)
        self.assertEqual((b['id'], b['level']), ('MS2', 3))

    def test_explicit_member_skill_without_holders_never_falls_back_to_skillset(self):
        with mock.patch.object(backend, 'holders', return_value=[]):
            b = compare._basis({'memberSkills': {}, 'skillsets': {'SS10': {'years': 10}}}, {'memberSkillIds': ['MS013']})
        self.assertIsNone(b)

    def test_member_skill_target_lacks_asks_instead_of_level_zero(self):
        """대상에게 없는 보유기술은 보유자가 있어도 수준 0으로 비교하지 않고 되묻는다 (Q15 LangChain 수준 0)"""
        me = {'employeeId': 'A', 'careerYears': 5, 'memberSkills': {'MS077': 3}, 'skillsets': {'SS10': {'level': 4, 'years': 5}}}
        focus = {'skillIds': [], 'memberSkillIds': ['MS050'], 'skillsetIds': [], 'names': ['LangChain']}
        with mock.patch.object(backend, 'capabilities', return_value=me), \
                mock.patch.object(backend, 'holders', return_value=[{'employeeId': 'B', 'level': 2}]) as holders, \
                mock.patch('src.chatbot.query.member_skill_ids', return_value={'S077': ['MS077']}):
            out = compare.run({'focus': focus}, {'search_people': {'candidates': [{'employeeId': 'A'}]}})
        self.assertEqual(out['status'], 'ask')
        self.assertIn('LangChain', out['ask']['question'])
        holders.assert_not_called()

    def test_optional_candidate_selection_stays_optional(self):
        pending = {'intent': 'employee_search', 'filters': {'skillIds': ['S001']}, 'target': {},
                   'resolved': [{'text': '컨테이너', 'field': 'skillIds', 'status': 'unresolved', 'preferred': True,
                                 'suggestions': [{'standardId': 'S999'}]}]}
        out = Q.choose({'pending': pending, 'option': {'field': 'skillIds', 'standardId': 'S999', 'label': '컨테이너 기술'}})
        self.assertEqual(out['filters'], {'skillIds': ['S001']})
        self.assertTrue(out['resolved'][-1]['preferred'])

    def test_agent_keeps_direct_member_skill_search_condition(self):
        q = self.interpret('테스트 자동화 경험 있는 사람', [{'field': 'skillIds', 'text': '테스트 자동화'}])
        with mock.patch.object(agent, 'respond', return_value=q):
            out = agent.interpret({'req': {}})['query']
        self.assertEqual(agent.search_filters(out)['memberSkillIds'], ['MS077'])

    def test_auto_derived_member_skill_does_not_duplicate_evaluation_condition(self):
        q = self.interpret('Java 사용하는 사람', [{'field': 'skillIds', 'text': 'Java'}])
        self.assertEqual(len(evaluate.base_conditions(q)), 1)

    def test_agent_answer_compares_requested_member_skill(self):
        for text, sid, level in [('LLM 활용 서비스 개발', 'MS013', 1), ('테스트 자동화', 'MS077', 3)]:
            with self.subTest(skill=text):
                parsed = {'branch': 'QUERY', 'intent': 'growth_check', 'conditions': [
                    {'field': 'employeeName', 'text': '류유민'}, {'field': 'skillIds', 'text': text}]}
                me = {'employeeId': 'A', 'careerYears': 5, 'memberSkills': {sid: level},
                      'skillsets': {'SS10': {'level': 4, 'years': 5}}}
                holders = [{'employeeId': f'P{i}', 'name': f'동료{i}', 'careerYears': 7, 'level': 2} for i in range(5)]
                with mock.patch.object(Q, 'llm_json', return_value=parsed), \
                        mock.patch.object(Q, 'jev_candidates', side_effect=AssertionError('No model calls')), \
                        mock.patch.object(backend, 'search', return_value={'candidates': [
                            {'employeeId': 'A', 'name': '류유민', 'projects': []}]}), \
                        mock.patch.object(backend, 'capabilities', return_value=me), \
                        mock.patch.object(backend, 'holders', return_value=holders):
                    out = agent.run({'question': f'류유민의 {text} 수준 비교', 'askedAt': '2026-12-09'})
                self.assertEqual(out['type'], 'answer')
                self.assertEqual(out['compare']['status'], 'OK')
                self.assertEqual(out['compare']['skillset']['id'], sid)
                self.assertEqual(out['compare']['skillset']['name'], text)
                self.assertEqual(out['compare']['target']['level'], level)
