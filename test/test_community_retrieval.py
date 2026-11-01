import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from contracts.investigation import InvestigationDecision
from inspectbeforebuy_api.community_sources import CommunitySources, note_id
from inspectbeforebuy_api.investigator import assess
from inspectbeforebuy_api.research_sources import SourceBackend, SourceError, source_card
from scripts.xhs_read_bridge import Bridge
from test import test_investigator as fixtures
from test.test_investigator import check, proposal


URL = 'https://www.xiaohongshu.com/explore/note123?xsec_token=fixture'


class CommunityTests(unittest.TestCase):
    def test_search_login_failure_is_cooled_down_without_disabling_note_reads(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            gate = Path(directory) / 'gate.json'
            gate.write_text(json.dumps({'passed': True, 'scope': 'search_note_loaded_comments'}))
            bridge = Bridge(Path('/fixture/agent-reach'), 'x' * 32, gate)
            failed = {'ok': False, 'error': {'code': 'NEED_LOGIN'}}
            successful = {'ok': True, 'items': [{'text': 'A note body'}]}
            with patch('scripts.xhs_read_bridge.subprocess.run', side_effect=[
                    SimpleNamespace(stdout=json.dumps(failed).encode()), SimpleNamespace(stdout=json.dumps(successful).encode())]) as run:
                self.assertFalse(bridge.execute('search', {'value': 'used camera'})['ok'])
                cached = bridge.execute('search', {'value': 'another camera'})
                self.assertTrue(cached['meta']['cached_unavailable'])
                self.assertTrue(bridge.execute('read', {'value': URL})['ok'])
                self.assertEqual(run.call_count, 2)

    def client(self, result, calls=None):
        def handle(request):
            if calls is not None:
                calls.append(request)
            self.assertEqual(request.url.host, '127.0.0.1')
            self.assertEqual(request.headers['authorization'], 'Bearer fixture-token')
            return httpx.Response(200, json=result)
        return CommunitySources({'XHS_RETRIEVAL_ENABLED': '1', 'XHS_BRIDGE_URL': 'http://127.0.0.1:18861',
            'XHS_BRIDGE_TOKEN': 'fixture-token'}, httpx.MockTransport(handle))

    def test_body_and_comments_are_anecdotes_with_distinct_scope(self):
        for action in ('read', 'comments'):
            client = self.client({'ok': True, 'channel': 'xiaohongshu', 'action': action, 'items': [
                {'url': URL, 'title': 'Community note', 'text': 'Useful camera experience', 'raw': {'is_reply': False}}]})
            source = client.call(action, URL)['sources'][0]
            self.assertEqual(source['kind'], 'reference')
            self.assertEqual(source['evidence_scope'], 'community_anecdote')
            self.assertFalse(source['is_unit_evidence'])
            self.assertEqual(source['note_id'], 'note123')
            self.assertNotIn('xsec_token', source['url'])
            if action == 'comments':
                self.assertFalse(source['exhaustive'])
                self.assertIn('Comment:', source['text'])

    def test_note_identity_mismatch_and_missing_body_are_not_success(self):
        for item in ({'url': URL.replace('note123', 'other'), 'text': 'body'}, {'url': URL, 'title': 'title only'}):
            client = self.client({'ok': True, 'channel': 'xiaohongshu', 'action': 'read', 'items': [item]})
            with self.assertRaises(SourceError):
                client.call('read', URL)

    def test_empty_loaded_comments_do_not_claim_no_comments_exist(self):
        result = self.client({'ok': True, 'channel': 'xiaohongshu', 'action': 'comments', 'items': []}).call('comments', URL)
        self.assertTrue(result['empty_loaded_comments'])
        self.assertFalse(result['exhaustive'])
        self.assertEqual(result['sources'], [])

    def test_login_failure_and_invalid_channel_are_not_empty_success(self):
        for data in ({'ok': False, 'error': {'code': 'NEED_LOGIN'}}, {'ok': True, 'channel': 'other', 'action': 'read', 'items': []}):
            with self.assertRaises(SourceError):
                self.client(data).call('read', URL)

    def test_disabled_and_foreign_bridge_reject_before_credentials_leave(self):
        for env in ({}, {'XHS_RETRIEVAL_ENABLED': '1', 'XHS_BRIDGE_TOKEN': 'secret', 'XHS_BRIDGE_URL': 'https://external.test'}):
            with self.assertRaises(SourceError):
                CommunitySources(env)
        for action, value in [('publish', URL), ('comment', URL), ('read', 'https://evil.test/explore/note123'), ('search', '--help')]:
            with self.assertRaises(SourceError):
                self.client({}).call(action, value)

    def test_read_source_routes_notes_only_when_gate_is_configured(self):
        backend = SourceBackend()
        backend.env['XHS_RETRIEVAL_ENABLED'] = '0'
        with self.assertRaisesRegex(SourceError, 'disabled'):
            backend.read_source(URL)
        self.assertTrue(backend.capabilities()['search_community'])
        self.assertFalse(backend.capabilities()['read_comments'])

    def test_bridge_rejects_write_actions_and_unpassed_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            gate = Path(directory) / 'gate.json'
            gate.write_text(json.dumps({'passed': False, 'scope': 'search_note_loaded_comments'}))
            bridge = Bridge(Path('/fixture/agent-reach'), 'x' * 32, gate)
            with patch('scripts.xhs_read_bridge.subprocess.run') as run:
                with self.assertRaises(ValueError):
                    bridge.execute('search', {'value': 'camera'})
                gate.write_text(json.dumps({'passed': True, 'scope': 'search_note_loaded_comments'}))
                for action in ('post', 'publish', 'reply', 'like', 'login'):
                    with self.assertRaises(ValueError):
                        bridge.execute(action, {'value': URL})
                run.assert_not_called()


class CommunityFactBoundaryTests(unittest.TestCase):
    setUp = fixtures.InvestigatorTests.setUp
    tearDown = fixtures.InvestigatorTests.tearDown
    create = fixtures.InvestigatorTests.create
    current = fixtures.InvestigatorTests.current

    def test_community_claim_cannot_contaminate_verified_unit_evidence(self):
        self.create()
        record = self.current()
        text = 'The actual unit records only 5 minutes.'
        card = source_card(URL, text, origin='xiaohongshu_community')
        card['evidence_scope'] = 'community_anecdote'
        record['sources'][card['source_id']] = card
        self.engine.apply(record, InvestigationDecision.model_validate(proposal(checks=[check()], assertions=[{
            'attribute': 'recording_minutes', 'source_id': card['source_id'], 'quote': text, 'value': 5,
            'support': 'SUPPORTED', 'unit': 'offered', 'time': 'current', 'certainty': 'asserted'}])))
        self.assertEqual(record['assertions'], [])
        self.assertEqual(assess(record)['suitability'], 'SUITABLE')
