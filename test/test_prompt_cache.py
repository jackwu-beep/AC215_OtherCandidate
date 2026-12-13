from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

import httpx

from inspectbeforebuy_api.cache_usage import cache_fields
from inspectbeforebuy_api.eval10.budget import EvalBudget, MODEL
from inspectbeforebuy_api.eval10.cache_report import common_prefix, packet_report
from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.observability import usage_fields
from inspectbeforebuy_api.prompt_layout import state_json


class PromptCacheTests(unittest.TestCase):
    def test_compaction_preserves_quotes_types_arrays_and_thresholds(self):
        state = {'product': {'subject': 'unit-a'}, 'evidence': [{'text': '  最大容量 90%\n current unit  ', 'value': 90}],
            'intent': {'requirements': [{'operator': 'gt', 'target': 90}, {'operator': 'between', 'target': [90, 95]}]},
            'checks': {'check-b': {'expected_boolean': False}, 'check-a': {'expected_boolean': True}},
            'counters': {'model_calls': 2}, 'goal_working_memory': {'context_id': 'context-2'}}
        self.assertEqual(json.loads(state_json(state)), state)
        self.assertEqual(state_json(state), state_json(dict(reversed(list(state.items())))))

    def test_stable_prefix_precedes_candidate_and_volatile_state_without_reusing_answers(self):
        intent = {'use': 'Choose a phone within the current buyer requirements. ' * 30}
        first = {'product': {'subject': 'unit-a'}, 'intent': intent, 'counters': {'calls': 1},
            'goal_working_memory': {'context_id': 'context-a'}}
        second = {**first, 'product': {'subject': 'unit-b'}, 'counters': {'calls': 2},
            'goal_working_memory': {'context_id': 'context-b'}}
        old = common_prefix(json.dumps(first), json.dumps(second))
        new = common_prefix(state_json(first), state_json(second))
        self.assertGreater(new, old + 1000)
        self.assertNotEqual(state_json(first), state_json(second))

    def test_all_thirteen_archived_requests_preserve_state_and_reduce_bytes_offline(self):
        directory = Path(__file__).resolve().parents[1] / 'docs/evidence/eval10-screen-claim-20261116'
        report = packet_report(directory)
        self.assertEqual(report['requests'], 13)
        self.assertEqual(report['paid_calls'], 0)
        self.assertTrue(all(row['same_state'] for row in report['rows']))
        self.assertLess(report['after_bytes'], report['before_bytes'])
        self.assertIsNone(report['actual_cache_savings_usd'])

    def test_missing_counts_are_unknown_and_explicit_zero_is_a_measured_miss(self):
        for usage in (None, {}, {'prompt_tokens': 100, 'prompt_tokens_details': None}):
            self.assertEqual(cache_fields(usage)['cache_usage_status'], 'unreported')
            self.assertIsNone(cache_fields(usage)['cache_hit_tokens'])
        value = cache_fields({'prompt_tokens': 100, 'prompt_tokens_details': {'cached_tokens': 0}})
        self.assertEqual(value, {'cache_usage_status': 'reported', 'cache_hit_tokens': 0, 'cache_miss_tokens': 100})

    def test_provider_cache_counters_are_normalized_and_logged(self):
        for fields in ({'prompt_cache_hit_tokens': 64, 'prompt_cache_miss_tokens': 36},
                {'prompt_tokens_details': {'cached_tokens': 64}},
                {'provider_usage_metadata': {'cachedContentTokenCount': 64}},
                {'extra_properties': {'google': {'cachedContentTokenCount': 64}}}):
            usage = {'prompt_tokens': 100, 'completion_tokens': 5, **fields}
            self.assertEqual(cache_fields(usage)['cache_hit_tokens'], 64)
            self.assertEqual(usage_fields(usage)['cache_miss_tokens'], 36)

    def test_invalid_and_conflicting_counters_never_claim_savings(self):
        for value in (-1, 101, True, '64', [], None):
            usage = {'prompt_tokens': 100, 'prompt_cache_hit_tokens': value}
            self.assertEqual(cache_fields(usage)['cache_usage_status'], 'invalid')
            self.assertIsNone(cache_fields(usage)['cache_hit_tokens'])
        for extra in ({'prompt_tokens_details': {'cached_tokens': 1}}, {'prompt_cache_miss_tokens': 1}):
            self.assertEqual(cache_fields({'prompt_tokens': 100, 'prompt_cache_hit_tokens': 64, **extra})['cache_usage_status'], 'invalid')

    def test_vertex_metadata_survives_the_completion_boundary(self):
        body = {'choices': [{'message': {'content': '{"status":"OK"}'}, 'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': 100, 'completion_tokens': 5}, 'usageMetadata': {'cachedContentTokenCount': 64}}
        model = JsonModel(ModelSettings('openai_compatible', 'https://fixture.invalid', 'fixture', 'fixture'),
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)))
        answer = model.complete([{'role': 'user', 'content': 'Return JSON'}])
        self.assertEqual(cache_fields(answer.usage)['cache_hit_tokens'], 64)

    def test_cache_observation_does_not_reduce_the_hard_budget_charge(self):
        with tempfile.TemporaryDirectory() as folder:
            budget = EvalBudget(Path(folder) / 'campaign.sqlite3')
            budget.initialize()
            base = ModelSettings(provider='vertex', model=MODEL, google_project='fixture-project', auth_mode='adc', max_output_tokens=256)
            identity = budget.reserve(replace(base, base_url=base.vertex_base()), [{'role': 'user', 'content': 'Return JSON'}], 'smoke', 'fixture')
            budget.settle(identity, usage={'prompt_tokens': 1000, 'completion_tokens': 200,
                'prompt_tokens_details': {'cached_tokens': 900}})
            status = budget.status()
            self.assertEqual(status['charged_usd'], .00054)
            self.assertEqual(status['requests'][0]['usage']['cache_hit_tokens'], 900)
            self.assertFalse(status['formal_enabled'])
