import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
import json
import os
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
import wave

from fastapi import HTTPException
from fastapi.testclient import TestClient
import httpx

from inspectbeforebuy_api.goal_auth import GoalAuth
from inspectbeforebuy_api.goal_dispatch import GoalDispatcher
from inspectbeforebuy_api.goal_speech import GoalSpeech
from inspectbeforebuy_api.goal_worker_app import create_worker_app
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_store import GoalRepository
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test import test_purchase_goal_store as store_tests
from test import test_purchase_goal_worker as worker_tests


class GoalRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.market = worker_tests.MarketFixture()

    def tearDown(self):
        self.temp.cleanup()

    def worker(self, model=None):
        return GoalWorker(self.store, goal_model=model or worker_tests.GoalFixture(), planner_model=StagingModel(),
            reviewer_model=StagingModel(), market=self.market, sources=FixtureSources([]))

    def test_distinct_owners_really_execute_simultaneously(self):
        barrier = threading.Barrier(2)
        model = worker_tests.GoalFixture()
        original = model.complete
        def complete(messages):
            barrier.wait(timeout=5)
            return original(messages)
        model.complete = complete
        first, second = self.worker(model), self.worker(model)
        a = first.repo.create('alice', {'event_id': 'one', 'request': 'A phone'})
        b = first.repo.create('bob', {'event_id': 'two', 'request': 'A camera'})
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda w: w.run_once(), [first, second]))
        self.assertEqual(results, [True, True])
        self.assertEqual(len(first.repo.requests('alice', a['goal_id'])), 1)
        self.assertEqual(len(first.repo.requests('bob', b['goal_id'])), 1)
        self.assertIsNotNone(first.repo.get('alice', a['goal_id'])['plan'])
        self.assertIsNotNone(first.repo.get('bob', b['goal_id'])['plan'])

    def test_cancellation_during_model_preserves_receipt_without_dispatching_search(self):
        model = worker_tests.GoalFixture()
        worker = self.worker(model)
        goal = worker.repo.create('alice', {'event_id': 'one', 'request': 'A phone'})
        original = model.complete
        def complete(messages):
            GoalService(worker).action('alice', goal['goal_id'], {'event_id': 'cancel', 'expected_revision': 1, 'action': 'cancel'})
            return original(messages)
        model.complete = complete
        worker.run_once()
        self.assertEqual(worker.repo.get('alice', goal['goal_id'])['lifecycle'], 'CANCELLED')
        self.assertEqual(len(worker.repo.requests('alice', goal['goal_id'])), 1)
        self.assertEqual(self.market.searches, [])

    def test_dispatch_is_authenticated_metadata_only_and_named_for_recovery(self):
        worker = self.worker()
        goal = worker.repo.create('alice', {'event_id': 'one', 'request': 'Private buying request'})
        calls = []
        def send(request):
            calls.append(json.loads(request.content))
            return httpx.Response(200, json={'name': 'task'})
        dispatcher = GoalDispatcher(worker.repo, queue='projects/test-project/locations/us-central1/queues/goals',
            target='https://worker.example', account='worker@test-project.iam.gserviceaccount.com', token_provider=lambda: 'fixture', transport=httpx.MockTransport(send))
        dispatcher.dispatch()
        task = calls[0]['task']
        payload = json.loads(base64.b64decode(task['httpRequest']['body']))
        self.assertEqual(set(payload), {'job_id'})
        self.assertNotIn(goal['request'], json.dumps(task))
        old = worker.repo.claim('crashed', lease_seconds=-1)
        dispatcher.dispatch()
        self.assertNotEqual(calls[0]['task']['name'], calls[-1]['task']['name'])

    def test_worker_rejects_public_dispatch_and_duplicates_finish_once(self):
        worker = self.worker()
        worker.repo.create('alice', {'event_id': 'one', 'request': 'A phone'})
        with worker.repo.store.connect() as db:
            identity = db.execute('SELECT id FROM purchase_goal_jobs').fetchone()[0]
        with patch.dict(os.environ, {'IBB_GOAL_INTERNAL_SECRET': 's' * 40, 'IBB_GOAL_INTERNAL_AUTH': 'secret', 'IBB_GOAL_TASK_QUEUE': ''}):
            with TestClient(create_worker_app(worker)) as client:
                self.assertEqual(client.post('/internal/step', json={'job_id': identity}).status_code, 401)
                headers = {'x-ibb-internal-secret': 's' * 40}
                self.assertTrue(client.post('/internal/step', json={'job_id': identity}, headers=headers).json()['processed'])
                self.assertFalse(client.post('/internal/step', json={'job_id': identity}, headers=headers).json()['processed'])

    def test_speech_replay_does_not_resend_or_store_audio(self):
        audio = BytesIO()
        with wave.open(audio, 'wb') as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(16000)
            writer.writeframes(b'\x00\x00' * 16000)
        encoded = base64.b64encode(audio.getvalue()).decode()
        calls = []
        def recognize(request):
            calls.append(request)
            return httpx.Response(200, json={'results': [{'alternatives': [{'transcript': 'At most two hundred dollars'}]}], 'requestId': 'fixture-asr', 'totalBilledTime': '1s'})
        speech = GoalSpeech(self.store, token_provider=lambda: 'fixture', transport=httpx.MockTransport(recognize))
        first = speech.transcribe('alice', 'one', encoded, 'en-US')
        self.assertEqual(speech.transcribe('alice', 'one', encoded, 'en-US'), first)
        self.assertEqual(len(calls), 1)
        with self.store.connect() as db:
            saved = db.execute('SELECT payload FROM purchase_goal_audio').fetchone()[0]
        self.assertNotIn(encoded, saved)

    def test_iap_verifies_signature_expiry_audience_and_identity(self):
        try:
            from cryptography.hazmat.primitives.asymmetric import ec
            from cryptography.hazmat.primitives import serialization
            from google.auth import jwt
            from google.auth.crypt.es256 import ES256Signer
        except ImportError:
            self.skipTest('IAP crypto test add-on is required')
        key = ec.generate_private_key(ec.SECP256R1())
        signer = ES256Signer(key, 'fixture-key')
        public = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        claims = {'iss': 'https://cloud.google.com/iap', 'sub': 'account-one', 'aud': 'fixture-audience', 'iat': int(time.time()), 'exp': int(time.time()) + 60}
        def signed(value):
            return jwt.encode(signer, value, header={'alg': 'ES256'}).decode()
        with patch.dict(os.environ, {'IBB_GOAL_AUTH_MODE': 'iap', 'IBB_GOAL_IAP_AUDIENCE': 'fixture-audience'}):
            auth = GoalAuth()
        with patch('inspectbeforebuy_api.goal_auth.httpx.request', return_value=httpx.Response(200, json={'fixture-key': public})):
            owner = auth(SimpleNamespace(headers={'x-goog-iap-jwt-assertion': signed(claims)}))
            self.assertTrue(owner.startswith('user_'))
            for bad in [{**claims, 'aud': 'other'}, {**claims, 'exp': int(time.time()) - 300}, {**claims, 'iss': 'other'}]:
                with self.assertRaises(HTTPException):
                    auth(SimpleNamespace(headers={'x-goog-iap-jwt-assertion': signed(bad)}))


