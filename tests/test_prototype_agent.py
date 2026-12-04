import json
import os
import unittest
from unittest import mock

from prototype.agent import Agent

# Most tests pin the project-count mode; Noul mode has its own test below.
os.environ['PROTOTYPE_SCORING'] = 'count'


class CatalogStub:
    employees = {'V001': {}, 'V002': {}, 'V003': {}}

    def basic(self, eid):
        return {'employeeId': eid, 'name': eid, 'careerYears': 5}

    def markdown(self, eid):
        return '# 구성원 ' + eid

    def search(self, filters, candidate_ids=None, limit=20):
        ids = ['V001', 'V002'] if candidate_ids is None else candidate_ids
        if filters.get('skills') == ['없는기술']:
            ids = []
        return {'total': len(ids), 'candidateIds': ids, 'candidates': [self.basic(i) for i in ids], 'truncated': False, 'notes': []}

    def evidence(self, eid, focus=''):
        return {**self.basic(eid), 'text': f'[{eid}:L1] Java 개발을 직접 담당했다.', 'refs': [eid + ':L1']}


def call(name, arguments, cid='call1'):
    return {'id': cid, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(arguments)}}


class ModelStub:
    def __init__(self, messages):
        self.responses = iter(messages)
        self.requests = []

    def __call__(self, messages, tools, timeout=25):
        self.requests.append(messages)
        return {'message': next(self.responses)}


def final(text='조회 결과입니다.'):
    return {'content': json.dumps({'type': 'answer', 'message': text, 'employeeIds': ['V001', 'V002']})}


