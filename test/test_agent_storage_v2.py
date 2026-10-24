"""V2 failure windows, real process contention and GCS protocol contracts.

Cloud requests use a deterministic HTTP transport; PostgreSQL server integration
has its own opt-in suite. These tests never contact a paid model or real bucket.
"""
import base64
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import unquote

import httpx
from fastapi.testclient import TestClient

from inspectbeforebuy_api.agent.repository import AgentRepository
from inspectbeforebuy_api.agent.worker import Worker
from inspectbeforebuy_api.database import Connection, Cursor, lock_key, postgres_sql
from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.object_storage import ArtifactError, GCSObjects, GoogleToken, LocalObjects, digest
from inspectbeforebuy_api.storage_migration import compare, migrate
from inspectbeforebuy_api.tracking_store import Store

ROOT = Path(__file__).resolve().parents[1]


class GCSFixture:
    def __init__(self):
        self.objects, self.requests, self.generation = {}, [], 100
        self.transport = httpx.MockTransport(self.handle)

    def metadata(self, key):
        value = self.objects[key]
        return {'name': key, 'generation': str(value['generation']), 'size': str(len(value['raw'])),
                'timeCreated': '2000-01-01T00:00:00Z'}

    def handle(self, request):
        self.requests.append(request)
        self.assert_authorized(request)
        if request.method == 'POST':
            assert request.url.params['ifGenerationMatch'] == '0'
            key = request.url.params['name']
            if key in self.objects:
                return httpx.Response(412)
            self.generation += 1
            self.objects[key] = {'raw': request.content, 'generation': self.generation}
            return httpx.Response(200, json=self.metadata(key))
        if request.url.path.endswith('/o'):
            return httpx.Response(200, json={'items': [self.metadata(key) for key in self.objects]})
        key = unquote(request.url.path.split('/o/', 1)[1])
        if key not in self.objects:
            return httpx.Response(404)
        if request.url.params.get('alt') == 'media':
            assert request.url.params['generation'] == request.url.params['ifGenerationMatch']
            if request.url.params['generation'] != str(self.objects[key]['generation']):
                return httpx.Response(412)
            return httpx.Response(200, content=self.objects[key]['raw'])
        return httpx.Response(200, json=self.metadata(key))

    def assert_authorized(self, request):
        assert request.url.host == 'storage.googleapis.com'
        assert request.headers['Authorization'] == 'Bearer fixture-token'

    def backend(self):
        return GCSObjects('fixture-bucket', token_provider=lambda: 'fixture-token', transport=self.transport)


class DatabaseBoundaryTests(unittest.TestCase):
    def test_qmark_translation_preserves_quoted_question_marks_and_jsonb_roundtrip(self):
        self.assertEqual(postgres_sql("SELECT '?' AS literal, ? AS value ORDER BY j.rowid"),
                         "SELECT '?' AS literal, %s AS value ORDER BY j._ibb_order")
        self.assertEqual(postgres_sql("SELECT 'rowid', \"rowid\", ? ORDER BY ROWID"),
                         "SELECT 'rowid', \"rowid\", %s ORDER BY _ibb_order")
        raw = Mock()
        raw.description = [('payload', 3802), ('count', 23)]
        raw.fetchone.return_value = ({'nested': [0, False, '中文']}, 4)
        row = Cursor(raw).fetchone()
        self.assertEqual(json.loads(row[0]), {'nested': [0, False, '中文']})
        self.assertEqual(row[1], 4)

    def test_postgres_uses_case_advisory_locks_and_skip_locked(self):
        raw = Mock()
        raw.cursor.return_value.fetchone.return_value = (True,)
        raw.cursor.return_value.description = [('locked', 16)]
        db = Connection(raw, 'postgres')
        self.assertTrue(db.lock_case('case-a', wait=False))
        call = raw.cursor.return_value.execute.call_args
        self.assertIn('pg_try_advisory_xact_lock', call.args[0])
        self.assertEqual(call.args[1], (lock_key('purchase-case', 'case-a'),))
        self.assertNotEqual(lock_key('purchase-case', 'case-a'), lock_key('purchase-case', 'case-b'))
        self.assertTrue(db.for_update('SELECT id FROM agent_jobs', skip_locked=True).endswith('FOR UPDATE SKIP LOCKED'))
        db.lock_tables_for_migration(('trackers', 'agent_jobs'))
        self.assertEqual(raw.cursor.return_value.execute.call_args.args[0],
                         'LOCK TABLE trackers,agent_jobs IN SHARE ROW EXCLUSIVE MODE')
        with self.assertRaises(ValueError):
            db.lock_tables_for_migration(('trackers;DELETE FROM trackers',))
        db.executescript('CREATE TABLE IF NOT EXISTS example(id TEXT PRIMARY KEY,payload TEXT NOT NULL,lease REAL);')
        schema = raw.cursor.return_value.execute.call_args.args[0]
        self.assertIn('payload JSONB NOT NULL', schema)
        self.assertIn('_ibb_order BIGSERIAL', schema)
        self.assertIn('lease DOUBLE PRECISION', schema)


