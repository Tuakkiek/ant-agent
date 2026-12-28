import copy
from dataclasses import replace
import json
import unittest
from unittest.mock import Mock, MagicMock, patch

import requests

from app.modules.ai.service import GWAIChat
from app.integrations.gwai import GWAI
from app.integrations.tavily import Tavily, public_url
from app.common.exceptions import AIError
from app.modules.ai.worker import Worker
from tests.unit.test_engine import cfg
from tests.unit.test_ai_router import gateway


def tool_reply(name, args, ident='call-1'):
    return gateway(blocks=[{'type': 'tool_use', 'id': ident, 'name': name, 'input': args}], stop='tool_use')


def setup(replies, **options):
    config = replace(cfg(), gwai_api_key='gateway-secret', tavily_api_key='tavily-secret',
                     catalog_mode='disabled', **options)
    session = Mock()
    session.post.side_effect = replies
    tavily = Mock()
    tavily.search.return_value = {'success': True, 'results': [
        {'url': 'https://www.python.org/downloads/', 'content': 'Python release', 'title': 'Python'}]}
    tavily.extract.return_value = copy.deepcopy(tavily.search.return_value)
    return GWAIChat(config, GWAI(config, session), tavily), session, tavily


class AgentTests(unittest.TestCase):
    def test_plain_chat_never_searches_or_uses_other_model(self):
        client, session, tavily = setup([gateway('Xin chào')])
        result = client.chat([], 'hi')
        self.assertEqual((result.provider, result.model), ('gwai', 'gemini-4-hydrogen'))
        tavily.search.assert_not_called()
        self.assertEqual(session.post.call_count, 1)
        self.assertFalse(hasattr(client, 'openrouter'))

    def test_automatic_search_and_tool_result_and_citation(self):
        client, session, tavily = setup([tool_reply('web_search', {'query': 'Python latest'}), gateway('Python [1]')])
        stages = []
        result = client.chat([], 'Python mới nhất?', progress=stages.append)
        self.assertIn('[1] https://www.python.org/downloads/', result.text)
        self.assertEqual(stages, ['searching', 'synthesizing', 'done'])
        second = session.post.call_args_list[1].kwargs['json']
        self.assertEqual(second['messages'][-1]['content'][0]['type'], 'tool_result')
        self.assertIn('source_id', second['messages'][-1]['content'][0]['content'])
        self.assertTrue(all(c.kwargs['json']['model'] == 'gemini-4-hydrogen' for c in session.post.call_args_list))

    def test_multiple_search_rounds_and_extract(self):
        client, session, tavily = setup([
            tool_reply('web_search', {'query': 'Python official', 'include_domains': ['python.org']}),
            tool_reply('web_search', {'query': 'Python releases', 'time_range': 'week'}, 'call-2'),
            tool_reply('read_web_pages', {'urls': ['https://www.python.org/downloads/']}, 'call-3'),
            gateway('Compared [1]')])
        client.chat([], 'compare')
        self.assertEqual(tavily.search.call_count, 2)
        self.assertEqual(tavily.extract.call_count, 1)
        self.assertEqual(session.post.call_count, 4)

    def test_repeated_queries_cached_within_job(self):
        client, _, tavily = setup([tool_reply('web_search', {'query': 'Python'}),
                                   tool_reply('web_search', {'query': 'Python'}, 'call-2'), gateway('ok [1]')])
        client.chat([], 'test')
        tavily.search.assert_called_once()

    def test_search_error_returns_tool_result_without_model_fallback(self):
        client, session, tavily = setup([tool_reply('web_search', {'query': 'Python'}), gateway('Không lấy được nguồn')])
        tavily.search.side_effect = AIError('tavily_401')
        self.assertEqual(client.chat([], 'test').provider, 'gwai')
        self.assertIn('tavily_401', json.dumps(session.post.call_args.kwargs['json']))

    def test_gateway_error_never_calls_another_provider(self):
        client, _, tavily = setup([requests.Timeout()])
        with self.assertRaisesRegex(AIError, 'timeout'):
            client.chat([], 'test')
        tavily.search.assert_not_called()

    def test_unknown_extract_url_and_secret_queries_are_rejected(self):
        for name, args in [('read_web_pages', {'urls': ['http://127.0.0.1/private']}),
                           ('web_search', {'query': 'password=privatepass'}),
                           ('web_search', {'query': 'tavily-secret'}),
                           ('web_search', {'query': 'test', 'unexpected': True})]:
            with self.subTest(args=args):
                client, session, tavily = setup([tool_reply(name, args), gateway('ok')])
                client.chat([], 'test')
                tavily.search.assert_not_called()
                tavily.extract.assert_not_called()
                self.assertIn('invalid_tool_arguments', json.dumps(session.post.call_args.kwargs['json']))

    def test_search_limit_and_final_synthesis(self):
        client, session, tavily = setup([
            tool_reply('web_search', {'query': 'one'}), tool_reply('web_search', {'query': 'two'}, 'call-2'),
            gateway('ok [1]')], tavily_max_searches=1, max_job_calls=3)
        client.chat([], 'test')
        tavily.search.assert_called_once()
        self.assertNotIn('tools', session.post.call_args.kwargs['json'])
        self.assertIn('search_budget', json.dumps(session.post.call_args.kwargs['json']))

    def test_ai_daily_quota_stops_followup(self):
        client, session, _ = setup([tool_reply('web_search', {'query': 'one'})])
        with self.assertRaisesRegex(AIError, 'budget'):
            client.chat([], 'test', reserve=lambda: False)
        self.assertEqual(session.post.call_count, 1)

    def test_unverified_urls_and_invalid_citations_filtered(self):
        client, _, _ = setup([gateway('Claim [99] https://invented.example/test')])
        answer = client.chat([], 'test').text
        self.assertNotIn('invented.example', answer)
        self.assertNotIn('[99]', answer)

    def test_only_hydrogen_accepted(self):
        with self.assertRaises(ValueError):
            GWAIChat(replace(cfg(), gwai_model='other-model'))

    def test_vision_uses_same_gateway_and_no_tavily(self):
        visual = dict(brand='vivo', model='X100', color='black', ram_gb=None, storage_gb=None,
                      possible_models=['X100'], evidence=['logo'], requires_verification=False)
        client, session, tavily = setup([gateway(json.dumps(visual))])
        with patch('app.modules.ai.legacy_service.download_image', return_value='data:image/jpeg;base64,AQ=='):
            result = client.chat([], 'recognize', photo_url='https://res.cloudinary.com/test.jpg')
        self.assertEqual(result.provider, 'gwai')
        self.assertEqual(session.post.call_args.kwargs['json']['model'], 'gemini-4-hydrogen')
        tavily.search.assert_not_called()

    def test_worker_progress_is_visible_once_per_stage(self):
        client, _, _ = setup([tool_reply('web_search', {'query': 'one'}),
                              tool_reply('web_search', {'query': 'two'}, 'call-2'), gateway('ok [1]')])
        store, push = Mock(), Mock(return_value={'ok': True})
        store.cfg = client.settings
        store.start_call.return_value = 1
        store.history.return_value = []
        worker = Worker(store, client, push)
        worker.generate(Mock(), {'id': 1, 'kind': 'chat', 'input_text': 'search', 'attempts': 0})
        self.assertEqual(push.call_count, 2)
        self.assertTrue(all(call.args[0] == client.settings.admin for call in push.call_args_list))
        store.save_answer.assert_called_once()

    def test_progress_failure_does_not_lose_answer(self):
        client, _, _ = setup([tool_reply('web_search', {'query': 'one'}), gateway('ok [1]')])
        store = Mock()
        store.cfg = client.settings
        store.start_call.return_value = 1
        store.history.return_value = []
        worker = Worker(store, client, Mock(side_effect=RuntimeError('delivery uncertain')))
        worker.generate(Mock(), {'id': 1, 'kind': 'chat', 'input_text': 'search', 'attempts': 0})
        store.save_answer.assert_called_once()


