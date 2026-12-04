import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from prototype.server import app
from tests.test_prototype_agent import CatalogStub, ModelStub, call, final


class PrototypeAPITest(unittest.TestCase):
    def setUp(self):
        self.llm = ModelStub([{'tool_calls': [call('search_people', {'filters': {}})]}, final()])
        self.llm.model = 'test-model'
        self.llm.key = ''
        self.jev = lambda state, questions: {}
        self.jev.model = 'test-jev'
        self.patches = [patch('prototype.server.Catalog', return_value=CatalogStub()),
                        patch('prototype.server.ChatModel', return_value=self.llm),
                        patch('prototype.server.JevModel', return_value=self.jev)]
        for p in self.patches:
            p.start()
        self.client = TestClient(app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        for p in reversed(self.patches):
            p.stop()

    def test_route_uses_real_agent_contract_without_network(self):
        response = self.client.post('/api/prototype/chat', json={
            'question': '찾아줘', 'askedAt': '2026-12-03', 'conversationId': 'api-test', 'history': []})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['type'], 'answer')
        self.assertEqual(data['results'][0]['employeeId'], 'V001')
        self.assertEqual(data['trace'][0]['tool'], 'search_people')

    def test_invalid_question_or_calendar_date_is_rejected_before_model(self):
        for question, asked_at in [('   ', '2026-12-03'), ('찾아줘', '2026-02-31')]:
            response = self.client.post('/api/prototype/chat', json={
                'question': question, 'askedAt': asked_at, 'conversationId': 'api-test'})
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.llm.requests, [])

    def test_health_never_returns_credentials(self):
        response = self.client.get('/api/prototype/health')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['employeeCount'], 3)
        self.assertNotIn('API_KEY', response.text)


if __name__ == '__main__':
    unittest.main()
