import copy
import json
import time
import unittest
from unittest.mock import patch

import httpx

from inspectbeforebuy_api.investigation_messaging import InvestigationMessages
from inspectbeforebuy_api.messaging import EbayMessageClient, MessageError
from inspectbeforebuy_api.tracking_store import now
from test import test_investigator as fixtures
from test.test_investigator import ScriptModel, check, payload, proposal, reviewed


class InvestigationMessageTests(unittest.TestCase):
    create = fixtures.InvestigatorTests.create
    current = fixtures.InvestigatorTests.current

    def setUp(self):
        fixtures.InvestigatorTests.setUp(self)
        self.live_env = patch.dict('os.environ', {'IBB_INVESTIGATOR_LIVE_MESSAGES': '1'})
        self.live_env.start()
        self.clock = time.time()
        self.calls, self.outgoing, self.replies = [], {}, []
        self.loop = self.app.state.purchase_agent.investigation_messages
        self.loop.clock = lambda: self.clock
        self.loop.client_factory = lambda *_: EbayMessageClient(lambda: 'fixture-token', transport=httpx.MockTransport(self.handle))

    def tearDown(self):
        self.live_env.stop()
        fixtures.InvestigatorTests.tearDown(self)

    def handle(self, request):
        self.calls.append(request)
        if request.method == 'POST':
            self.outgoing.update(json.loads(request.content))
            return httpx.Response(200, json={'messageId': 'sent-1', 'messageBody': self.outgoing['messageText']})
        if request.url.path.endswith('/conversation'):
            self.assertEqual(request.url.params['reference_id'], '123456789012')
            self.assertEqual(request.url.params['other_party_username'], 'fixture-seller')
            return httpx.Response(200, json={'conversations': [{'conversationId': 'conversation-1',
                'referenceId': '123456789012', 'conversationType': 'FROM_MEMBERS'}]})
        return httpx.Response(200, json={'messages': [{'messageId': 'sent-1', 'messageBody': self.outgoing.get('messageText', ''),
            'senderUsername': 'fixture-buyer', 'recipientUsername': 'fixture-seller'}, *self.replies]})

    def prepare(self):
        def question(messages):
            state = json.loads(messages[-1]['content'])
            ids = list(state['checks'])
            return proposal(actions=[{'tool': 'prepare_seller_question', 'params': {'check_ids': ids,
                'question': 'Could you confirm continuous recording time on the current unit?'}}], disposition='WAIT')
        def answer(messages):
            state = json.loads(messages[-1]['content'])
            evidence = next(e for e in state['evidence'] if e['evidence_id'].startswith('ebay_'))
            return proposal(assertions=[{'attribute': 'recording_minutes', 'source_id': evidence['evidence_id'],
                'quote': evidence['text'], 'value': 45, 'support': 'SUPPORTED', 'unit': 'offered',
                'time': 'current', 'certainty': 'asserted'}])
        self.engine.model = ScriptModel([proposal(checks=[{**check(), 'evidence_kind': 'seller_statement'}], disposition='CONTINUE'),
            question, answer, reviewed()])
        data = payload()
        data['is_simulated'] = False
        data['intent']['requirements'][0]['evidence_kind'] = 'seller_statement'
        data['evidence'] = []
        self.create(data)
        self.engine.run_once()
        record = self.current()
        record['ebay_source'] = {'legacy_item_id': '123456789012', 'environment': 'production', 'seller': 'fixture-seller',
            'item_id': 'v1|123456789012|0', 'canonical_url': 'https://www.ebay.com/itm/123456789012', 'sha256': 'fixture'}
        with self.app.state.store.connect() as db:
            self.engine.repo._write(db, record)
        self.task = record['pending_tasks'][0]
        with patch.object(self.loop.auth, 'verify', return_value={'buyer': 'fixture-buyer'}):
            self.loop.enable(record['case_id'], record['revision'], self.task['task_id'], True)

    def test_full_http_fixture_send_receive_reassess_and_record_purchase(self):
        self.prepare()
        self.loop.run_once()
        self.assertEqual(self.outgoing['messageText'], self.task['text'])
        self.assertEqual(self.loop.status(self.record['case_id'])['outbox'][0]['status'], 'APPLIED')
        self.replies = [{'messageId': 'reply-1', 'messageBody': 'The current offered unit records for 45 minutes.',
            'senderUsername': 'fixture-seller', 'recipientUsername': 'fixture-buyer', 'createdDate': now()}]
        self.clock += 1000
        self.loop.run_once()
        self.assertFalse(self.current()['result_fresh'])
        self.engine.run_once()
        self.assertEqual(self.current()['result']['suitability'], 'SUITABLE')
        count = len(self.engine.model.calls)
        self.clock += 1000
        self.loop.run_once()
        self.assertEqual(len(self.engine.model.calls), count)
        self.assertFalse(self.engine.run_once())
        self.assertEqual(sum(c.method == 'POST' for c in self.calls), 1)
        result = self.client.post('/investigations/' + self.record['case_id'] + '/decision',
            json={'expected_revision': self.current()['revision'], 'decision': 'purchased'})
        self.assertEqual(result.status_code, 200, result.text)
        self.clock += 1000
        self.loop.run_once()
        self.assertEqual(self.loop.status(self.record['case_id'])['status'], 'CLOSED')

    def test_changed_draft_does_not_inherit_previous_body_approval(self):
        self.prepare()
        record = self.current()
        record['pending_tasks'][0]['text'] = 'A revised question that has not been approved.'
        with self.app.state.store.connect() as db:
            self.engine.repo._write(db, record)
        self.loop.run_once()
        self.assertFalse(any(request.method == 'POST' for request in self.calls))
        self.assertEqual(self.loop.status(record['case_id'])['status'], 'BLOCKED')
        self.assertEqual(self.loop.status(record['case_id'])['last_error'], 'approved_question_invalidated')

    def test_known_receipt_survives_conversation_failure_without_another_post(self):
        self.prepare()
        with patch.object(EbayMessageClient, 'conversations', side_effect=MessageError('conversation_binding_unresolved')):
            self.loop.run_once()
        self.assertEqual(self.loop.status(self.record['case_id'])['outbox'][0]['status'], 'SENT')
        self.clock += 1000
        self.loop.run_once()
        self.assertEqual(self.loop.status(self.record['case_id'])['outbox'][0]['status'], 'APPLIED')
        self.assertEqual(sum(c.method == 'POST' for c in self.calls), 1)

    def test_unknown_send_is_blocked_across_restart(self):
        self.prepare()
        with patch.object(EbayMessageClient, 'send', side_effect=MessageError('message_outcome_unknown')) as send:
            self.loop.run_once()
            self.clock += 1000
            self.loop.run_once()
            self.assertEqual(send.call_count, 1)
        self.assertEqual(self.loop.status(self.record['case_id'])['status'], 'BLOCKED')
        restarted = InvestigationMessages(self.engine.repo, clock=lambda: self.clock + 1000)
        self.assertFalse(restarted.run_once())

    def test_party_and_timestamp_checks_do_not_accept_unrelated_or_old_messages(self):
        self.prepare()
        self.loop.run_once()
        session = self.loop.status(self.record['case_id'])
        client = self.loop.client_factory(None, None)
        with self.assertRaisesRegex(MessageError, 'party_mismatch'):
            self.loop.receive(self.record['case_id'], session, client, {'senderUsername': 'other-seller', 'recipientUsername': 'fixture-buyer'})
        self.loop.receive(self.record['case_id'], session, client, {'messageId': 'old', 'messageBody': 'Old evidence',
            'senderUsername': 'fixture-seller', 'recipientUsername': 'fixture-buyer', 'createdDate': '2020-01-01T00:00:00Z'})
        self.assertEqual(self.current()['evidence'], [])

    def test_production_send_flag_is_required(self):
        self.create()
        with patch.dict('os.environ', {'IBB_INVESTIGATOR_LIVE_MESSAGES': '0'}), self.assertRaisesRegex(ValueError, 'not_enabled'):
            self.loop.enable(self.record['case_id'], 1, 'anything', True)
