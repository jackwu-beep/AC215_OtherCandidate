"""Real PostgreSQL checks, each isolated in a fresh generated schema.

Set IBB_TEST_POSTGRES_URL to a disposable PostgreSQL 15+ test database and install
services/api/requirements-postgres.txt. No existing schema is modified.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from uuid import uuid4

from inspectbeforebuy_api.agent.repository import AgentRepository
from inspectbeforebuy_api.storage_migration import compare, migrate
from inspectbeforebuy_api.tracking_store import Store, Conflict


@unittest.skipUnless(os.getenv('IBB_TEST_POSTGRES_URL'), 'Real PostgreSQL DSN not configured; requires IBB_TEST_POSTGRES_URL')
class PostgreSQLRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.schema = 'ibb_test_' + uuid4().hex[:16]
        self.dsn = os.environ['IBB_TEST_POSTGRES_URL']
        self.store = Store(Path(self.temp.name) / 'target', database_url=self.dsn, database_schema=self.schema)
        self.repo = AgentRepository(self.store)

    def tearDown(self):
        import psycopg2
        with closing(psycopg2.connect(self.dsn)) as raw:
            with raw:
                with raw.cursor() as cursor:
                    cursor.execute('DROP SCHEMA "' + self.schema + '" CASCADE')
        self.temp.cleanup()

    def record(self, creation_id=None):
        return self.store.create({'images': [], 'timeline': []}, creation_id=creation_id, digest='fixture-digest')

    def test_concurrent_creation_id_is_idempotent(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = list(pool.map(lambda _: self.record('one-client-submission'), range(16)))
        self.assertEqual(len({r['tracker_id'] for r in rows}), 1)
        self.assertEqual(len(self.store.list()), 1)

    def test_same_case_has_one_claim_and_independent_case_is_not_blocked(self):
        first, second = self.record(), self.record()
        with self.store.connect() as db:
            db.lock_case(first['tracker_id'])
            with ThreadPoolExecutor(max_workers=4) as pool:
                jobs = list(pool.map(lambda n: self.repo.claim('claim-' + str(n)), range(4)))
            claimed = [j for j in jobs if j]
            self.assertEqual(len(claimed), 1)
            self.assertEqual(claimed[0]['run_id'], self.repo.for_tracker(second['tracker_id'])['run_id'])
        job = self.repo.claim('unblocked')
        self.assertEqual(job['run_id'], self.repo.for_tracker(first['tracker_id'])['run_id'])

    def test_concurrent_same_case_claims_do_not_duplicate_attempts(self):
        self.record()
        with ThreadPoolExecutor(max_workers=8) as pool:
            jobs = list(pool.map(lambda n: self.repo.claim('worker-' + str(n)), range(16)))
        claimed = [j for j in jobs if j]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(len(self.repo.trace(claimed[0]['run_id'])['attempts']), 1)

    def test_cas_and_event_replay_preserve_exact_revision(self):
        first = self.record()
        def update(_):
            try:
                return self.store.update(first['tracker_id'], 'one-update', 1, {'action': 'fixture'}, lambda row: row)
            except Conflict:
                return None
        with ThreadPoolExecutor(max_workers=4) as pool:
            rows = list(pool.map(update, range(8)))
        self.assertTrue(all(r['revision'] == 2 for r in rows if r))
        self.assertEqual(len(self.store.history(first['tracker_id'])), 2)

    def test_expired_lease_is_fenced_and_lifecycle_replay_does_not_self_deadlock(self):
        record = self.record()
        old = self.repo.claim('old', lease_seconds=.02)
        time.sleep(.03)
        self.assertFalse(self.repo.heartbeat(old))
        current = self.repo.claim('current')
        self.assertGreater(current['generation'], old['generation'])
        self.assertFalse(self.repo.publish(old, record, copy.deepcopy(record), {}, []))
        run = self.repo.get(old['run_id'])
        body = (run['run_id'], 'same-decision', run['revision'], 'declined')
        closed = self.repo.lifecycle(*body)
        self.assertEqual(self.repo.lifecycle(*body), closed)
        self.assertFalse(self.repo.heartbeat(current))

    def test_sqlite_migration_jsonb_readback_and_immutable_history(self):
        source = Store(Path(self.temp.name) / 'source', database_url='')
        original = source.create({'images': [], 'timeline': [], 'unicode': '中文', 'false': False, 'zero': 0})
        job = AgentRepository(source).claim('source-worker')
        report = migrate(source.root, self.store)
        self.assertEqual(report['fenced_executions'], 1)
        self.assertEqual(self.store.get(original['tracker_id']), original)
        self.assertEqual(self.store.history(original['tracker_id']), [original])
        self.assertTrue(compare(source.root, self.store)['matches'])
        self.assertFalse(self.repo.heartbeat(job))

    def test_research_concurrent_creation_claim_and_stale_input_fencing(self):
        from inspectbeforebuy_api.investigation_store import InvestigationRepository
        from test.test_investigator import payload
        research = InvestigationRepository(self.store)
        with ThreadPoolExecutor(max_workers=8) as pool:
            records = list(pool.map(lambda _: research.create(payload(), 'same-research'), range(16)))
        self.assertEqual(len({r['case_id'] for r in records}), 1)
        with ThreadPoolExecutor(max_workers=8) as pool:
            jobs = list(pool.map(lambda n: research.claim('research-' + str(n)), range(16)))
        claimed = [j for j in jobs if j]
        self.assertEqual(len(claimed), 1)
        research.evidence(records[0]['case_id'], 1, 'new-evidence', [])
        self.assertFalse(research.save(claimed[0], records[0], done=True))
        research.abandon(claimed[0])
        self.assertEqual(research.claim('new-worker')['revision'], 2)

    def test_research_sqlite_to_postgres_preserves_model_receipts_and_sources(self):
        from inspectbeforebuy_api.investigator import Investigator
        from inspectbeforebuy_api.investigation_store import InvestigationRepository
        from inspectbeforebuy_api.research_sources import FixtureSources
        from scripts.benchmark_autonomy import ContractFixtureModel
        from test.test_investigator import payload
        source = Store(Path(self.temp.name) / 'research-source', database_url='')
        engine = Investigator(source, model=ContractFixtureModel(), sources=FixtureSources([]))
        record = engine.repo.create(payload(), 'research-migrate')
        engine.run_once()
        engine.repo.resume(record['case_id'], 1, 'migration-window')
        old = engine.repo.claim('old')
        migrate(source.root, self.store)
        target = InvestigationRepository(self.store)
        self.assertTrue(compare(source.root, self.store)['matches'])
        self.assertEqual(target.get(record['case_id']), engine.repo.get(record['case_id']))
        self.assertEqual(target.trace(record['case_id']), engine.repo.trace(record['case_id']))
        self.assertEqual(target.snapshots(record['case_id']), engine.repo.snapshots(record['case_id']))
        for row in target.snapshots(record['case_id']):
            self.assertEqual(target.snapshots(record['case_id'], row['sequence']), engine.repo.snapshots(record['case_id'], row['sequence']))
        self.assertFalse(target.workflow_live(old, 1))
        self.assertTrue(target.claim('post-migration'))


if __name__ == '__main__':
    unittest.main()
