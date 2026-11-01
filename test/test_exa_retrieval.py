import copy
import json
import unittest
from unittest.mock import patch

import httpx

from inspectbeforebuy_api.exa_search import ExaError, ExaSearch
from inspectbeforebuy_api.research_sources import SourceBackend, SourceError
from test import test_investigator as fixtures
from test.test_investigator import ScriptModel, payload, proposal


class ExaTests(unittest.TestCase):
    def test_hybrid_search_falls_back_without_disabling_xhs_reads_or_forwarding_session(self):
        public = self.transport({'structuredContent': {'results': [{'url': 'https://forum.test/topic', 'title': 'Owners'}]}})
        calls = []
        def route(request):
            calls.append(request.url.host)
            if request.url.host == '127.0.0.1':
                return httpx.Response(200, json={'ok': False, 'error': {'code': 'NEED_LOGIN'}})
            return public.handle_request(request)
        backend = SourceBackend(transport=httpx.MockTransport(route))
        backend.env.update(WEB_SEARCH_PROVIDER='exa', COMMUNITY_SEARCH_PROVIDER='hybrid', XHS_RETRIEVAL_ENABLED='1',
            XHS_BRIDGE_URL='http://127.0.0.1:18861', XHS_BRIDGE_TOKEN='operator-private-token')
        result = backend.search_community('used camera checks')
        self.assertTrue(result['candidates'])
        self.assertFalse(result['upstream_unavailable']['buyer_login_required'])
        self.assertFalse(result['upstream_unavailable']['login_expiry_confirmed'])
        self.assertTrue(backend.capabilities()['read_xiaohongshu'])
        self.assertTrue(backend.capabilities()['read_comments'])
        self.assertEqual(calls.count('127.0.0.1'), 1)

    def test_public_community_needs_no_account_and_filters_login_gated_notes(self):
        backend = SourceBackend(transport=self.transport({'structuredContent': {'results': [
            {'url': 'https://public-forum.test/discussion', 'title': 'Owner report'},
            {'url': 'https://www.xiaohongshu.com/explore/private', 'title': 'Login required'}]}}))
        backend.env.update(WEB_SEARCH_PROVIDER='exa', COMMUNITY_SEARCH_PROVIDER='public_web', XHS_RETRIEVAL_ENABLED='0')
        result = backend.search_community('camera owner experiences')
        self.assertEqual(len(result['candidates']), 1)
        self.assertEqual(result['candidates'][0]['evidence_scope'], 'community_anecdote')
        self.assertFalse(backend.capabilities()['read_comments'])

    def transport(self, result, *, sse=False):
        def handle(request):
            self.assertEqual(str(request.url), 'https://mcp.exa.ai/mcp')
            for secret in ('authorization', 'cookie', 'x-api-key', 'x-subscription-token'):
                self.assertNotIn(secret, request.headers)
            body = json.loads(request.content)
            if body['method'] == 'initialize':
                return httpx.Response(200, headers={'mcp-session-id': 'fixture-session'}, json={
                    'jsonrpc': '2.0', 'id': body['id'], 'result': {'protocolVersion': '2025-03-26'}})
            self.assertEqual(request.headers['mcp-session-id'], 'fixture-session')
            if body['method'] == 'notifications/initialized':
                return httpx.Response(202)
            self.assertEqual(body['params']['name'], 'web_search_exa')
            self.assertIn('objective', body['params']['arguments'])
            self.assertEqual(body['params']['arguments']['numResults'], 5)
            value = {'jsonrpc': '2.0', 'id': body['id'], 'result': result}
            if sse:
                return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                    text=': heartbeat\n\nevent: message\ndata: ' + json.dumps(value) + '\n\n')
            return httpx.Response(200, json=value)
        return httpx.MockTransport(handle)

    def test_keyless_search_parses_actual_text_format_and_keeps_highlights_unverified(self):
        result = {'content': [{'type': 'text', 'text': 'Title: Official manual\nURL: https://support.apple.com/manual\nPublished: N/A\nHighlights:\nBattery health guidance.'}]}
        backend = SourceBackend(transport=self.transport(result, sse=True))
        backend.env.update(WEB_SEARCH_PROVIDER='exa', BRAVE_SEARCH_API_KEY='must-not-send', EXA_API_KEY='must-not-send')
        output = backend.search_web('battery health manual')
        self.assertEqual(output['provider'], 'exa_mcp_keyless')
        self.assertEqual(output['candidates'][0]['snippet'], 'Battery health guidance.')
        self.assertFalse(output['candidates'][0]['is_evidence'])
        self.assertIn('raw_base64', output)
        self.assertEqual(output['receipt']['auth'], 'none')

    def test_structured_results_are_bounded_deduplicated_and_filter_unsafe_urls(self):
        urls = ['http://plain.test', 'https://user:pass@public.test', 'https://127.0.0.1/a',
            'https://[::1]/a', 'https://localhost/x', 'https://device.local/a', 'https://public.test/a#x',
            'https://public.test:8443/a', *['https://official.test/' + str(i) for i in range(8)]]
        data = {'structuredContent': {'results': [{'url': u, 'title': 'Manual', 'highlights': ['A', 'B']} for u in urls + urls]}}
        result = ExaSearch(transport=self.transport(data)).search('camera manual')
        self.assertEqual(len(result['candidates']), 5)
        self.assertTrue(all(r['url'].startswith('https://official.test/') for r in result['candidates']))
        self.assertEqual(result['candidates'][0]['snippet'], 'A\nB')

    def test_rate_limit_is_explicit_and_never_retried(self):
        requests = []
        def limited(request):
            requests.append(request)
            return httpx.Response(429, headers={'retry-after': '30'})
        backend = SourceBackend(transport=httpx.MockTransport(limited))
        backend.env['WEB_SEARCH_PROVIDER'] = 'exa'
        with self.assertRaisesRegex(SourceError, 'rate_limited') as error:
            backend.search_web('camera manual')
        self.assertEqual(error.exception.retry_after, 30)
        self.assertEqual(len(requests), 1)

    def test_malformed_error_and_changed_formats_are_not_empty_success(self):
        for result in ({'isError': True}, {'content': [{'type': 'text', 'text': 'changed response format'}]},
                {'structuredContent': []}, {'content': 'not an array'}):
            with self.subTest(result=result), self.assertRaises(ExaError):
                ExaSearch(transport=self.transport(result)).search('camera manual')

    def test_empty_results_are_explicitly_empty(self):
        for result in ({'content': []}, {'content': [{'type': 'text', 'text': 'No results found'}]}):
            self.assertEqual(ExaSearch(transport=self.transport(result)).search('camera manual')['candidates'], [])

    def test_timeout_and_oversized_response_stop_without_retry(self):
        for transport, code in [(httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ReadTimeout('fixture'))), 'timeout'),
                (httpx.MockTransport(lambda r: httpx.Response(200, content=b'x' * (2 * 1024 * 1024 + 1))), 'size_limit')]:
            with self.subTest(code=code), self.assertRaisesRegex(ExaError, code):
                ExaSearch(transport=transport).search('camera manual')

    def test_default_is_free_exa_and_legacy_provider_is_explicit(self):
        with patch('inspectbeforebuy_api.research_sources.runtime_env', return_value={}):
            self.assertTrue(SourceBackend().capabilities()['search_web'])
            self.assertEqual(SourceBackend().capabilities()['web_search_provider'], 'exa')
        backend = SourceBackend()
        backend.env.update(WEB_SEARCH_PROVIDER='disabled', BRAVE_SEARCH_API_KEY='key')
        self.assertFalse(backend.capabilities()['search_web'])
        with self.assertRaisesRegex(SourceError, 'disabled'):
            backend.search_web('camera manual')


