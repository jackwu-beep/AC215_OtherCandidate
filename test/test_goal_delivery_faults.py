from concurrent.futures import ThreadPoolExecutor
import os
import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from inspectbeforebuy_api.goal_messages import GoalMessages
from inspectbeforebuy_api.goal_worker_app import create_worker_app
from inspectbeforebuy_api.purchase_goal_service import GoalService
from test import test_goal_input as input_tests
from test import test_goal_messages as message_tests
from test import test_purchase_goal_runtime as runtime_tests


class DeliveryFaultTests(unittest.TestCase):
    setUp = runtime_tests.GoalRuntimeTests.setUp
    tearDown = runtime_tests.GoalRuntimeTests.tearDown
    worker = runtime_tests.GoalRuntimeTests.worker

    def test_twenty_duplicate_deliveries_cannot_redispatch_in_flight_or_finished_model_step(self):
        entered, release = threading.Event(), threading.Event()
        worker = self.worker()
        original = worker.goal_model.complete
        def complete(packet):
            entered.set()
            if not release.wait(10):
                raise ValueError('test_release_missing')
            return original(packet)
        worker.goal_model.complete = complete
        goal = worker.repo.create('alice', {'event_id': 'duplicates', 'request': 'A phone'})
        with self.store.connect() as db:
            identity = db.execute('SELECT id FROM purchase_goal_jobs').fetchone()[0]
        with patch.dict(os.environ, {'IBB_GOAL_INTERNAL_SECRET': 's' * 40, 'IBB_GOAL_INTERNAL_AUTH': 'secret', 'IBB_GOAL_TASK_QUEUE': ''}):
            client = TestClient(create_worker_app(worker))
            headers = {'x-ibb-internal-secret': 's' * 40}
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(client.post, '/internal/step', json={'job_id': identity}, headers=headers)
                try:
                    self.assertTrue(entered.wait(5))
                    for _ in range(20):
                        self.assertEqual(client.post('/internal/step', json={'job_id': identity}, headers=headers).status_code, 429)
                finally:
                    release.set()
                self.assertEqual(first.result(timeout=10).status_code, 200)
            for _ in range(20):
                response = client.post('/internal/step', json={'job_id': identity}, headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.json()['processed'])
            client.close()
        self.assertEqual(len(worker.repo.requests('alice', goal['goal_id'])), 1)

    def test_lease_lost_after_provider_reply_reuses_saved_response_on_replacement(self):
        worker = self.worker()
        original = worker.goal_model.complete
        calls = []
        def complete(packet):
            calls.append(1)
            with self.store.connect() as db:
                db.execute("UPDATE purchase_goal_jobs SET lease_until=0 WHERE status='RUNNING'")
            return original(packet)
        worker.goal_model.complete = complete
        goal = worker.repo.create('alice', {'event_id': 'lease', 'request': 'A phone'})
        worker.run_once()
        self.assertEqual(self.market.searches, [])
        self.assertEqual(worker.repo.requests('alice', goal['goal_id'])[0]['status'], 'SUCCEEDED')
        replacement = self.worker()
        replacement.goal_model.complete = lambda packet: self.fail('saved root response must not be dispatched again')
        self.assertTrue(replacement.run_once())
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(worker.repo.requests('alice', goal['goal_id'])), 1)
        self.assertIsNotNone(worker.repo.get('alice', goal['goal_id'])['plan'])

    def test_goal_progress_is_independent_of_a_client_object_and_new_clients_keep_usage(self):
        worker = self.worker()
        goal = worker.repo.create('alice', {'event_id': 'closed-browser', 'request': 'A phone at most USD 200 before tax', 'budget_scope': 'before_tax'})
        identity = goal['goal_id']
        for _ in range(100):
            if not worker.run_once():
                break
        saved = GoalService(worker).view('alice', identity)
        replacement = GoalService(self.worker())
        restored = replacement.view('alice', identity)
        self.assertTrue(restored['recommendations'])
        self.assertEqual(restored['recommendations'], saved['recommendations'])
        self.assertEqual(restored['model_requests_used'], saved['model_requests_used'])
        for _ in range(20):
            replacement.tick()
        self.assertEqual(replacement.view('alice', identity)['model_requests_used'], saved['model_requests_used'])

    def test_candidate_lease_expiry_recovers_parent_and_child_receipts_without_new_planner_call(self):
        worker = self.worker()
        worker.market.items = dict(list(worker.market.items.items())[:1])
        original = worker.planner_model.complete
        calls = []
        def complete(packet):
            calls.append(1)
            if len(calls) == 1:
                with self.store.connect() as db:
                    db.execute("UPDATE research_jobs SET lease_until=0 WHERE status='RUNNING'")
            return original(packet)
        worker.planner_model.complete = complete
        goal = worker.repo.create('alice', {'event_id': 'child-lease', 'request': 'A phone at most USD 200 before tax', 'budget_scope': 'before_tax'})
        for _ in range(100):
            if not worker.run_once():
                break
        final = GoalService(worker).view('alice', goal['goal_id'])
        self.assertTrue(final['recommendations'])
        self.assertEqual(len(calls), 1)
        self.assertEqual(final['model_requests_used'], 3)
        candidate = final['candidates'][0]
        trace = worker.engine({'goal_id': goal['goal_id'], 'owner_id': 'alice'}).repo.trace(candidate['case_id'])
        self.assertTrue(any(r['status'] == 'LATE_RESULT' for r in trace['model_requests']))
        self.assertTrue(any(a['tool'] == 'known_lease_expired_response_revalidated' for a in trace['calls']))

    def test_crash_between_scope_rebase_and_evidence_application_is_recoverable(self):
        from inspectbeforebuy_api.investigation_store import InvestigationRepository
        worker = self.worker()
        worker.market.items = dict(list(worker.market.items.items())[:1])
        service = GoalService(worker)
        goal = worker.repo.create('alice', {'event_id': 'scope-crash', 'request': 'A phone at most USD 200 including tax',
            'budget_scope': 'all_in', 'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd',
                'operator': 'lte', 'target': 200, 'evidence_kind': 'buyer_confirmation'}]})
        for _ in range(100):
            if not worker.run_once():
                break
        candidate = worker.repo.candidates('alice', goal['goal_id'])[0]
        service.checkout('alice', goal['goal_id'], candidate['candidate_id'], {'event_id': 'checkout-before-crash',
            'expected_revision': worker.repo.get('alice', goal['goal_id'])['revision'], 'total_minor': 17300, 'includes_item_shipping_and_tax': True})
        with patch.object(InvestigationRepository, 'evidence', side_effect=SystemExit('simulated_process_loss')):
            with self.assertRaises(SystemExit):
                worker.run_once()
        with self.store.connect() as db:
            db.execute("UPDATE purchase_goal_jobs SET lease_until=0 WHERE status='RUNNING'")
        replacement = self.worker()
        for _ in range(100):
            if not replacement.run_once():
                break
        final = GoalService(replacement).view('alice', goal['goal_id'])
        self.assertIn(candidate['candidate_id'], final['recommendations'])
        current = service.detail('alice', goal['goal_id'], candidate['candidate_id'])['investigation']
        self.assertEqual(sum(e['evidence_id'].startswith('checkout_') for e in current['evidence']), 1)


