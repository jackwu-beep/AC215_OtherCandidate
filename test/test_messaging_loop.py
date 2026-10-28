import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from inspectbeforebuy_api.agent.worker import Worker
from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.messaging import EbayMessageClient, MessageError, MockMessageClient


class MessagingLoopTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict('os.environ', {'LLM_PROVIDER': 'offline', 'LLM_AUTH_MODE': 'api_key',
            'VISION_URL': 'http://127.0.0.1:9', 'IBB_DATABASE_URL': '', 'IBB_GCS_BUCKET': ''})
        self.env.start()
        self.directory = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.directory.name), 'http://127.0.0.1:9', 'http://127.0.0.1:9', agent_background=False)
        self.api = TestClient(self.app)
        self.api.__enter__()
        self.worker = self.app.state.purchase_agent
        self.worker.messaging.poll_seconds = 0

    def tearDown(self):
        self.api.__exit__(None, None, None)
        self.directory.cleanup()
        self.env.stop()

    def create(self, scenario):
        response = self.api.post('/messaging/demos', json={'scenario': scenario, 'event_id': uuid4().hex})
        self.assertEqual(response.status_code, 201, response.text)
        self.tracker_id = response.json()['tracker']['tracker_id']
        return self.tracker_id

    def run_state(self):
        return self.api.get('/agent/trackers/' + self.tracker_id).json()

    def record(self):
        return self.app.state.store.get(self.tracker_id)

    def drain(self, count=20):
        for _ in range(count):
            self.worker.run_once()

    def review(self):
        run = self.run_state()
        task = next(t for t in run['pending_tasks'] if t['kind'] == 'screen_review')
        response = self.api.post('/agent/runs/' + run['run_id'] + '/human-response', json={
            'event_id': uuid4().hex, 'expected_revision': self.record()['revision'], 'task_id': task['task_id'], 'choice': 'no_crack'})
        self.assertEqual(response.status_code, 202, response.text)

    def test_three_autonomous_paths_use_saved_messages_ocr_and_only_required_buyer_steps(self):
        for scenario in ('purchase', 'decline', 'conflict'):
            with self.subTest(scenario=scenario):
                self.create(scenario)
                self.drain()
                if scenario != 'decline':
                    self.assertNotEqual(self.run_state()['current_result']['suitability'], 'SUITABLE')
                    self.review()
                    self.drain()
                run = self.run_state()
                self.assertEqual(run['current_result']['suitability'], 'UNSUITABLE' if scenario == 'decline' else 'SUITABLE')
                self.assertEqual(run['model_calls'], 0)
                record = self.record()
                self.assertEqual(len(record['replies']), 2 if scenario == 'conflict' else 1)
                self.assertTrue(all(r['transport'] == 'mocked_message_api' for r in record['replies']))
                self.assertTrue(any(o['method'].startswith('tesseract') for o in record['observations']))
                outcome = 'declined' if scenario == 'decline' else 'purchased'
                response = self.api.post('/agent/runs/' + run['run_id'] + '/decision', json={
                    'event_id': uuid4().hex, 'expected_revision': run['revision'], 'decision': outcome})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['lifecycle'], outcome.upper())
                self.drain(3)
                self.assertEqual(self.worker.messaging.status(self.tracker_id)['status'], 'CLOSED')

    def test_receive_and_get_are_idempotent_and_waits_do_not_call_the_model(self):
        self.create('purchase')
        self.drain()
        before = copy.deepcopy(self.record())
        run = self.run_state()
        for _ in range(5):
            self.api.get('/agent/trackers')
            self.api.get('/messaging/trackers/' + self.tracker_id)
            self.api.get('/agent/budget')
        self.drain()
        self.assertEqual(self.record(), before)
        self.assertEqual(self.run_state()['model_calls'], 0)
        self.assertEqual(self.run_state()['current_result']['result_id'], run['current_result']['result_id'])
        with self.app.state.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messaging_mock_provider').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messaging_inbox').fetchone()[0], 1)

    def test_buyer_scope_check_requires_and_uses_one_imported_listing(self):
        self.create('decline')
        auth = self.app.state.messaging.auth
        with patch.object(auth, 'verify', return_value={'buyer': 'fixture-buyer'}) as verify:
            self.assertEqual(self.api.post('/messaging/buyer/verify').status_code, 422)
            self.assertEqual(self.api.post('/messaging/buyer/verify', json={'tracker_id': self.tracker_id}).status_code, 422)
            verify.assert_not_called()
            record = self.record()
            self.app.state.store.update(self.tracker_id, 'verification-real-source', record['revision'], {'action': 'fixture'},
                lambda r: {**r, 'is_simulated': False, 'ebay_source': {'legacy_item_id': '123456789012', 'environment': 'production'}})
            response = self.api.post('/messaging/buyer/verify', json={'tracker_id': self.tracker_id})
            self.assertEqual(response.status_code, 200)
            verify.assert_called_once_with(reference_id='123456789012', other_party_username=record['seller'])

    def test_restart_after_provider_receipt_before_local_commit_does_not_resend(self):
        self.create('purchase')
        self.worker.run_once()
        with patch('inspectbeforebuy_api.messaging.mark_sent', side_effect=ValueError('crash_before_local_commit')):
            self.worker.run_once()
        with self.app.state.store.connect() as db:
            self.assertEqual(db.execute('SELECT status FROM messaging_outbox').fetchone()[0], 'SENT')
        self.worker = Worker(self.app.state.store)
        self.worker.messaging.poll_seconds = 0
        self.drain()
        with self.app.state.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messaging_mock_provider').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT status FROM messaging_outbox').fetchone()[0], 'APPLIED')
        self.assertEqual(len(self.record()['replies']), 1)

    def test_unknown_send_is_not_automatically_retried(self):
        self.create('purchase')
        self.worker.run_once()
        with patch.object(MockMessageClient, 'send', side_effect=MessageError('message_outcome_unknown')) as send:
            self.drain(4)
            self.assertEqual(send.call_count, 1)
        self.assertEqual(self.worker.messaging.status(self.tracker_id)['status'], 'BLOCKED')
        self.assertFalse(any(r['sent_at'] for r in self.record()['requests']))

    def test_crash_during_dispatch_is_not_resent_after_restart(self):
        self.create('purchase')
        self.worker.run_once()
        with patch.object(MockMessageClient, 'send', side_effect=SystemExit('process stopped after network dispatch')):
            with self.assertRaises(SystemExit):
                self.worker.messaging.run_once()
        self.worker = Worker(self.app.state.store)
        self.worker.messaging.poll_seconds = 0
        with patch.object(MockMessageClient, 'send') as send:
            self.drain(4)
            send.assert_not_called()
        self.assertEqual(self.worker.messaging.status(self.tracker_id)['status'], 'BLOCKED')

    def test_read_status_changes_do_not_reapply_a_reply(self):
        self.create('purchase')
        self.drain()
        before = self.record()
        session = self.worker.messaging.status(self.tracker_id)
        client = MockMessageClient(self.app.state.store, self.tracker_id, 'purchase')
        message = copy.deepcopy(client.rows()[0]['reply'])
        message['readStatus'] = 'READ'
        self.worker.messaging._receive(before, session, client, message)
        self.assertEqual(self.record(), before)

    def test_live_send_allowance_keeps_polling_but_requires_fresh_approval_for_another_question(self):
        self.create('conflict')
        store = self.app.state.store
        record = self.record()
        store.update(self.tracker_id, 'bounded-real-source', record['revision'], {'action': 'fixture'},
            lambda r: {**r, 'is_simulated': False, 'ebay_source': {'legacy_item_id': '123456789012', 'environment': 'production'}})
        with store.connect() as db:
            db.execute('DELETE FROM messaging_sessions WHERE id=?', (self.tracker_id,))
        self.worker.run_once()
        loop = self.worker.messaging
        loop.client_factory = lambda *_: MockMessageClient(store, self.tracker_id, 'conflict')
        with patch.object(loop.auth, 'verify', return_value={'buyer': 'mock-buyer'}):
            loop.enable_live(self.tracker_id, self.record()['revision'], True, 1)
            with patch.object(MockMessageClient, 'conversations', side_effect=MessageError('conversation_binding_unresolved')):
                loop.run_once()
            with store.connect() as db:
                self.assertEqual(db.execute('SELECT status FROM messaging_outbox').fetchone()[0], 'SENT')
            self.drain()
            state = loop.status(self.tracker_id)
            self.assertEqual(state['status'], 'ACTIVE')
            self.assertTrue(state['send_approval_required'])
            self.assertEqual(len(self.record()['replies']), 1)
            with store.connect() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM messaging_mock_provider').fetchone()[0], 1)
                old_payload = db.execute('SELECT payload FROM messaging_sessions WHERE id=?', (self.tracker_id,)).fetchone()[0]
                db.execute('UPDATE messaging_sessions SET owner=?,lease_until=? WHERE id=?', ('older-worker', 9999999999, self.tracker_id))
            first = loop.enable_live(self.tracker_id, self.record()['revision'], True, 1)
            duplicate = loop.enable_live(self.tracker_id, self.record()['revision'], True, 1)
            self.assertEqual(first['send_limit'], 2)
            self.assertEqual(duplicate['send_limit'], 2)
            with store.connect() as db:
                self.assertEqual(db.execute('UPDATE messaging_sessions SET payload=? WHERE id=? AND owner=?',
                    (old_payload, self.tracker_id, 'older-worker')).rowcount, 0)
            self.drain()
        self.assertEqual(len(self.record()['replies']), 2)
        with store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messaging_mock_provider').fetchone()[0], 2)
        self.assertEqual(self.run_state()['model_calls'], 0)

    def test_single_message_approval_cannot_send_a_different_draft_after_new_requirements(self):
        self.create('conflict')
        store = self.app.state.store
        record = self.record()
        store.update(self.tracker_id, 'draft-bound-source', record['revision'], {'action': 'fixture'},
            lambda r: {**r, 'is_simulated': False, 'ebay_source': {'legacy_item_id': '123456789012', 'environment': 'production'}})
        with store.connect() as db:
            db.execute('DELETE FROM messaging_sessions WHERE id=?', (self.tracker_id,))
        self.worker.run_once()
        loop = self.worker.messaging
        loop.client_factory = lambda *_: MockMessageClient(store, self.tracker_id, 'conflict')
        with patch.object(loop.auth, 'verify', return_value={'buyer': 'mock-buyer'}):
            approved = loop.enable_live(self.tracker_id, self.record()['revision'], True, 1)
        row = self.record()
        store.update(self.tracker_id, 'new-carrier-requirement', row['revision'], {'action': 'fixture'},
            lambda r: {**r, 'goals': {**r['goals'], 'carrier_unlocked': True}})
        with patch.object(MockMessageClient, 'send') as send:
            self.assertTrue(self.worker.run_once())
            self.assertTrue(loop.status(self.tracker_id)['send_approval_required'])
            send.assert_not_called()
        self.drain()
        self.assertNotEqual(self.record()['current_request_id'], approved['approved_request_id'])
        self.assertTrue(loop.status(self.tracker_id)['send_approval_required'])
        with store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messaging_mock_provider').fetchone()[0], 0)

    def test_live_wire_loop_writes_real_transport_provenance_with_zero_model_calls(self):
        import base64
        from inspectbeforebuy_api.messaging import demo_image
        from inspectbeforebuy_api.tracking_store import now
        self.create('decline')
        store = self.app.state.store
        record = self.record()
        store.update(self.tracker_id, 'wire-real-source', record['revision'], {'action': 'fixture'},
            lambda r: {**r, 'is_simulated': False, 'ebay_source': {'legacy_item_id': '123456789012', 'environment': 'production'}})
        with store.connect() as db:
            db.execute('DELETE FROM messaging_sessions WHERE id=?', (self.tracker_id,))
        self.worker.run_once()
        loop = self.worker.messaging
        with patch.object(loop.auth, 'verify', return_value={'buyer': 'wire-buyer'}):
            loop.enable_live(self.tracker_id, self.record()['revision'], True)
        calls, outgoing, reply_at = [], {}, now()
        def handle(request):
            calls.append(request)
            if request.url.host == 'i.ebayimg.com':
                self.assertNotIn('authorization', request.headers)
                return httpx.Response(200, content=base64.b64decode(demo_image('Maximum Capacity 87%')['data_base64']))
            self.assertEqual(request.url.host, 'api.ebay.com')
            if request.method == 'POST':
                outgoing.update(json.loads(request.content))
                return httpx.Response(200, json={'messageId': 'wire-sent', 'messageBody': outgoing['messageText']})
            if request.url.path.endswith('/conversation'):
                return httpx.Response(200, json={'conversations': [{'conversationId': 'wire-conversation',
                    'referenceId': '123456789012', 'conversationType': 'FROM_MEMBERS'}]})
            return httpx.Response(200, json={'messages': [
                {'messageId': 'old-reply', 'messageBody': 'Battery health 99%.', 'senderUsername': self.record()['seller'],
                    'recipientUsername': 'wire-buyer', 'createdDate': '2020-01-01T00:00:00Z'},
                {'messageId': 'wire-sent', 'messageBody': outgoing['messageText'], 'senderUsername': 'wire-buyer',
                    'recipientUsername': self.record()['seller']},
                {'messageId': 'wire-reply', 'messageBody': 'Battery health 87%.', 'senderUsername': self.record()['seller'],
                    'recipientUsername': 'wire-buyer', 'createdDate': reply_at, 'messageMedia': [
                        {'mediaType': 'IMAGE', 'mediaUrl': 'https://i.ebayimg.com/battery.png'}]}]})
        loop.client_factory = lambda *_: EbayMessageClient(lambda: 'fixture-user-token', transport=httpx.MockTransport(handle))
        draft = next(r for r in self.record()['requests'] if r['request_id'] == self.record()['current_request_id'])
        self.assertEqual(draft['message_style_version'], 'friendly-v1')
        self.assertIn("Hi! I'm interested", draft['text'])
        self.drain()
        self.assertEqual(outgoing['messageText'], draft['text'])
        self.assertNotEqual(outgoing['messageText'], draft['question_text'])
        self.assertEqual(sum(r.method == 'POST' for r in calls), 1)
        self.assertEqual(len(self.record()['replies']), 1)
        self.assertEqual(self.record()['replies'][0]['transport'], 'ebay_message_api')
        self.assertTrue(any('87%' in image.get('ocr_text', '') for image in self.record()['images']))
        self.assertTrue(all(image['association'] == 'unknown' for image in self.record()['images']))
        self.assertFalse(self.record()['is_simulated'])
        self.assertTrue(loop.status(self.tracker_id)['real_platform_send'])
        self.assertIsNone(loop.status(self.tracker_id)['last_error'])
        self.assertEqual(self.run_state()['current_result']['suitability'], 'UNSUITABLE')
        self.assertEqual(self.run_state()['model_calls'], 0)

    def test_known_send_receipt_survives_conversation_lookup_failure(self):
        self.create('purchase')
        self.worker.run_once()
        with patch.object(MockMessageClient, 'conversations', side_effect=MessageError('conversation_binding_unresolved')):
            self.worker.run_once()
        with self.app.state.store.connect() as db:
            row = db.execute('SELECT status,payload FROM messaging_outbox').fetchone()
            self.assertEqual(row[0], 'SENT')
            self.assertTrue(json.loads(row[1])['receipt']['messageId'])
        self.drain()
        with self.app.state.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messaging_mock_provider').fetchone()[0], 1)
        self.assertEqual(len(self.record()['replies']), 1)

    def test_restart_recovers_conversation_after_outbox_commit_before_session_checkpoint(self):
        self.create('purchase')
        self.worker.run_once()
        self.worker.run_once()
        with self.app.state.store.connect() as db:
            payload = json.loads(db.execute('SELECT payload FROM messaging_sessions').fetchone()[0])
            payload['conversation_id'] = None
            db.execute('UPDATE messaging_sessions SET payload=?', (json.dumps(payload),))
        self.worker = Worker(self.app.state.store)
        self.worker.messaging.poll_seconds = 0
        self.drain()
        self.assertEqual(len(self.record()['replies']), 1)
        with self.app.state.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messaging_mock_provider').fetchone()[0], 1)

    def test_foreign_sender_or_changed_message_id_cannot_mutate_evidence(self):
        self.create('purchase')
        self.drain()
        session = self.worker.messaging.status(self.tracker_id)
        client = MockMessageClient(self.app.state.store, self.tracker_id, 'purchase')
        message = copy.deepcopy(client.rows()[0]['reply'])
        before = self.record()
        message['senderUsername'] = 'someone-else'
        with self.assertRaisesRegex(MessageError, 'party_mismatch'):
            self.worker.messaging._receive(before, session, client, message)
        message['senderUsername'] = before['seller']
        message['messageBody'] = 'Battery health 1%.'
        with self.assertRaisesRegex(MessageError, 'content_changed'):
            self.worker.messaging._receive(before, session, client, message)
        self.assertEqual(self.record(), before)

    def test_lease_and_changed_variant_prevent_stale_dispatch(self):
        self.create('purchase')
        self.worker.run_once()
        with self.app.state.store.connect() as db:
            db.execute('UPDATE messaging_sessions SET lease_until=9999999999')
        self.assertFalse(self.worker.messaging.run_once())
        record = self.record()
        self.app.state.store.update(self.tracker_id, 'variant-change', record['revision'], {'action': 'test_variant_change'},
            lambda r: {**r, 'variant': 'another-unit'})
        with self.app.state.store.connect() as db:
            db.execute('UPDATE messaging_sessions SET lease_until=0')
        self.worker.messaging.run_once()
        self.assertEqual(self.worker.messaging.status(self.tracker_id)['status'], 'STALE')
        with self.app.state.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messaging_outbox').fetchone()[0], 0)

    def test_concurrent_messengers_dispatch_one_provider_message(self):
        from concurrent.futures import ThreadPoolExecutor
        self.create('purchase')
        self.worker.run_once()
        workers = [Worker(self.app.state.store) for _ in range(6)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda w: w.messaging.run_once(), workers))
        with self.app.state.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messaging_mock_provider').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT status FROM messaging_outbox').fetchone()[0], 'APPLIED')

    def test_backup_restore_preserves_messages_and_shared_budget_without_reset(self):
        from inspectbeforebuy_api.provider_budget import ProviderBudget
        from inspectbeforebuy_api.tracking_store import Store
        from scripts.runtime_backup import backup_local, restore_local
        self.create('conflict')
        self.drain()
        source = Path(self.directory.name)
        budget = ProviderBudget(source / 'trial-provider-budget.sqlite3', limit=6)
        budget.reserve(None, 'offline-budget-fixture')
        backup_local(source, source / 'backup', 'messaging-test', 'fixture-revision')
        restore_local(source / 'backup', source / 'restored', 'fixture-revision')
        restored = Store(source / 'restored')
        self.assertEqual(ProviderBudget(restored.root / 'trial-provider-budget.sqlite3').remaining, 5)
        self.assertEqual(restored.get(self.tracker_id), self.record())
        worker = Worker(restored)
        worker.messaging.poll_seconds = 0
        for _ in range(5): worker.run_once()
        self.assertEqual(restored.get(self.tracker_id), self.record())
        with restored.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messaging_mock_provider').fetchone()[0], 2)