class ObjectTests(unittest.TestCase):
    def test_adc_token_refresh_uses_expected_endpoint_and_caches_without_exposing_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'adc.json'
            path.write_text(json.dumps({'type': 'authorized_user', 'client_id': 'fixture-client',
                                       'client_secret': 'fixture-secret', 'refresh_token': 'fixture-refresh'}))
            requests = []
            def handle(request):
                requests.append(request)
                self.assertEqual(str(request.url), 'https://oauth2.googleapis.com/token')
                self.assertIn(b'grant_type=refresh_token', request.content)
                return httpx.Response(200, json={'access_token': 'fixture-token', 'expires_in': 3600})
            with patch.dict(os.environ, {'GOOGLE_APPLICATION_CREDENTIALS': str(path)}):
                token = GoogleToken('adc', transport=httpx.MockTransport(handle))
                self.assertEqual(token(), 'fixture-token')
                self.assertEqual(token(), 'fixture-token')
            self.assertEqual(len(requests), 1)

    def test_local_create_if_absent_is_atomic_under_concurrent_writers_and_detects_tampering(self):
        with tempfile.TemporaryDirectory() as temporary:
            objects = LocalObjects(Path(temporary))
            raw = b'original image' * 10000
            with ThreadPoolExecutor(max_workers=8) as pool:
                refs = list(pool.map(objects.put, [raw] * 16))
            self.assertTrue(all(ref == refs[0] for ref in refs))
            self.assertEqual(objects.read(refs[0]), raw)
            self.assertEqual(len(list(Path(temporary).iterdir())), 1)
            (Path(temporary) / refs[0]['key']).write_bytes(b'tampered')
            with self.assertRaises(ArtifactError):
                objects.read(refs[0])
            with self.assertRaises(ArtifactError):
                objects.put(raw)

    def test_gcs_duplicate_put_checks_existing_generation_and_bytes(self):
        fixture = GCSFixture()
        objects = fixture.backend()
        first = objects.put(b'original')
        self.assertEqual(objects.put(b'original'), first)
        self.assertEqual(objects.read(first), b'original')
        fixture.objects[first['key']]['raw'] = b'tampered'
        with self.assertRaises(ArtifactError):
            objects.read(first)
        with self.assertRaises(ArtifactError):
            objects.put(b'original')

    def test_gcs_changed_generation_never_silently_reads_new_bytes(self):
        fixture = GCSFixture()
        objects = fixture.backend()
        first = objects.put(b'original')
        fixture.objects[first['key']]['generation'] += 1
        with self.assertRaisesRegex(ArtifactError, 'generation_unavailable'):
            objects.read(first)

    def test_gcs_unknown_upload_outcome_is_safe_to_retry(self):
        fixture = GCSFixture()
        original = fixture.handle
        def timeout_after_write(request):
            response = original(request)
            if request.method == 'POST' and response.status_code == 200:
                raise httpx.ReadTimeout('fixture timeout', request=request)
            return response
        objects = GCSObjects('fixture-bucket', token_provider=lambda: 'fixture-token',
                             transport=httpx.MockTransport(timeout_after_write))
        with self.assertRaisesRegex(ArtifactError, 'outcome_unknown'):
            objects.put(b'original')
        recovered = objects.put(b'original')
        self.assertEqual(objects.read(recovered), b'original')
        self.assertEqual(len(fixture.objects), 1)


class DurableStorageTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'LLM_PROVIDER': 'offline', 'IBB_DATABASE_URL': '', 'IBB_GCS_BUCKET': ''})
        self.env.start()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.fixture = GCSFixture()
        self.store = Store(self.root / 'first', object_store=self.fixture.backend())
        self.repo = AgentRepository(self.store)

    def tearDown(self):
        self.temp.cleanup()
        self.env.stop()

    def record(self):
        return self.store.create({'images': [], 'timeline': []})

    def test_object_written_before_registry_commit_is_reported_and_recovered_without_deletion(self):
        with patch.object(self.store.artifacts, 'register', side_effect=RuntimeError('fixture DB interruption')):
            with self.assertRaises(RuntimeError):
                self.store.artifacts.put(b'original')
        report = self.store.artifacts.reconcile(grace_seconds=0)
        self.assertEqual(report['orphans'][0]['registered'], False)
        self.assertEqual(report['deleted_objects'], 0)
        ref = self.store.artifacts.recover_orphan(digest(b'original'))
        self.assertEqual(self.store.artifacts.read(ref['sha256']), b'original')
        with self.store.connect() as db:
            self.store.artifacts.bind(db, 'test', 'owner', ref['sha256'])
        self.assertEqual(self.store.artifacts.reconcile()['orphans'], [])

    def test_processor_cannot_change_original_digest_before_storage_commit(self):
        app = create_app(store=self.store, rag_url='http://127.0.0.1:9', agent_background=False)
        image = ROOT / 'services/app/src/inspectbeforebuy_app/demo_assets/battery_92.png'
        with TestClient(app) as client, patch('inspectbeforebuy_api.main.inspect_attachment',
                return_value={'image_id': 'wrong', 'sha256': '0' * 64, 'view': 'other', 'observations': []}):
            result = client.post('/trackers', json={'listing_id': 'invalid-processor', 'seller': 'fixture',
                'title': 'fixture', 'description': '', 'is_simulated': True,
                'images': [{'data_base64': base64.b64encode(image.read_bytes()).decode(), 'view': 'other', 'association': 'unknown'}]})
        self.assertEqual(result.status_code, 422)
        self.assertEqual(self.store.list(), [])
        self.assertEqual(self.fixture.objects, {})

    def test_domain_transaction_failure_does_not_commit_a_reference_or_tracker(self):
        ref = self.store.artifacts.put(b'original')
        with patch('inspectbeforebuy_api.agent.repository.wake', side_effect=RuntimeError('fixture crash')):
            with self.assertRaises(RuntimeError):
                self.store.create({'images': [{'image_id': 'original', 'sha256': ref['sha256']}], 'timeline': []})
        self.assertEqual(self.store.list(), [])
        report = self.store.artifacts.reconcile(grace_seconds=0)
        self.assertEqual(report['linked'], 0)
        self.assertEqual(report['orphans'][0]['registered'], True)
        self.assertEqual(self.store.artifacts.read(ref['sha256']), b'original')

    def test_large_audit_is_stored_as_verified_object_and_trace_reconstructs_it(self):
        record = self.record()
        job = self.repo.claim('worker')
        call = self.repo.audit(job, 'large-output', {'tracker_id': record['tracker_id']}, status='STARTED')
        output = {'raw_words': 'word ' * 30000}
        self.repo.finish_model(call, output, 'SUCCEEDED')
        with self.store.connect() as db:
            payload = json.loads(db.execute('SELECT payload FROM agent_audit WHERE id=?', (call,)).fetchone()[0])
        self.assertEqual(set(payload), {'_artifact_json_v2'})
        trace = self.repo.trace(job['run_id'])
        self.assertEqual(trace['calls'][0]['output'], output)
        self.assertEqual(self.store.artifacts.reconcile()['linked'], 1)

    def test_expired_worker_cannot_revive_lease_or_publish_and_late_output_remains_audited(self):
        record = self.record()
        first = self.repo.claim('first', lease_seconds=0.01)
        call = self.repo.audit(first, 'slow-tool', {}, status='STARTED')
        time.sleep(0.02)
        self.assertFalse(self.repo.heartbeat(first))
        second = self.repo.claim('second')
        self.repo.finish_model(call, {'late': 'retained'}, 'SUCCEEDED')
        self.assertFalse(self.repo.publish(first, record, copy.deepcopy(record), {'suitability': 'SUITABLE'}, []))
        self.assertEqual(second['generation'], first['generation'] + 1)
        trace = self.repo.trace(first['run_id'])
        self.assertEqual(trace['attempts'][0]['status'], 'EXPIRED')
        self.assertEqual(trace['calls'][0]['status'], 'LATE_RESULT')
        self.assertEqual(trace['calls'][0]['output'], {'late': 'retained'})
        self.assertEqual(trace['results'], [])

    def test_separate_processes_claim_a_case_only_once(self):
        self.record()
        code = ('import json,sys; from pathlib import Path; '
                'from inspectbeforebuy_api.tracking_store import Store; '
                'from inspectbeforebuy_api.agent.repository import AgentRepository; '
                'r=AgentRepository(Store(Path(sys.argv[1]))); '
                'print(json.dumps(r.claim(sys.argv[2])))')
        processes = [subprocess.Popen([sys.executable, '-c', code, str(self.store.root), 'worker-' + str(n)],
            cwd=ROOT, env={**os.environ, 'PYTHONPATH': str(ROOT / 'services/api/src') + os.pathsep + str(ROOT)},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for n in range(6)]
        jobs = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 0, stderr)
            jobs.append(json.loads(stdout))
        claimed = [job for job in jobs if job is not None]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(len(self.repo.trace(claimed[0]['run_id'])['attempts']), 1)

    def test_new_api_and_worker_use_remote_original_with_empty_local_image_cache(self):
        image = ROOT / 'services/app/src/inspectbeforebuy_app/demo_assets/battery_92.png'
        app = create_app(rag_url='http://127.0.0.1:9', vision_url='http://127.0.0.1:9',
                         store=self.store, agent_background=False)
        with TestClient(app) as first:
            response = first.post('/trackers', json={'listing_id': 'remote-recovery', 'seller': 'simulated',
                'title': 'iPhone 13', 'description': 'Battery health 92%', 'is_simulated': True,
                'goals': {'minimum_battery': 90},
                'context': {'inventory': 'single', 'access': 'available', 'power': 'available'},
                'images': [{'data_base64': base64.b64encode(image.read_bytes()).decode(),
                            'view': 'other', 'association': 'seller_asserted_unit'}]})
            self.assertEqual(response.status_code, 201, response.text)
            record = response.json()
        second = Store(self.root / 'second', object_store=self.fixture.backend())
        # Shared metadata with independent disk caches; server-PG execution is
        # covered separately by test_postgres_runtime when a DSN is supplied.
        second.path = self.store.path
        self.assertFalse((second.root / 'attachments').exists())
        worker = Worker(second)
        try:
            self.assertTrue(worker.run_once())
            state = AgentRepository(second).for_tracker(record['tracker_id'])
            self.assertTrue(state['result_fresh'])
            self.assertEqual(state['current_result']['suitability'], 'SUITABLE')
            self.assertEqual(state['model_calls'], 0)
            app = create_app(rag_url='http://127.0.0.1:9', vision_url='http://127.0.0.1:9',
                             store=second, agent_background=False)
            with TestClient(app) as client:
                photo = client.get('/trackers/' + record['tracker_id'] + '/images/' + record['images'][0]['image_id'])
                self.assertEqual(photo.status_code, 200)
                self.assertEqual(photo.content, image.read_bytes())
        finally:
            worker.close()

    def test_migration_preserves_history_bytes_and_budget_and_fences_old_worker(self):
        source = Store(self.root / 'source')
        raw = b'original fixture bytes'
        ref = source.artifacts.put(raw)
        record = source.create({'images': [{'image_id': 'source', 'sha256': ref['sha256']}], 'timeline': []})
        repo = AgentRepository(source)
        job = repo.claim('old-worker')
        self.assertIsNotNone(repo.reserve_model(job, .05, [{'role': 'user', 'content': 'fixture only'}]))
        source_file_hash = digest(source.path.read_bytes())
        report = migrate(source.root, self.store)
        self.assertEqual(report['fenced_executions'], 1)
        self.assertEqual(self.store.get(record['tracker_id']), record)
        self.assertEqual(self.store.history(record['tracker_id']), [record])
        self.assertEqual(self.store.artifacts.read(ref['sha256']), raw)
        restored = self.repo.get(job['run_id'])
        self.assertEqual((restored['model_calls'], restored['reserved_cost_usd']), (1, .05))
        self.assertFalse(self.repo.heartbeat(job))
        self.assertFalse(self.repo.publish(job, record, copy.deepcopy(record), {'suitability': 'SUITABLE'}, []))
        self.assertEqual(self.repo.trace(job['run_id'])['attempts'][0]['status'], 'INTERRUPTED')
        self.assertTrue(compare(source.root, self.store)['matches'])
        self.assertTrue(migrate(source.root, self.store)['replayed'])
        self.assertEqual(digest(source.path.read_bytes()), source_file_hash)

    def test_migration_failure_rolls_back_domain_and_can_resume_from_saved_objects(self):
        source = Store(self.root / 'source')
        ref = source.artifacts.put(b'original')
        record = source.create({'images': [{'image_id': 'source', 'sha256': ref['sha256']}], 'timeline': []})
        with patch.object(self.store, '_bind_images', side_effect=RuntimeError('fixture crash after copying rows')):
            with self.assertRaises(RuntimeError):
                migrate(source.root, self.store)
        self.assertEqual(self.store.list(), [])
        self.assertEqual(self.store.artifacts.read(ref['sha256']), b'original')
        report = migrate(source.root, self.store)
        self.assertTrue(report['verified_before_recovery'])
        self.assertEqual(self.store.get(record['tracker_id']), record)


if __name__ == '__main__':
    unittest.main()