class RetrievalWorkflowTests(unittest.TestCase):
    setUp = fixtures.InvestigatorTests.setUp
    tearDown = fixtures.InvestigatorTests.tearDown
    create = fixtures.InvestigatorTests.create
    current = fixtures.InvestigatorTests.current

    def test_next_model_turn_sees_search_links_then_read_source_and_restart_is_idle(self):
        calls = []
        def handle(request):
            calls.append(request)
            if request.method == 'GET':
                return httpx.Response(200, headers={'content-type': 'text/plain'}, text='Official model-z manual. General recording guidance; not a measurement of this unit.')
            body = json.loads(request.content)
            if body['method'] == 'initialize':
                result = {'protocolVersion': '2025-03-26'}
            elif body['method'] == 'notifications/initialized':
                return httpx.Response(202)
            else:
                result = {'content': [{'type': 'text', 'text': 'Title: Manual\nURL: https://official.test/manual\nHighlights:\nUse unit-specific evidence.'}]}
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': body['id'], 'result': result})
        self.engine.sources = SourceBackend(transport=httpx.MockTransport(handle), resolver=lambda *a, **k: [(None, None, None, None, ('8.8.8.8', 443))])
        self.engine.sources.env['WEB_SEARCH_PROVIDER'] = 'exa'
        def read(messages):
            state = json.loads(messages[-1]['content'])
            candidate = state['web_retrieval'][-1]['candidates'][0]
            self.assertFalse(candidate['is_evidence'])
            self.assertEqual(state['sources'], {})
            return proposal(actions=[{'tool': 'read_source', 'params': {'url': candidate['url']}}], disposition='CONTINUE')
        def wait(messages):
            state = json.loads(messages[-1]['content'])
            self.assertIn('Official model-z manual', next(iter(state['sources'].values()))['text'])
            return proposal(disposition='WAIT')
        self.engine.model = ScriptModel([proposal(actions=[{'tool': 'search_web', 'params': {'query': 'model-z manual'}}], disposition='CONTINUE'), read, wait])
        self.create()
        self.engine.run_once()
        current = self.current()
        self.assertIsNone(current['last_error'])
        self.assertEqual(len(self.engine.model.calls), 3)
        self.assertEqual(len(calls), 4)
        receipt = current['web_retrieval'][0]['receipt']
        self.assertIn('raw_artifact_sha256', receipt)
        self.assertNotIn('raw_base64', current['web_retrieval'][0])
        self.assertNotEqual(current['result']['suitability'], 'SUITABLE')
        trace = self.engine.repo.trace(current['case_id'])
        self.assertFalse(self.engine.run_once())
        self.assertEqual(self.engine.repo.trace(current['case_id']), trace)

    def test_private_query_is_rejected_before_network(self):
        self.engine.sources = SourceBackend(transport=httpx.MockTransport(lambda r: self.fail('private query reached network')))
        self.engine.model = ScriptModel([proposal(actions=[{'tool': 'search_web', 'params': {'query': 'Buyer email person@example.test'}}], disposition='CONTINUE')])
        self.create()
        self.engine.run_once()
        self.assertIn('private_query', self.current()['last_error'])

    def test_provider_change_does_not_replay_cached_unavailability(self):
        calls = []
        def handle(request):
            calls.append(request)
            body = json.loads(request.content)
            if body['method'] == 'notifications/initialized':
                return httpx.Response(202)
            result = {'protocolVersion': '2025-03-26'} if body['method'] == 'initialize' else {
                'structuredContent': {'results': [{'url': 'https://official.test/manual', 'title': 'Manual'}]}}
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': body['id'], 'result': result})
        backend = SourceBackend(transport=httpx.MockTransport(handle))
        backend.env['WEB_SEARCH_PROVIDER'] = 'disabled'
        self.engine.sources = backend
        decision = proposal(actions=[{'tool': 'search_web', 'params': {'query': 'model-z manual'}}], disposition='WAIT')
        self.engine.model = ScriptModel([decision, decision])
        self.create()
        self.engine.run_once()
        before = self.current()
        self.assertEqual(calls, [])
        self.assertFalse(before['web_retrieval'][-1]['available'])
        backend.env['WEB_SEARCH_PROVIDER'] = 'exa'
        self.engine.repo.resume(before['case_id'], before['revision'], 'provider-now-ready')
        self.engine.run_once()
        self.assertEqual(len(calls), 3)
        self.assertTrue(self.current()['web_retrieval'][-1]['candidates'])
        self.assertEqual(self.current()['counters']['search_requests'], 2)