class TransportTests(unittest.TestCase):
    def make(self, data, code=200):
        session = Mock()
        response = MagicMock(status_code=code)
        response.__enter__.return_value = response
        response.iter_content.return_value = [json.dumps(data).encode()]
        session.post.return_value = response
        return Tavily(replace(cfg(), tavily_api_key='tavily-secret'), session), session

    def test_search_parameters_and_usage_and_trimming(self):
        client, session = self.make({'request_id': 'search-1', 'usage': {'credits': 1}, 'results': [
            {'url': 'https://python.org/', 'content': 'x' * 5000}]})
        observed = []
        result = client.search({'query': 'Python', 'include_domains': ['python.org'], 'time_range': 'week'}, observed.append)
        body = session.post.call_args.kwargs['json']
        self.assertEqual(body['include_domains_mode'], 'prefer')
        self.assertFalse(body['include_answer'])
        self.assertFalse(body['auto_parameters'])
        self.assertEqual(body['search_depth'], 'basic')
        self.assertEqual(len(result['results'][0]['content']), 1500)
        self.assertEqual(observed[0]['cost_unit'], 'TAVILY_CREDIT')
        self.assertEqual(observed[0]['cost'], 1)
        self.assertFalse(session.post.call_args.kwargs['allow_redirects'])

    def test_extract_partial_failure_and_unknown_urls(self):
        client, _ = self.make({'results': [{'url': 'https://python.org/', 'raw_content': 'good'},
                                         {'url': 'https://other.example/', 'raw_content': 'ignore'}],
                              'failed_results': [{'url': 'https://bad.example/'}]})
        result = client.extract(['https://python.org/'])
        self.assertEqual(len(result['results']), 1)
        self.assertEqual(result['failed_count'], 1)

    def test_http_errors_sanitized_and_observed(self):
        for code in (401, 429, 432, 500, 302):
            client, _ = self.make({}, code)
            observed = []
            with self.assertRaisesRegex(AIError, 'tavily_' + str(code)):
                client.search({'query': 'test'}, observed.append)
            self.assertEqual(observed[0]['status'], 'error')

    def test_timeout_bad_json_and_oversize(self):
        client, session = self.make({})
        session.post.side_effect = requests.Timeout('private secret')
        with self.assertRaisesRegex(AIError, '^tavily_network$'):
            client.search({'query': 'test'})
        client, _ = self.make({})
        with self.assertRaisesRegex(AIError, 'tavily_invalid_response'):
            client.search({'query': 'test'})
        client, session = self.make({})
        session.post.return_value.iter_content.return_value = [b'x' * 2_000_001]
        with self.assertRaisesRegex(AIError, 'tavily_response_size'):
            client.search({'query': 'test'})

    def test_private_urls_rejected(self):
        for url in ('http://127.0.0.1/', 'http://169.254.169.254/', 'http://localhost/',
                    'https://user:pass@python.org/', 'file:///tmp/a', 'https://host.internal/'):
            self.assertFalse(public_url(url))