class AgentTest(unittest.TestCase):
    def req(self, question='Java 경험자를 찾아줘', conv='test'):
        return {'question': question, 'askedAt': '2026-12-03', 'conversationId': conv}

    def test_real_loop_passes_tool_output_back_to_model_and_original_markdown_to_frontend(self):
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {'skills': ['Java']},
                           'conditions': [{'id': 'java', 'text': 'Java', 'kind': 'required'}]})]}, final()])
        agent = Agent(CatalogStub(), model, None)
        response = agent.chat(self.req())
        self.assertEqual(response['type'], 'answer')
        self.assertEqual(response['results'][0]['markdown'], '# 구성원 V001')
        self.assertEqual(response['interpretedConditions'][0]['kind'], 'required')
        self.assertEqual(model.requests[1][-1]['role'], 'tool')
        self.assertIn('candidateIds', model.requests[1][-1]['content'])

    def test_followup_cannot_invent_employee_outside_prior_scope(self):
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}})]}, final(),
                           {'tool_calls': [call('compare_people', {'employee_ids': ['V001', 'V003']})]}, final()])
        agent = Agent(CatalogStub(), model, None)
        agent.chat(self.req())
        response = agent.chat(self.req('그중 두 명 비교해줘'))
        self.assertEqual(response['trace'][0]['status'], 'error')
        self.assertNotIn('V003', [r['employeeId'] for r in response['results']])

    def test_empty_previous_result_does_not_expand_to_all_people(self):
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {'skills': ['없는기술']}})]}, final(),
                           {'tool_calls': [call('search_people', {'filters': {}, 'use_previous_results': True})]}, final()])
        agent = Agent(CatalogStub(), model, None)
        agent.chat(self.req())
        response = agent.chat(self.req('그중 Java 있는 사람'))
        self.assertEqual(response['results'], [])

    def test_clarification_is_limited_to_two_for_unresolved_request(self):
        model = ModelStub([{'tool_calls': [call('ask_user', {'question': '누구인가요?'})]},
                           {'tool_calls': [call('ask_user', {'question': '어떤 기준인가요?'})]},
                           {'tool_calls': [call('ask_user', {'question': '다시 알려주세요.'})]}, final('기준이 없어 비교를 보류합니다.')])
        agent = Agent(CatalogStub(), model, None)
        first = agent.chat(self.req())
        second = agent.chat(self.req('그 사람'))
        third = agent.chat(self.req('알아서'))
        self.assertEqual([first['type'], second['type']], ['clarify', 'clarify'])
        self.assertNotEqual(third['type'], 'clarify')
        self.assertFalse(third['trace'][0]['result']['accepted'])

    def test_tool_free_hallucinated_data_answer_is_not_presented_as_verified(self):
        response = Agent(CatalogStub(), ModelStub([final('가상의 직원 추천입니다.')]), None).chat(self.req())
        self.assertEqual(response['type'], 'notice')
        self.assertEqual(response['results'], [])

    def test_display_count_comes_from_the_tool_argument_not_from_parsing_the_question(self):
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}, 'display_limit': 1})]}, final()])
        response = Agent(CatalogStub(), model, None).chat(self.req('Java 있는 사람 찾아줘'))
        self.assertEqual(len(response['results']), 1)

    def test_comparison_table_is_always_the_servers(self):
        model = ModelStub([{'tool_calls': [call('compare_people', {'employee_ids': ['V001', 'V002']})]},
                           final('두 사람을 비교했습니다.\n\n| 직원 | 경력 |\n|---|---|\n| V001 | 99년 |')])
        message = Agent(CatalogStub(), model, None).chat(self.req('V001과 V002 비교'))['message']
        self.assertIn('| 직원 | 전체 경력 | 기록된 프로젝트 | 확인한 참여 역할 예시 |', message)

    def test_compared_people_are_the_graph_focus_and_distributions_are_chart_data(self):
        class Agg(CatalogStub):
            def aggregate(self, dimension, employee_ids=None, filters=None):
                return {'dimension': dimension, 'totalEmployees': 3, 'notes': [],
                        'rows': [{'name': 'Java', 'count': 2, 'employeeIds': ['V001', 'V002']}]}
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}, 'display_limit': 3}, 'c1'),
                                           call('compare_people', {'employee_ids': ['V001', 'V002']}, 'c2'),
                                           call('aggregate_capabilities', {'dimension': 'skill'}, 'c3')]}, final('비교했습니다.')])
        response = Agent(Agg(), model, None).chat(self.req('찾고 두 명 비교하고 기술 분포도'))
        self.assertEqual(response['focusEmployeeIds'], ['V001', 'V002'])
        self.assertEqual(response['distributions'], [{'dimension': 'skill', 'label': '기술', 'totalEmployees': 3,
                                                      'rows': [{'name': 'Java', 'count': 2}]}])

    def test_search_with_distribution_uses_server_text_for_both(self):
        class Agg(CatalogStub):
            def aggregate(self, dimension, employee_ids=None, filters=None):
                return {'dimension': dimension, 'totalEmployees': 2, 'notes': [], 'rows': [{'name': 'Java', 'count': 2, 'employeeIds': []}]}
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {'skills': ['Java']}}, 'c1'),
                                           call('aggregate_capabilities', {'dimension': 'domain', 'use_previous_results': True}, 'c2')]},
                           final('2명이고 도메인은 99개입니다.')])
        message = Agent(Agg(), model, None).chat(self.req('Java 경험자와 그 사람들의 도메인 분포'))['message']
        self.assertTrue(message.startswith('조건에 맞는 2명입니다. 도메인별 인원을 집계했습니다.'))
        self.assertNotIn('99개', message)

    def test_all_search_candidates_are_evaluated_before_display_limit_and_model_cannot_reorder(self):
        criteria = [{'id': 'java', 'label': 'Java', 'requirement': 'Java 업무 경험', 'rubricId': 'responsibility_depth'},
                    {'id': 'role', 'label': '핵심 역할', 'requirement': '핵심 역할 경험', 'rubricId': 'responsibility_depth'}]
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}, 'display_limit': 1})]},
                           {'tool_calls': [call('evaluate_candidates', {'employee_ids': ['V001'], 'criteria': criteria})]},
                           final('추천 결과입니다.')])
        evaluated_ids = []
        def jev(state, questions):
            eid = json.loads(state)['employeeId']
            evaluated_ids.append(eid)
            return {'answers': {key: ({'choice': 'supported'} if key.startswith('support_') else
                                      {'score': 1 if eid == 'V002' else 0, 'confidence': .9}) for key in questions}}
        response = Agent(CatalogStub(), model, jev).chat(self.req('추천할 사람 1명'))
        self.assertEqual(set(evaluated_ids), {'V001', 'V002'})
        self.assertEqual([r['employeeId'] for r in response['results']], ['V002'])
        self.assertNotIn('scatter', response)
        self.assertEqual(response['visualizationStatus'], 'single_displayed_candidate')

    def test_followup_uses_displayed_people_not_unseen_analysis_pool(self):
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}, 'display_limit': 1})]}, final(),
                           {'tool_calls': [call('search_people', {'filters': {}, 'use_previous_results': True})]}, final()])
        agent = Agent(CatalogStub(), model, None)
        first = agent.chat(self.req('1명 찾아줘'))
        second = agent.chat(self.req('그중 다시 찾아줘'))
        self.assertEqual([r['employeeId'] for r in first['results']], ['V001'])
        self.assertEqual([r['employeeId'] for r in second['results']], ['V001'])

    def test_direct_named_comparison_returns_employee_cards_without_a_prior_search(self):
        model = ModelStub([{'tool_calls': [call('compare_people', {'employee_ids': ['V001', 'V002']})]}, final()])
        response = Agent(CatalogStub(), model, None).chat(self.req('V001과 V002 경력 비교'))
        self.assertEqual([r['employeeId'] for r in response['results']], ['V001', 'V002'])
        self.assertIn('| 직원 |', response['message'])

    def test_compound_search_and_compare_keeps_all_requested_search_results(self):
        class ThreePeople(CatalogStub):
            def search(self, filters, candidate_ids=None, limit=20):
                ids = ['V001', 'V002', 'V003']
                return {'total': 3, 'candidateIds': ids, 'candidates': [self.basic(i) for i in ids], 'truncated': False, 'notes': []}
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}, 'display_limit': 3})]},
                           {'tool_calls': [call('compare_people', {'employee_ids': ['V001', 'V002']})]}, final()])
        response = Agent(ThreePeople(), model, None).chat(self.req('3명 찾아서 앞 두 명 비교해줘'))
        self.assertEqual([r['employeeId'] for r in response['results']], ['V001', 'V002', 'V003'])
        self.assertIn('| 직원 |', response['message'])

    def test_existence_checks_filter_the_pool_and_never_become_scores(self):
        class Counted(CatalogStub):
            def project_count(self, eid, match):
                return {'V001': 0, 'V002': 2}[eid]
            def has_experience(self, eid, match):
                return eid == 'V002'
        criteria = [{'id': 'fin', 'label': '금융 경험', 'requirement': '금융 경험', 'rubricId': 'experience_exists', 'match': {'domains': ['금융']}},
                    {'id': 'rich', 'label': '금융 풍부', 'requirement': '금융 풍부', 'rubricId': 'experience_richness', 'match': {'domains': ['금융']}},
                    {'id': 'depth', 'label': '설계', 'requirement': '설계 주도', 'rubricId': 'responsibility_depth'}]
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}})]},
                           {'tool_calls': [call('evaluate_candidates', {'criteria': criteria})]}, final()])
        evaluated = []
        def jev(state, questions):
            evaluated.append(json.loads(state)['employeeId'])
            return {'answers': {'support_0': {'choice': 'supported'}, 'score_0': {'score': 3}}}
        response = Agent(Counted(), model, jev).chat(self.req('금융 경험 있고 풍부하며 설계 주도한 사람'))
        self.assertEqual(evaluated, ['V002'])
        self.assertEqual([c['id'] for c in response['criteria']], ['rich', 'depth'])
        self.assertEqual([r['employeeId'] for r in response['results']], ['V002'])
        self.assertIn('금융 경험', response['message'])
        self.assertIn('1명', response['message'])

    def test_search_with_two_conditions_gets_a_scatter_of_project_counts_without_jev(self):
        ids = ['V001', 'V002', 'V003']
        counts = {('V001', 'Java'): 1, ('V002', 'Java'): 5, ('V003', 'Java'): 3,
                  ('V001', 'Kafka'): 4, ('V002', 'Kafka'): 0, ('V003', 'Kafka'): 2}
        class Counted(CatalogStub):
            def search(self, filters, candidate_ids=None, limit=None):
                return {'total': 3, 'candidateIds': ids, 'candidates': [self.basic(i) for i in ids], 'truncated': False, 'notes': []}
            def project_count(self, eid, match):
                return counts[(eid, match['skills'][0])]
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {'skills': ['Java', 'Kafka']}})]}, final()])
        response = Agent(Counted(), model, None).chat(self.req('Java와 Kafka 경험 있는 사람'))
        self.assertEqual(response['visualizationStatus'], 'ready')
        self.assertEqual({c['label'] for c in response['criteria']}, {'Java 프로젝트 수', 'Kafka 프로젝트 수'})
        self.assertEqual(len(response['scatter']['points']), 3)

    def test_ranked_list_and_scores_in_the_message_come_from_the_server(self):
        counts = {('V001', 'Java'): 1, ('V002', 'Java'): 5, ('V001', 'Kafka'): 4, ('V002', 'Kafka'): 0}
        class Counted(CatalogStub):
            def project_count(self, eid, match):
                return counts[(eid, match['skills'][0])]
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {'skills': ['Java', 'Kafka']}})]},
                           final('두 조건을 모두 가진 사람을 프로젝트 수 기준으로 정리했습니다.')])
        response = Agent(Counted(), model, None).chat(self.req('Java와 Kafka 경험 있는 사람'))
        self.assertIn('| 순위 | 직원 | Java 프로젝트 수 | Kafka 프로젝트 수 |', response['message'])
        # V001 (20, 60) is closer to (100, 100) than V002 (80, 0).
        self.assertIn('| 1 | V001 | 20점 · 1건 | 60점 · 4건 |', response['message'])
        self.assertIn('| 2 | V002 | 80점 · 5건 | 0점 · 0건 |', response['message'])

    def test_model_written_per_person_lists_are_dropped_when_the_server_table_exists(self):
        counts = {('V001', 'Java'): 1, ('V002', 'Java'): 5, ('V001', 'Kafka'): 4, ('V002', 'Kafka'): 0}
        class Counted(CatalogStub):
            def project_count(self, eid, match):
                return counts[(eid, match['skills'][0])]
        text = '프로젝트 수 기준으로 정리했습니다.\n\n1. **V002**: Java 25건\n2. **V001**: Kafka 9건\n\n- 직원 ID: V001\n  - 경력 5년'
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {'skills': ['Java', 'Kafka']}})]}, final(text)])
        message = Agent(Counted(), model, None).chat(self.req('Java와 Kafka 경험 있는 사람'))['message']
        self.assertTrue(message.startswith('조건에 맞는 2명을 Java 프로젝트 수, Kafka 프로젝트 수 기준으로 정렬했습니다.'))
        self.assertNotIn('25건', message)
        self.assertNotIn('9건', message)
        self.assertNotIn('경력 5년', message)

    def test_recommendation_planned_in_one_call_finishes_with_a_server_written_answer(self):
        counts = {('V001', 'Java'): 1, ('V002', 'Java'): 5, ('V001', 'Kafka'): 4, ('V002', 'Kafka'): 0}
        class Counted(CatalogStub):
            def project_count(self, eid, match):
                return counts[(eid, match['skills'][0])]
        criteria = [{'id': 'a', 'label': 'LLM이 지은 이름', 'requirement': 'Java 경험 풍부', 'rubricId': 'experience_richness', 'match': {'skills': ['Java']}},
                    {'id': 'b', 'label': 'Kafka 많이', 'requirement': 'Kafka 경험 풍부', 'rubricId': 'experience_richness', 'match': {'skills': ['Kafka']}}]
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}}, 'c1'),
                                           call('evaluate_candidates', {'criteria': criteria}, 'c2')]}])
        response = Agent(Counted(), model, None).chat(self.req('Java Kafka 풍부한 사람 추천'))
        self.assertEqual(response['execution']['llmCalls'], 1)
        self.assertEqual(response['type'], 'answer')
        self.assertTrue(response['message'].startswith('조건에 맞는 2명을 Java 프로젝트 수, Kafka 프로젝트 수 기준으로 정렬했습니다.'))
        # Column names come from what was actually counted, not from the model's label.
        self.assertIn('| 순위 | 직원 | Java 프로젝트 수 | Kafka 프로젝트 수 |', response['message'])
        self.assertNotIn('LLM이 지은 이름', response['message'])

    def test_an_item_that_is_zero_for_everyone_is_stated_plainly(self):
        class Counted(CatalogStub):
            def project_count(self, eid, match):
                return 0 if 'roles' in match else {'V001': 1, 'V002': 3}[eid]
        criteria = [{'id': 'a', 'label': 'x', 'requirement': 'Java 결제 설계', 'rubricId': 'experience_richness',
                     'match': {'skills': ['Java'], 'keywords': ['결제'], 'roles': ['AA', 'TA']}},
                    {'id': 'b', 'label': 'y', 'requirement': 'Kafka', 'rubricId': 'experience_richness', 'match': {'skills': ['Kafka']}}]
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}}, 'c1'), call('evaluate_candidates', {'criteria': criteria}, 'c2')]}])
        message = Agent(Counted(), model, None).chat(self.req('추천'))['message']
        self.assertIn('Java·결제·역할(AA/TA) 프로젝트 수', message)
        self.assertIn('Java·결제·역할(AA/TA) 프로젝트 수: 한 프로젝트에서 이 조건을 모두 만족한 기록이 2명 모두 0건입니다.', message)

    def test_every_search_condition_is_measured_even_if_the_model_scored_only_one(self):
        class Counted(CatalogStub):
            def project_count(self, eid, match):
                return {('V001', 'domains'): 4, ('V002', 'domains'): 1, ('V001', 'roles'): 1, ('V002', 'roles'): 5}.get(
                    (eid, next(iter(match))), 2) if len(match) == 1 else {'V001': 1, 'V002': 1}[eid]
        criteria = [{'id': 'a', 'label': 'x', 'requirement': '금융 PM 풍부', 'rubricId': 'experience_richness',
                     'match': {'domains': ['금융'], 'roles': ['PM']}}]
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {'domains': ['금융'], 'roles': ['PM']}}, 'c1'),
                                           call('evaluate_candidates', {'criteria': criteria}, 'c2')]}])
        response = Agent(Counted(), model, None).chat(self.req('금융 경험 풍부한 PM 추천'))
        self.assertEqual([c['label'] for c in response['criteria']],
                         ['금융·역할(PM) 프로젝트 수', '금융 프로젝트 수', '역할(PM) 프로젝트 수'])
        self.assertEqual(response['visualizationStatus'], 'ready')

    def test_noul_mode_filters_data_checkable_conditions_and_sends_only_judgments_to_jev(self):
        ids = ['V001', 'V002', 'V003']
        class Three(CatalogStub):
            employees = {i: {} for i in ids}
            def search(self, filters, candidate_ids=None, limit=None):
                return {'total': 3, 'candidateIds': ids, 'candidates': [self.basic(i) for i in ids], 'truncated': False, 'notes': []}
            def has_experience(self, eid, match):
                return eid != 'V003'
        criteria = [{'id': 'pay', 'label': 'Java 결제 설계 풍부', 'requirement': 'Java 기반 결제 시스템 설계 경험이 풍부하다', 'rubricId': 'experience_richness'},
                    {'id': 'lead', 'label': '결제 설계 주도', 'requirement': '결제 시스템 설계를 주도했다', 'rubricId': 'responsibility_depth'},
                    {'id': 'kafka', 'label': 'Kafka 경험', 'requirement': 'Kafka 사용 경험이 있다', 'rubricId': 'experience_exists', 'match': {'skills': ['Kafka']}}]
        asked = []
        def jev(state, questions):
            eid = json.loads(state)['employeeId']
            asked.append((eid, len(questions)))
            return {'answers': {'noul_0': {'noul': .3 if eid == 'V001' else .6}, 'noul_1': {'noul': .9 if eid == 'V001' else .4}}}
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}}, 'c1'), call('evaluate_candidates', {'criteria': criteria}, 'c2')]}])
        with mock.patch.dict(os.environ, {'PROTOTYPE_SCORING': 'noul'}):
            response = Agent(Three(), model, jev).chat(self.req('추천'))
        # "Kafka 있음" is answered by the data: V003 is filtered out and Jev is never asked about Kafka.
        self.assertEqual(sorted(asked), [('V001', 2), ('V002', 2)])
        self.assertEqual([c['label'] for c in response['criteria']], ['Java 결제 설계 풍부', '결제 설계 주도'])
        self.assertEqual(response['scatter']['metric'], 'fit_probability')
        self.assertIn('적합 확률(Jev Noul) 기준으로 정렬했습니다.', response['message'])
        self.assertIn('| 30% | 90% |', response['message'])
        self.assertIn('Kafka 경험 조건을 충족하지 않는 1명을 후보에서 뺐습니다.', response['message'])

    def test_noul_mode_splits_a_judgment_into_its_aspects(self):
        criteria = [{'id': 'pay', 'label': 'Java 결제 설계 풍부', 'requirement': 'Java 기반 결제 시스템 설계 경험이 풍부하다',
                     'rubricId': 'experience_richness', 'aspects': ['Java로 개발한 경험이 풍부하다', '결제 시스템 설계 경험이 풍부하다']}]
        asked = []
        def jev(state, questions):
            asked.append(sorted(q['instructions'].split('「')[1].split('」')[0] for q in questions.values()))
            eid = json.loads(state)['employeeId']
            return {'answers': {'noul_0': {'noul': .8 if eid == 'V001' else .4}, 'noul_1': {'noul': .3 if eid == 'V001' else .7}}}
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}}, 'c1'), call('evaluate_candidates', {'criteria': criteria}, 'c2')]}])
        with mock.patch.dict(os.environ, {'PROTOTYPE_SCORING': 'noul'}):
            response = Agent(CatalogStub(), model, jev).chat(self.req('추천'))
        self.assertEqual([c['label'] for c in response['criteria']], ['Java로 개발한 경험이 풍부하다', '결제 시스템 설계 경험이 풍부하다'])
        self.assertEqual(asked[0], ['Java로 개발한 경험이 풍부하다', '결제 시스템 설계 경험이 풍부하다'])
        self.assertEqual(response['visualizationStatus'], 'ready')

    def test_noul_mode_splits_a_judgment_by_the_kinds_in_its_match(self):
        lumped = [{'label': 'Java 결제 설계', 'requirement': 'Java 기반 결제 시스템 설계 경험이 풍부하다', 'rubricId': 'experience_richness',
                   'match': {'skills': ['Java'], 'keywords': ['결제']}, 'aspects': ['Java로 결제 시스템 설계 경험이 풍부하다']}]
        asked = []
        def jev(state, questions):
            asked.append([q['instructions'] for q in questions.values()])
            return {'answers': {k: {'noul': .5 if json.loads(state)['employeeId'] == 'V001' else .7} for k in questions}}
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}}, 'c1'), call('evaluate_candidates', {'criteria': lumped}, 'c2')]}])
        with mock.patch.dict(os.environ, {'PROTOTYPE_SCORING': 'noul'}):
            response = Agent(CatalogStub(), model, jev).chat(self.req('추천'))
        self.assertEqual([c['label'] for c in response['criteria']], ['Java 경험', '결제 업무 경험'])
        self.assertEqual(response['execution']['llmCalls'], 1)
        # Each aspect is asked with the original condition as context.
        self.assertIn('Java 기반 결제 시스템 설계 경험이 풍부하다', asked[0][0])
        self.assertIn('Java', asked[0][0])
        self.assertIn('결제', asked[0][1])

    def test_distribution_answer_needs_one_model_call_and_no_model_numbers(self):
        class Agg(CatalogStub):
            def aggregate(self, dimension, employee_ids=None, filters=None):
                return {'dimension': dimension, 'totalEmployees': 3, 'notes': [],
                        'rows': [{'name': 'Java', 'count': 2, 'employeeIds': ['V001', 'V002']}]}
        model = ModelStub([{'tool_calls': [call('aggregate_capabilities', {'dimension': 'skill'})]}])
        response = Agent(Agg(), model, None).chat(self.req('기술 분포'))
        self.assertEqual(response['execution']['llmCalls'], 1)
        self.assertTrue(response['message'].startswith('기술별 인원을 집계했습니다.'))

    def test_plain_search_answer_states_the_count_from_code(self):
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {'skills': ['Java']}})]},
                           final('137명입니다. V001 (99년 경력), V002 (1년)')])
        message = Agent(CatalogStub(), model, None).chat(self.req('Java 보유자'))['message']
        self.assertTrue(message.startswith('조건에 맞는 2명입니다.'))
        self.assertNotIn('99년', message)

    def test_distribution_table_is_built_by_the_server(self):
        class Agg(CatalogStub):
            def aggregate(self, dimension, employee_ids=None, filters=None):
                return {'dimension': dimension, 'totalEmployees': 3, 'notes': [],
                        'rows': [{'name': 'Java', 'count': 2, 'employeeIds': ['V001', 'V002']}, {'name': 'Kafka', 'count': 1, 'employeeIds': ['V001']}]}
        model = ModelStub([{'tool_calls': [call('aggregate_capabilities', {'dimension': 'skill'})]},
                           final('기술 분포입니다.\n\n| 기술 | 인원 |\n|---|---|\n| Java | 99 |')])
        message = Agent(Agg(), model, None).chat(self.req('기술 분포'))['message']
        self.assertNotIn('99', message)
        self.assertIn('| Java | 2 |', message)

    def test_existence_condition_also_gives_an_experience_amount_axis(self):
        class Counted(CatalogStub):
            def has_experience(self, eid, match):
                return True
            def project_count(self, eid, match):
                return {'V001': 1, 'V002': 6}[eid] if 'keywords' in match else {'V001': 3, 'V002': 0}[eid]
        criteria = [{'id': 'pay', 'label': 'Java 결제 경험 풍부', 'requirement': 'Java 결제', 'rubricId': 'experience_richness',
                     'match': {'skills': ['Java'], 'keywords': ['결제']}},
                    {'id': 'kafka', 'label': 'Kafka 경험', 'requirement': 'Kafka 사용', 'rubricId': 'experience_exists', 'match': {'skills': ['Kafka']}}]
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {'skills': ['Java', 'Kafka']}})]},
                           {'tool_calls': [call('evaluate_candidates', {'criteria': criteria})]}, final()])
        response = Agent(Counted(), model, None).chat(self.req('Java 결제 경험 풍부하고 Kafka 있는 사람 추천'))
        self.assertEqual([c['label'] for c in response['criteria']], ['Java·결제 프로젝트 수', 'Kafka 프로젝트 수', 'Java 프로젝트 수'])
        self.assertEqual(response['visualizationStatus'], 'ready')

    def test_zero_minimum_career_is_no_condition_not_an_error(self):
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {'minCareerYears': 0}})]}, final()])
        response = Agent(CatalogStub(), model, None).chat(self.req('Java 경험자'))
        self.assertEqual(response['trace'][0]['status'], 'ok')

    def test_llm_rounds_are_capped_at_four(self):
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}}, f'c{i}')]} for i in range(6)])
        response = Agent(CatalogStub(), model, None).chat(self.req())
        self.assertEqual(response['execution']['llmCalls'], 4)

    def test_everyone_matching_is_plotted_and_top_ten_are_highlighted(self):
        ids = [f'V{i:03d}' for i in range(1, 16)]
        class Many(CatalogStub):
            employees = {i: {} for i in ids}
            def search(self, filters, candidate_ids=None, limit=None):
                return {'total': 15, 'candidateIds': ids, 'candidates': [self.basic(i) for i in ids], 'truncated': False, 'notes': []}
        criteria = [{'id': 'a', 'label': 'A', 'requirement': 'A 주도', 'rubricId': 'responsibility_depth'},
                    {'id': 'b', 'label': 'B', 'requirement': 'B 주도', 'rubricId': 'responsibility_depth'}]
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}})]},
                           {'tool_calls': [call('evaluate_candidates', {'criteria': criteria})]}, final()])
        def jev(state, questions):
            n = int(json.loads(state)['employeeId'][1:])
            return {'answers': {'support_0': {'choice': 'supported'}, 'score_0': {'score': n % 5},
                                'support_1': {'choice': 'supported'}, 'score_1': {'score': (n * 3) % 5}}}
        response = Agent(Many(), model, jev).chat(self.req('추천해줘'))
        self.assertEqual(len(response['results']), 10)
        self.assertEqual(len(response['scatter']['points']), 15)
        self.assertEqual(sum(p['recommended'] for p in response['scatter']['points']), 10)

    def test_single_employee_lookup_returns_that_employee_card(self):
        model = ModelStub([{'tool_calls': [call('get_career_evidence', {'employee_ids': ['V003']})]}, final()])
        response = Agent(CatalogStub(), model, None).chat(self.req('V003의 프로젝트 역할을 알려줘'))
        self.assertEqual([r['employeeId'] for r in response['results']], ['V003'])

    def test_truncated_pool_scope_is_explained_once(self):
        class ManyPeople(CatalogStub):
            def search(self, filters, candidate_ids=None, limit=20):
                return {'total': 48, 'candidateIds': ['V001', 'V002'], 'candidates': [self.basic('V001'), self.basic('V002')],
                        'truncated': True, 'notes': ['일치한 48명 중 직원 ID 순 앞 2명만 이번 분석 후보로 반환했습니다.']}
        model = ModelStub([{'tool_calls': [call('search_people', {'filters': {}})]}, final()])
        response = Agent(ManyPeople(), model, None).chat(self.req())
        self.assertEqual(response['message'].count('이번 분석 후보로'), 1)


if __name__ == '__main__':
    unittest.main()
