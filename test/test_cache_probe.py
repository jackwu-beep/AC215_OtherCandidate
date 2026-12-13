from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from inspectbeforebuy_api.eval10.budget import BudgetError, EvalBudget, MODEL
from inspectbeforebuy_api.eval10.cache_probe import CaptureTransport, packets, run_probe
from inspectbeforebuy_api.llm import JsonModel, ModelSettings


ARCHIVE = Path(__file__).resolve().parents[1] / 'docs/evidence/eval10-screen-claim-20261116/D004-model-requests.json'


class CacheProbeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.clock = 1000
        self.budget = EvalBudget(Path(self.temp.name) / 'campaign.sqlite3', clock=lambda: self.clock)
        self.budget.initialize()
        base = ModelSettings(provider='vertex', model=MODEL, google_project='fixture-project', auth_mode='adc')
        self.settings = replace(base, base_url=base.vertex_base())

    def tearDown(self):
        self.temp.cleanup()

    def test_time_gate_and_four_attempt_limit_preserve_formal_lock(self):
        messages = [{'role': 'user', 'content': 'Return JSON'}]
        with self.assertRaisesRegex(BudgetError, 'ten_hour_hold'):
            self.budget.reserve(self.settings, messages, 'cache_probe', 'test')
        self.clock += 36001
        for _ in range(4):
            identity = self.budget.reserve(self.settings, messages, 'cache_probe', 'test')
            self.budget.settle(identity, dispatched=False)
        with self.assertRaisesRegex(BudgetError, 'cache_probe_budget_exhausted'):
            self.budget.reserve(self.settings, messages, 'cache_probe', 'test')
        self.assertFalse(self.budget.status()['formal_enabled'])

    def test_unknown_cost_reservations_count_toward_three_cent_cap(self):
        self.clock += 36001
        with self.budget.connect() as db:
            db.execute('INSERT INTO requests(phase,label,status,ceiling,charged,created) VALUES(?,?,?,?,?,?)',
                ('cache_probe', 'prior', 'UNKNOWN', 30_000_000, None, self.clock))
        with self.assertRaisesRegex(BudgetError, 'cache_probe_budget_exhausted'):
            self.budget.reserve(self.settings, [{'role': 'user', 'content': 'Return JSON'}], 'cache_probe', 'test')

    def test_identical_pair_hashes_raw_capture_rates_and_cost_math(self):
        self.clock += 36001
        calls = []
        def factory(settings, capture):
            def handle(request):
                body = json.loads(request.content)
                capture['request_body'] = body
                calls.append(body)
                self.assertEqual(body['max_tokens'], 64)
                index = len(calls)
                total = 6000 if index <= 2 else 5800
                usage = {'prompt_tokens': total, 'completion_tokens': 6,
                    'prompt_tokens_details': {'cached_tokens': 4096 if index % 2 == 0 else 0}}
                payload = {'choices': [{'finish_reason': 'stop', 'message': {'content': '{"status":"OK"}'}}], 'usage': usage}
                capture['response_body'] = payload
                return httpx.Response(200, json=payload)
            return JsonModel(settings, token_provider=lambda: 'fixture-token', transport=httpx.MockTransport(handle))
        summary = run_probe(self.budget, self.settings, ARCHIVE, Path(self.temp.name) / 'probe', model_factory=factory, pause=lambda _: None)
        self.assertTrue(summary['complete'])
        rows = summary['rows']
        self.assertEqual(rows[0]['messages_sha256'], rows[1]['messages_sha256'])
        self.assertEqual(rows[2]['messages_sha256'], rows[3]['messages_sha256'])
        self.assertNotEqual(rows[0]['messages_sha256'], rows[2]['messages_sha256'])
        self.assertAlmostEqual(rows[1]['cache_hit_rate'], 4096 / 6000)
        self.assertAlmostEqual(rows[1]['cache_adjusted_estimate_usd'], (1904 * .3 + 4096 * .03 + 6 * 1.2) / 1_000_000)
        self.assertNotIn('Authorization', json.dumps(summary))
        self.assertEqual(len(summary['budget_after']['requests']), 4)
        self.assertFalse(summary['budget_after']['formal_enabled'])

    def test_input_states_are_equal_and_variants_have_isolated_prefixes(self):
        variants = packets(ARCHIVE, 'fixture-nonce')
        self.assertEqual(json.loads(variants['before'][-2]['content']), json.loads(variants['after'][-2]['content']))
        self.assertNotEqual(variants['before'][0]['content'].split('\n')[0], variants['after'][0]['content'].split('\n')[0])

    def test_capture_keeps_provider_json_and_omits_auth_and_cookies(self):
        capture = {}
        request = httpx.Request('POST', 'https://fixture.invalid/chat/completions', json={'messages': []},
            headers={'Authorization': 'Bearer SECRET'})
        response = httpx.Response(200, json={'usage': {'prompt_tokens': 5000}},
            headers={'set-cookie': 'SECRET-COOKIE', 'x-request-id': 'provider-1'})
        transport = CaptureTransport(capture)
        try:
            with patch.object(httpx.HTTPTransport, 'handle_request', return_value=response):
                transport.handle_request(request)
        finally:
            transport.close()
        self.assertEqual(capture['response_body']['usage']['prompt_tokens'], 5000)
        self.assertEqual(capture['response_headers']['x-request-id'], 'provider-1')
        self.assertNotIn('SECRET', json.dumps(capture))

    def test_exhausted_probe_stops_before_a_fifth_network_call(self):
        self.clock += 36001
        for _ in range(4):
            identity = self.budget.reserve(self.settings, [{'role': 'user', 'content': 'Return JSON'}], 'cache_probe', 'prior')
            self.budget.settle(identity, dispatched=False)
        def factory(settings, capture):
            return JsonModel(settings, token_provider=lambda: self.fail('auth_must_not_run'),
                transport=httpx.MockTransport(lambda request: self.fail('network_must_not_run')))
        summary = run_probe(self.budget, self.settings, ARCHIVE, Path(self.temp.name) / 'stopped', model_factory=factory)
        self.assertFalse(summary['complete'])
        self.assertEqual(summary['stopped'], 'cache_probe_budget_exhausted')
        self.assertEqual(summary['rows'], [])
