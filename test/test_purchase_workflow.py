"""Compatibility ingress and canonical evidence must commit as one workflow."""
from contextlib import closing
import copy
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from inspectbeforebuy_api.agent.worker import Worker
from inspectbeforebuy_api.purchase_pipeline import PurchasePipeline, legacy_input
from inspectbeforebuy_api.tracking_store import Store
from test import test_investigator as fixtures
from test import test_unified_purchase as purchase_fixtures


class PurchaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        fixtures.InvestigatorTests.setUp(self)
        self.store = self.app.state.store
        self.repo = self.engine.repo
        self.old = purchase_fixtures.UnifiedPurchaseTests.legacy(self)
        self.pipeline = PurchasePipeline(self.store)
        self.case = self.pipeline.from_tracker(self.old['tracker_id'])
        self.path = '/agent/runs/' + self.app.state.agent_repository.for_tracker(self.old['tracker_id'])['run_id'] + '/evidence'
        self.body = {'event_id': 'incoming', 'expected_revision': self.old['revision'],
                     'message': 'The battery health is 87% on the actual offered phone.'}

    tearDown = fixtures.InvestigatorTests.tearDown

    def current(self):
        return self.repo.get(self.case['case_id'])

    def state(self):
        with self.store.connect() as db:
            return {table: db.execute('SELECT * FROM ' + table + ' ORDER BY rowid').fetchall()
                    for table in ('trackers', 'revisions', 'events', 'agent_runs', 'agent_events',
                                  'agent_jobs', 'research_cases', 'research_snapshots', 'research_events', 'research_jobs')}

    def test_reply_invalidates_result_and_queues_without_worker_or_model(self):
        with self.store.connect() as db:
            record = self.current()
            record.update(status='COMPLETE', result_fresh=True)
            self.repo._write(db, record)
        calls = copy.deepcopy(self.engine.model.calls)
        first = self.client.post(self.path, json=self.body)
        self.assertEqual(first.status_code, 202, first.text)
        current = self.current()
        self.assertEqual(current['revision'], 2)
        self.assertEqual(current['legacy_source']['revision'], first.json()['tracker']['revision'])
        self.assertEqual(current['status'], 'QUEUED')
        self.assertFalse(current['result_fresh'])
        self.assertEqual(current['evidence'][-1]['text'], self.body['message'])
        self.assertIsNone(current['evidence'][-1]['value'])
        self.assertEqual(self.engine.model.calls, calls)
        before = self.state()
        replay = self.client.post(self.path, json=self.body)
        self.assertEqual(replay.json(), first.json())
        self.assertEqual(self.state(), before)
        conflict = self.client.post(self.path, json={**self.body, 'message': 'changed content'})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(self.state(), before)
        self.assertIsNone(self.app.state.agent_repository.claim('must-use-canonical-worker'))

    def test_queue_failure_rolls_back_both_histories_and_allows_same_event_retry(self):
        before = self.state()
        with patch.object(type(self.repo), '_queue', side_effect=RuntimeError('injected queue failure')):
            with self.assertRaisesRegex(RuntimeError, 'injected queue failure'):
                self.client.post(self.path, json=self.body)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.client.post(self.path, json=self.body).status_code, 202)
        self.assertEqual(self.current()['revision'], 2)
        self.assertEqual(len(self.store.history(self.old['tracker_id'])), 2)

    def test_tracker_and_direct_evidence_share_canonical_transition(self):
        direct = self.repo.create(legacy_input(self.store.get(self.old['tracker_id'])), 'direct-equivalent')
        result = self.client.post(self.path, json=self.body)
        self.assertEqual(result.status_code, 202, result.text)
        adapted = self.current()
        expected = self.repo.evidence(direct['case_id'], direct['revision'], 'direct-evidence', adapted['evidence'])
        for field in ('evidence', 'revision', 'status', 'result_fresh', 'checks', 'assertions', 'pending_tasks', 'input_fingerprint'):
            self.assertEqual(adapted[field], expected[field], field)

    def test_changed_requirements_cancel_queued_work_and_archive_tasks(self):
        with self.store.connect() as db:
            record = self.current()
            record['pending_tasks'] = [{'task_id': 'old-question', 'status': 'DRAFT'}]
            self.repo._write(db, record)
        def change(record):
            record['goals']['minimum_battery'] = 95
            return record
        self.store.update(self.old['tracker_id'], 'changed-needs', self.old['revision'], {'action': 'update'}, change)
        record = self.current()
        self.assertEqual(record['status'], 'NEEDS_REVIEW')
        self.assertFalse(record['result_fresh'])
        self.assertEqual(record['pending_tasks'], [])
        self.assertEqual(record['task_history'][-1]['status'], 'STALE')
        self.assertIsNone(self.repo.claim('obsolete-requirements'))

    def test_late_evidence_cannot_reopen_closed_case(self):
        with self.store.connect() as db:
            record = self.current()
            record.update(status='CLOSED', lifecycle='DECLINED')
            self.repo._write(db, record)
        before = self.current()
        response = self.client.post(self.path, json=self.body)
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(self.current(), before)
        self.assertEqual(len(self.store.get(self.old['tracker_id'])['replies']), 1)

    def test_worker_backfills_old_writers_and_respects_recovery_hold(self):
        # A pre-upgrade writer committed a reply without canonical invalidation.
        with patch.object(PurchasePipeline, 'sync_record'):
            self.assertEqual(self.client.post(self.path, json=self.body).status_code, 202)
        self.assertEqual(self.current()['revision'], 1)
        worker = Worker(self.store)
        hold = self.store.root / 'RECOVERY_HOLD'
        hold.touch()
        with patch.object(worker.pipeline, 'sync_existing', wraps=worker.pipeline.sync_existing) as sync, \
                patch.object(worker.messaging, 'run_once', return_value=False), \
                patch.object(worker.investigation_messages, 'run_once', return_value=False), \
                patch.object(worker.investigator, 'run_once', return_value=False):
            self.assertFalse(worker.run_once())
            sync.assert_not_called()
            hold.unlink()
            self.assertFalse(worker.run_once())
            self.assertEqual(self.current()['revision'], 2)
            before = self.state()
            self.assertFalse(worker.run_once())
            self.assertEqual(self.state(), before)
            # An old API process can still commit after the new worker starts.
            with patch.object(PurchasePipeline, 'sync_record'):
                response = self.client.post(self.path, json={**self.body, 'event_id': 'old-writer-later',
                    'expected_revision': self.store.get(self.old['tracker_id'])['revision'],
                    'message': 'A second update from a pre-upgrade writer.'})
                self.assertEqual(response.status_code, 202, response.text)
            self.assertEqual(self.current()['revision'], 2)
            self.assertFalse(worker.run_once())
            self.assertEqual(self.current()['revision'], 3)
            self.assertEqual(sync.call_count, 3)
        worker.close()

    def test_inflight_old_result_is_fenced_after_legacy_reply(self):
        job = self.repo.claim('old-investigator')
        stale = self.current()
        self.assertEqual(self.client.post(self.path, json=self.body).status_code, 202)
        stale.update(status='COMPLETE', result_fresh=True)
        self.assertFalse(self.repo.save(job, stale, done=True))
        self.assertEqual(self.current()['status'], 'QUEUED')
        self.assertFalse(self.current()['result_fresh'])


@unittest.skipUnless(os.getenv('IBB_TEST_POSTGRES_URL'), 'Requires isolated PostgreSQL test database')
class PostgreSQLPurchaseWorkflowTests(PurchaseWorkflowTests):
    def setUp(self):
        self.schema = 'ibb_workflow_' + uuid4().hex[:16]
        with patch('inspectbeforebuy_api.main.Store',
                   lambda root: Store(root, database_url=os.environ['IBB_TEST_POSTGRES_URL'], database_schema=self.schema)):
            super().setUp()

    def tearDown(self):
        import psycopg2
        with closing(psycopg2.connect(os.environ['IBB_TEST_POSTGRES_URL'])) as db:
            with db:
                with db.cursor() as cursor:
                    cursor.execute('DROP SCHEMA "' + self.schema + '" CASCADE')
        super().tearDown()