@unittest.skipUnless(os.getenv('IBB_TEST_POSTGRES_URL'), 'Requires isolated PostgreSQL test database')
class PostgreSQLGoalStoreTests(store_tests.GoalStoreTests):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.schema = 'ibb_goal_test_' + uuid4().hex[:16]
        self.store = Store(self.temp.name, database_url=os.environ['IBB_TEST_POSTGRES_URL'], database_schema=self.schema)
        self.repo = GoalRepository(self.store)

    def test_goal_cutover_preserves_private_state_receipts_and_fences_jobs(self):
        from inspectbeforebuy_api.storage_migration import compare, migrate
        with tempfile.TemporaryDirectory() as source_root:
            source = GoalRepository(Store(source_root))
            goal = source.create('alice', {'event_id': 'one', 'request': 'A phone'})
            source.preference('alice', 'phone', 0, 'Small phones preferred', 'one')
            old = source.claim('old')
            identity, _ = source.reserve_request(old, 'unknown-slot', [], {})
            source.receipt(identity, 'UNKNOWN', {'reason': 'model_timeout'})
            migrate(source_root, self.store)
            self.assertTrue(compare(source_root, self.store)['matches'])
            self.assertEqual(self.repo.get('alice', goal['goal_id']), source.get('alice', goal['goal_id']))
            self.assertEqual(self.repo.requests('alice', goal['goal_id'])[0]['status'], 'UNKNOWN')
            self.assertFalse(self.repo.finish(old))
            current = self.repo.claim('new')
            self.assertGreater(current['generation'], old['generation'])
            self.assertEqual(self.repo.preferences('bob'), [])

    def tearDown(self):
        import psycopg2
        with closing(psycopg2.connect(os.environ['IBB_TEST_POSTGRES_URL'])) as raw:
            with raw:
                with raw.cursor() as cursor:
                    cursor.execute('DROP SCHEMA "' + self.schema + '" CASCADE')
        self.temp.cleanup()


@unittest.skipUnless(os.getenv('IBB_TEST_POSTGRES_URL'), 'Requires isolated PostgreSQL test database')
class PostgreSQLGoalWorkerTests(worker_tests.GoalWorkerTests):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.schema = 'ibb_goal_test_' + uuid4().hex[:16]
        self.store = Store(self.temp.name, database_url=os.environ['IBB_TEST_POSTGRES_URL'], database_schema=self.schema)
        self.market = worker_tests.MarketFixture()
        self.worker = GoalWorker(self.store, goal_model=worker_tests.GoalFixture(), planner_model=StagingModel(),
            reviewer_model=StagingModel(), market=self.market, sources=FixtureSources([]))
        self.repo = self.worker.repo

    tearDown = PostgreSQLGoalStoreTests.tearDown

    def test_provider_cooldown_is_shared_across_worker_instances_and_owners(self):
        goal = self.repo.create('alice', {'event_id': 'cooldown', 'request': 'A phone'})
        self.repo.create('bob', {'event_id': 'other', 'request': 'A camera'})
        config = self.worker.goal_model.settings.execution_config()
        until = self.repo.defer_provider(config)
        other = GoalRepository(self.store)
        with self.store.connect() as db:
            self.assertEqual(other.backoff_until(db, config), until)
        self.assertIsNone(other.claim('second', provider_configs={'goal': config}))
        self.assertEqual(other.requests('alice', goal['goal_id']), [])
        with self.store.connect() as db:
            db.execute('UPDATE purchase_goal_provider_backoff SET until_at=0')
        self.assertIsNotNone(other.claim('after-cooldown', provider_configs={'goal': config}))
