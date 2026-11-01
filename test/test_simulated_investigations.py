import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.investigation_messaging import InvestigationMessages
from inspectbeforebuy_api.monitoring import summarize
from inspectbeforebuy_api.staging import StagingModel, enabled
from inspectbeforebuy_api.tracking_store import Conflict
from test import test_investigator as fixtures


class SimulatedInvestigationTests(unittest.TestCase):
    create = fixtures.InvestigatorTests.create
    current = fixtures.InvestigatorTests.current

    def setUp(self):
        fixtures.InvestigatorTests.setUp(self)
        self.env = patch.dict(os.environ, {'IBB_INVESTIGATOR_SIMULATED_MESSAGES': '1', 'IBB_INVESTIGATOR_LIVE_MESSAGES': '0'})
        self.env.start()
        self.engine.model = StagingModel()
        self.loop = self.app.state.purchase_agent.investigation_messages
        self.clock = time.time()
        self.loop.clock = lambda: self.clock

    def tearDown(self):
        self.env.stop()
        fixtures.InvestigatorTests.tearDown(self)

    def prepare(self):
        data = fixtures.payload()
        data['product'].update(title='Simulated iPhone 13', category='phone', model='iPhone 13')
        data['intent'] = {'use': 'Battery health at least 90 percent with actual-unit evidence.',
            'requirements': [{'requirement_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte',
                'target': 90, 'unit': 'percent', 'evidence_kind': 'observation'}]}
        data['evidence'] = []
        self.create(data)
        self.engine.run_once()
        self.assertEqual(self.current()['status'], 'WAITING', self.current().get('last_error'))
        return self.current()['pending_tasks'][0]

    def approve(self, scenario):
        record = self.current()
        task = record['pending_tasks'][0]
        return self.loop.enable_simulated(record['case_id'], record['revision'], task['task_id'], True, scenario)

    def deliver(self):
        self.clock += 1000
        self.loop.run_once()
        with self.app.state.store.connect() as db:
            for identity, raw in db.execute('SELECT id,payload FROM research_simulated_provider').fetchall():
                value = json.loads(raw)
                value['available_at'] = 0
                db.execute('UPDATE research_simulated_provider SET payload=? WHERE id=?', (json.dumps(value), identity))
        self.clock += 1000
        self.loop.run_once()
        self.assertFalse(self.current()['result_fresh'])
        self.engine.run_once()

    def test_purchase_and_decline_run_the_message_inbox_worker_and_decision_path(self):
        for scenario, verdict, value, decision in [('purchase', 'SUITABLE', 92, 'purchased'), ('decline', 'UNSUITABLE', 87, 'declined')]:
            with self.subTest(scenario=scenario), patch.object(self.loop.auth, 'verify', side_effect=AssertionError('no_real_auth')):
                if hasattr(self, 'record'):
                    self.record = None
                data = fixtures.payload(); data['evidence'] = []
                data['intent'] = {'use': 'Battery health at least 90 percent with actual-unit evidence.',
                    'requirements': [{'requirement_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 90, 'evidence_kind': 'observation'}]}
                self.create(data, scenario)
                self.engine.run_once(); self.approve(scenario); self.deliver()
                current = self.current()
                self.assertEqual(current['result']['suitability'], verdict, current.get('last_error'))
                self.assertTrue(current['result']['coverage_reviewed'])
                self.assertIn(value, [e['value'] for e in current['evidence'] if e['kind'] == 'observation'])
                self.assertEqual(len(self.loop.status(current['case_id'])['outbox']), 1)
                response = self.client.post('/investigations/' + current['case_id'] + '/decision',
                    json={'expected_revision': current['revision'], 'decision': decision})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()['lifecycle'], decision.upper())
                self.clock += 1000; self.loop.run_once()
                self.assertFalse(self.engine.run_once())

    def test_conflict_keeps_claim_and_observation_then_receives_second_reply(self):
        self.prepare(); self.approve('conflict'); self.deliver()
        current = self.current()
        self.assertEqual(current['status'], 'WAITING', current.get('last_error'))
        self.assertEqual(current['result']['suitability'], 'INSUFFICIENTLY_VERIFIED')
        self.assertEqual(next(iter(current['checks'].values()))['evidence_status'], 'CONFLICTING')
        self.assertIn(88, [a['value'] for a in current['assertions']])
        self.assertIn(92, [a['value'] for a in current['evidence'] if a['kind'] == 'observation'])
        denied = self.client.post('/investigations/' + current['case_id'] + '/decision',
            json={'expected_revision': current['revision'], 'decision': 'purchased'})
        self.assertEqual(denied.status_code, 422)
        self.approve('conflict'); self.deliver()
        self.assertEqual(self.current()['result']['suitability'], 'SUITABLE', self.current().get('last_error'))
        self.assertEqual(len(self.loop.status(current['case_id'])['outbox']), 2)
        self.assertEqual(len([e for e in self.current()['evidence'] if e['kind'] == 'seller_statement']), 2)
        self.assertEqual(self.current()['lifecycle'], 'OPEN')

    def test_idle_refresh_and_duplicate_reply_do_not_call_model(self):
        self.prepare(); self.approve('purchase'); self.deliver()
        identity = self.current()['case_id']; before = self.engine.repo.trace(identity)
        for _ in range(3):
            self.clock += 1000; self.loop.run_once()
            self.assertFalse(self.engine.run_once())
            self.assertEqual(self.client.get('/investigations/' + identity).status_code, 200)
        self.assertEqual(before, self.engine.repo.trace(identity))

    def test_unapproved_changed_draft_never_dispatches(self):
        self.prepare(); self.approve('purchase')
        record = self.current();record['pending_tasks'][0]['text'] = 'Changed text'
        with self.app.state.store.connect() as db:self.engine.repo._write(db, record)
        self.loop.run_once()
        with self.app.state.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM research_simulated_provider').fetchone()[0], 0)
        self.assertEqual(self.loop.status(record['case_id'])['status'], 'BLOCKED')

    def test_simulation_cannot_contact_a_real_or_ebay_bound_product(self):
        task = self.prepare()
        for change in ({'is_simulated': False}, {'ebay_source': {'seller': 'real'}}):
            record = self.current();record.update(change)
            with self.app.state.store.connect() as db:self.engine.repo._write(db, record)
            with self.assertRaises(ValueError):self.approve('purchase')

    def test_channel_and_world_cannot_change_after_approval(self):
        self.prepare();self.approve('purchase')
        with self.assertRaises(Conflict):self.approve('conflict')
        with self.assertRaises(ValueError):
            self.loop.enable(self.current()['case_id'], self.current()['revision'], self.current()['pending_tasks'][0]['task_id'], True)

    def test_restart_recovers_known_send_without_duplicate_provider_operation(self):
        self.prepare();self.approve('purchase')
        self.loop.run_once()
        restarted = InvestigationMessages(self.engine.repo, clock=lambda: self.clock + 1000)
        restarted.run_once()
        with self.app.state.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM research_simulated_provider').fetchone()[0], 1)
        self.assertEqual(len(self.loop.status(self.current()['case_id'])['outbox']), 1)

    def test_simulation_requires_explicit_flag_and_confirmation(self):
        self.prepare(); record = self.current();task = record['pending_tasks'][0]
        with self.assertRaises(Conflict):
            self.loop.enable_simulated(record['case_id'], record['revision'], task['task_id'], False, 'purchase')
        with patch.dict(os.environ, {'IBB_INVESTIGATOR_SIMULATED_MESSAGES': '0'}), self.assertRaises(ValueError):self.approve('purchase')

    def test_staging_fixture_mode_rejects_unsafe_configuration(self):
        for values in ({'LLM_PROVIDER': 'vertex'}, {'IBB_INVESTIGATOR_LIVE_MESSAGES': '1'}, {'IBB_STAGING_ID': ''}):
            with patch.dict(os.environ, {'IBB_STAGING_FIXTURES': '1', 'IBB_STAGING_ID': 'isolated-test', **values}):
                with self.assertRaises(ValueError):enabled()

    def test_identical_products_and_intents_have_case_scoped_outreach_ids(self):
        data = fixtures.payload();data['evidence'] = []
        first = self.engine.repo.create(data, 'duplicate-input-a')
        second = self.engine.repo.create(data, 'duplicate-input-b')
        self.engine.run_once();self.engine.run_once()
        a, b = (self.engine.repo.get(r['case_id']) for r in (first, second))
        self.assertEqual(a['input_fingerprint'], b['input_fingerprint'])
        self.assertNotEqual(a['pending_tasks'][0]['task_id'], b['pending_tasks'][0]['task_id'])

    def test_unknown_send_after_provider_acceptance_never_reposts(self):
        from inspectbeforebuy_api.simulated_messages import SimulatedMessages
        from inspectbeforebuy_api.messaging import MessageError
        self.prepare();self.approve('purchase')
        original = SimulatedMessages.send
        def unknown(client, *args, **kwargs):
            original(client, *args, **kwargs)
            raise MessageError('message_outcome_unknown')
        with patch.object(SimulatedMessages, 'send', unknown):self.loop.run_once()
        self.assertEqual(self.loop.status(self.current()['case_id'])['status'], 'BLOCKED')
        restarted = InvestigationMessages(self.engine.repo, clock=lambda: self.clock + 1000)
        self.assertFalse(restarted.run_once())
        with self.app.state.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM research_simulated_provider').fetchone()[0], 1)

    def test_foreign_outbox_receipt_cannot_be_reused_even_with_a_colliding_id(self):
        self.prepare();self.approve('purchase')
        task = self.current()['pending_tasks'][0]
        with self.app.state.store.connect() as db:
            db.execute('INSERT INTO research_outbox VALUES(?,?,?,?)',
                (task['task_id'], 'foreign-case', 'APPLIED', json.dumps({'receipt': {'messageId': 'foreign'}})))
        self.loop.run_once()
        self.assertEqual(self.loop.status(self.current()['case_id'])['last_error'], 'message_case_mismatch')

    def test_pause_between_approval_and_dispatch_cancels_outreach(self):
        self.prepare();self.approve('purchase');record = self.current()
        self.engine.repo.pause(record['case_id'], record['revision'], True)
        self.loop.run_once()
        with self.app.state.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM research_simulated_provider').fetchone()[0], 0)

    def test_simulated_provider_state_is_included_in_migration_snapshot(self):
        from inspectbeforebuy_api.storage_migration import snapshot
        self.prepare();self.approve('purchase');self.loop.run_once()
        with snapshot(self.app.state.store.root) as value:
            self.assertEqual(len(value['tables']['research_simulated_provider']['rows']), 1)

    def test_paused_during_approval_is_rechecked_under_case_lock(self):
        self.prepare();record = self.current();task = record['pending_tasks'][0]
        self.engine.repo.pause(record['case_id'], record['revision'], True)
        with self.assertRaises(Conflict):
            self.loop._approve(record, task['task_id'], 'simulated-buyer',
                {'seller': 'simulated-seller', 'environment': 'simulated', 'legacy_item_id': record['case_id']}, 'simulated', 'purchase')

    def test_message_error_does_not_put_private_exception_text_in_logs(self):
        self.prepare();self.approve('purchase')
        with self.assertLogs('inspectbeforebuy.events', level='WARNING') as captured:
            with patch.object(self.loop, 'client_factory', side_effect=ValueError('private_exception_marker')):
                self.loop.run_once()
        self.assertNotIn('private_exception_marker', str([row.telemetry for row in captured.records]))
        self.assertEqual(captured.records[0].telemetry['error_code'], 'message_operation_failed')

    def test_disabled_simulation_never_falls_back_to_production(self):
        self.prepare();self.approve('purchase')
        with patch.dict(os.environ, {'IBB_INVESTIGATOR_SIMULATED_MESSAGES': '0'}), patch.object(self.loop.auth, 'token', side_effect=AssertionError('no_production')):
            self.loop.run_once()
        self.assertEqual(self.loop.status(self.current()['case_id'])['status'], 'BLOCKED')
        with self.app.state.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM research_simulated_provider').fetchone()[0], 0)