class MessageRestartFaultTests(unittest.TestCase):
    setUp = input_tests.InputServiceTests.setUp
    tearDown = input_tests.InputServiceTests.tearDown
    prepare = message_tests.GoalMessageTests.prepare

    def test_unknown_send_survives_connector_replacement_and_new_event_ids(self):
        goal, candidate, payload = self.prepare()
        self.provider.fail = True
        with self.assertRaises(ValueError):
            self.messages.send('alice', goal, candidate, payload)
        replacement = GoalMessages(self.service, accounts=message_tests.FakeAccount(), client_factory=lambda owner: self.provider)
        for n in range(20):
            with self.assertRaises(ValueError):
                replacement.send('alice', goal, candidate, {**payload, 'event_id': 'new-' + str(n)})
        self.assertEqual(len(self.provider.sends), 1)
        self.assertEqual(replacement.list('alice', goal, candidate)['outgoing'][0]['status'], 'UNKNOWN')

    def test_late_reply_after_requirement_change_is_retained_for_review_not_applied(self):
        from datetime import datetime, timezone
        goal, candidate, payload = self.prepare()
        self.messages.send('alice', goal, candidate, payload)
        current = self.repo.get('alice', goal)
        self.repo.change('alice', goal, 'changed', current['revision'], 'A phone at most USD 150, battery at least 90%',
            [{**r, 'target': 150 if r['attribute'] == 'total_price_usd' else r['target']} for r in current['requirements']])
        self.provider.reply = [{'messageId': 'reply-after-change', 'messageBody': 'Battery health is 93%.', 'senderUsername': 'fixture-seller',
            'recipientUsername': 'buyer-alice', 'createdDate': datetime.now(timezone.utc).isoformat()}]
        before = self.repo.get('alice', goal)['revision']
        self.messages.poll('alice', goal, candidate)
        self.messages.poll('alice', goal, candidate)
        incoming = self.messages.list('alice', goal, candidate)['incoming']
        self.assertEqual(len(incoming), 1)
        self.assertEqual(incoming[0]['status'], 'REVIEW_REQUIRED')
        self.assertEqual(self.repo.get('alice', goal)['revision'], before)
        self.assertEqual(self.repo.preferences('alice'), [])