class MessageWireTests(unittest.TestCase):
    def test_read_timeout_can_retry_while_send_timeout_remains_unknown(self):
        def handle(request):
            raise httpx.ReadTimeout('fixture timeout', request=request)
        client = EbayMessageClient(lambda: 'fixture', transport=httpx.MockTransport(handle))
        with self.assertRaisesRegex(MessageError, 'message_read_unavailable'):
            client.messages('conversation')
        with self.assertRaisesRegex(MessageError, 'message_outcome_unknown'):
            client.send({'seller': 'seller', 'listing_id': '123456789012'}, {'text': 'Question?'}, 'intent')

    def test_media_download_never_sends_user_token_or_follows_untrusted_hosts(self):
        from inspectbeforebuy_api.messaging import demo_image
        import base64
        data = base64.b64decode(demo_image('Maximum Capacity 92%')['data_base64'])
        calls = []
        def handle(request):
            calls.append(request)
            self.assertNotIn('authorization', request.headers)
            return httpx.Response(200, content=data)
        client = EbayMessageClient(lambda: 'private-token', transport=httpx.MockTransport(handle))
        images = client.images({'messageMedia': [
            {'mediaType': 'IMAGE', 'mediaUrl': 'https://i.ebayimg.com/image.jpg'},
            {'mediaType': 'IMAGE', 'mediaUrl': 'https://127.0.0.1/private'},
            {'mediaType': 'PDF', 'mediaUrl': 'https://i.ebayimg.com/doc.pdf'}]})
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]['association'], 'unknown')
        self.assertEqual(images[0]['view'], 'other')
        self.assertEqual(len(client.media_warnings), 2)

    def test_official_send_shape_and_user_oauth_are_required(self):
        calls = []
        def handle(request):
            calls.append(request)
            self.assertEqual(request.url.path, '/commerce/message/v1/send_message')
            body = json.loads(request.content)
            self.assertEqual(body, {'messageText': 'Question?', 'otherPartyUsername': 'seller',
                'reference': {'referenceType': 'LISTING', 'referenceId': '123456789012'}})
            return httpx.Response(200, json={'messageId': 'message-one', 'messageBody': body['messageText']})
        client = EbayMessageClient(lambda: 'fixture-user-token', transport=httpx.MockTransport(handle))
        client.send({'seller': 'seller', 'listing_id': '123456789012'}, {'text': 'Question?'}, 'intent-one')
        self.assertEqual(len(calls), 1)
        with self.assertRaisesRegex(MessageError, 'buyer_oauth_required'):
            EbayMessageClient(lambda: '').send({'seller': 'seller', 'listing_id': '123456789012'}, {'text': 'Question?'}, 'intent')

    def test_untrusted_pagination_next_link_is_never_followed(self):
        calls = []
        def handle(request):
            calls.append(str(request.url))
            return httpx.Response(200, json={'messages': [], **({'next': 'https://attacker.invalid/steal'} if len(calls) == 1 else {})})
        client = EbayMessageClient(lambda: 'fixture', transport=httpx.MockTransport(handle))
        self.assertEqual(client.messages('conversation'), [])
        self.assertTrue(all(url.startswith('https://api.ebay.com/commerce/message/v1/') for url in calls))
