from dataclasses import replace
import json
import tempfile
import unittest

import httpx

from inspectbeforebuy_api.goal_planner import GoalModel
from inspectbeforebuy_api.llm import JsonModel, ModelError, ModelSettings
from inspectbeforebuy_api.purchase_goal_store import GoalRepository
from inspectbeforebuy_api.tracking_store import Store


class ProviderBackoffTests(unittest.TestCase):
    def test_http_200_error_envelope_is_rate_limit_with_request_id_and_no_retry(self):
        calls = []
        def response(request):
            calls.append(request)
            return httpx.Response(200, json={'error': 'The request is throttled due to too many concurrent requests.', 'id': 'provider-one'})
        settings = ModelSettings(provider='openai', model='fixture', base_url='https://provider.invalid/v1', api_key='fixture')
        model = JsonModel(settings, transport=httpx.MockTransport(response))
        with self.assertRaises(ModelError) as caught:
            model.complete([])
        self.assertEqual(str(caught.exception), 'model_rate_limited')
        self.assertEqual(caught.exception.receipt['provider_request_id'], 'provider-one')
        self.assertEqual(len(calls), 1)

    def test_shared_cooldown_preserves_other_owner_allowance_and_cached_success(self):
        with tempfile.TemporaryDirectory() as root:
            repo = GoalRepository(Store(root))
            a = repo.create('alice', {'event_id': 'a', 'request': 'A phone'})
            b = repo.create('bob', {'event_id': 'b', 'request': 'A camera'})
            config = ModelSettings(provider='openai', model='fixture', base_url='https://provider.invalid/v1', api_key='fixture').execution_config()
            a_job = repo.claim('worker')
            repo.reserve_request(a_job, 'known-failure', [], config)
            repo.defer_provider(config)
            repo.finish(a_job)
            self.assertIsNone(repo.claim('second', provider_configs={'goal': config}))
            self.assertEqual(repo.requests('bob', b['goal_id']), [])
            b_job = repo.claim('administrative-test')
            with self.assertRaises(ModelError):
                repo.reserve_request(b_job, 'new-slot', [], config)
            self.assertEqual(repo.requests('bob', b['goal_id']), [])
            with repo.store.connect() as db:
                db.execute('UPDATE purchase_goal_provider_backoff SET until_at=0')
            identity, old = repo.reserve_request(b_job, 'new-slot', [], config)
            self.assertIsNone(old)
            repo.receipt(identity, 'SUCCEEDED', {'data': {'saved': True}})
            repo.defer_provider(config)
            same, saved = repo.reserve_request(b_job, 'new-slot', [], config)
            self.assertEqual(identity, same)
            self.assertEqual(saved['output']['data'], {'saved': True})
