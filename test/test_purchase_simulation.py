from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from inspectbeforebuy_api.llm import JsonModel, ModelError, ModelSettings
from inspectbeforebuy_api.simulation import AdvanceLimits, EpisodeRunner, ModelBudget, PurchaseAgentAdapter, load_scenario

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'test/fixtures/purchase_simulation/v1.json'


def fixture_model():
    requests = []
    def handle(request):
        body = json.loads(request.content)
        requests.append(body['messages'])
        public = json.loads(body['messages'][-1]['content'])
        if 'plan_context' not in public:
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': '{"budget_probe":true}'}}]})
        options = public['candidates']
        skill = next(s for s in public['skills'] if options[0]['field'] in s['fields'])
        data = {**public['plan_context'], 'plan_id': 'fixture_plan', 'reason': 'Request missing evidence.', 'nodes': [
            {'id': 'inspect', 'kind': 'skill', 'name': skill['name'], 'version': skill['version'],
             'params': {'candidate_ids': [options[0]['candidate_id']]}, 'depends_on': []},
            {'id': 'collect', 'kind': 'tool', 'name': 'collect_evidence_actions', 'version': '1',
             'params': {'groups': [{'$ref': 'inspect.candidate_ids'}]}, 'depends_on': ['inspect']}]}
        return httpx.Response(200, headers={'x-request-id': 'fixture-' + str(len(requests))}, json={
            'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(data)}}],
            'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120}})
    model = JsonModel(ModelSettings('deepseek', 'https://api.deepseek.com', 'fixture-model', 'fixture-token'),
                      transport=httpx.MockTransport(handle))
    return ModelBudget(model), requests


class PurchaseSimulationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def episode(self, name, *, model=None, order=None, reply=None, crash=False, root=None, **kwargs):
        scenario = load_scenario(FIXTURE, name, order=order, reply=reply)
        with PurchaseAgentAdapter(root or self.root / 'case', model) as adapter:
            runner = EpisodeRunner(adapter, scenario, require_model=model is not None,
                                   crash_before_plan=crash, **kwargs)
            result = runner.run()
            trace, state = adapter.export_trace(runner.case_id), adapter.observe(runner.case_id)
        return result, trace, state

    def test_purchase_both_response_orders_use_real_ocr_and_one_human_review(self):
        for order in ('human_first', 'seller_first'):
            with self.subTest(order=order):
                result, trace, state = self.episode('case_a', order=order, root=self.root / order)
                self.assertEqual(result['status'], 'passed')
                self.assertEqual(result['lifecycle'], 'PURCHASED')
                self.assertEqual(result['model_calls'], 0)
                self.assertTrue(result['checks']['parallel_waits'])
                self.assertTrue(result['checks']['other_wait_preserved'])
                self.assertTrue(result['checks']['real_ocr'])
                self.assertEqual(result['restart_stages'], ['initial_without_evidence', 'waiting', 'open_recommendation', 'closed'])

    def test_natural_and_bare_battery_update_decline_with_history(self):
        for reply in ('sentence', 'bare'):
            with self.subTest(reply=reply):
                result, trace, state = self.episode('case_b', reply=reply, root=self.root / reply)
                self.assertEqual(result['status'], 'passed')
                self.assertEqual(result['lifecycle'], 'DECLINED')
                self.assertTrue(result['checks']['natural_update_preserves_history'])
                self.assertFalse(state['record']['observations'])

    def test_provider_contract_runs_both_scenarios_and_keeps_private_context_out(self):
        model, requests = fixture_model()
        for index, name in enumerate(('case_a', 'case_b')):
            result, trace, state = self.episode(name, model=model, root=self.root / str(index))
            self.assertEqual(result['status'], 'passed')
            self.assertEqual(result['model_calls'], 1)
            self.assertEqual(result['model_responses'][0]['mode'], 'model')
            self.assertTrue(result['checks']['private_context_isolated'])
        self.assertEqual(len(requests), 2)
        for messages in requests:
            wire = json.dumps(messages)
            self.assertNotIn('WORLD_ONLY_', wire)
            self.assertNotIn('EXPECTED_ONLY_', wire)
            self.assertNotIn('hidden_facts', wire)
            self.assertNotIn('world_state', wire)
            self.assertNotIn('case_a', wire)
            self.assertNotIn('case_b', wire)
            public = json.loads(messages[-1]['content'])
            self.assertEqual(public['seller_messages'], [])
            battery = next(f for f in public['required_findings'] if f['field'] == 'battery_capacity_pct')
            self.assertEqual(battery['declared_value'], 92)
            self.assertIsNone(battery['observed_value'])
            self.assertNotIn('87 percent', wire)
            self.assertNotIn('Here is the Battery Health screenshot', wire)
        self.assertNotIn('fixture-token', json.dumps(trace))

    def test_expired_claim_and_restart_recover_into_model_planning(self):
        model, requests = fixture_model()
        result, trace, state = self.episode('case_a', model=model, crash=True, order='seller_first')
        self.assertEqual(result['status'], 'passed')
        self.assertTrue(result['checks']['expired_execution_recovered'])
        self.assertEqual(result['model_calls'], len(requests))
        self.assertEqual(result['model_calls'], 1)
        self.assertEqual(state['run']['reserved_cost_usd'], .05)

    def test_repeatability_compares_business_trajectory_not_random_ids(self):
        one, _, _ = self.episode('case_a', root=self.root / 'one')
        two, _, _ = self.episode('case_a', root=self.root / 'two')
        self.assertNotEqual(one['case_id'], two['case_id'])
        self.assertEqual(one['timeline'], two['timeline'])
        self.assertEqual(one['checks'], two['checks'])

    def test_observe_and_trace_are_read_only_before_first_execution(self):
        scenario = load_scenario(FIXTURE, 'case_b')
        model, requests = fixture_model()
        with PurchaseAgentAdapter(self.root, model) as adapter:
            case = adapter.start_case(scenario.public_input)
            state, trace = adapter.observe(case), adapter.export_trace(case)
            for _ in range(3):
                self.assertEqual(adapter.observe(case), state)
                self.assertEqual(adapter.export_trace(case), trace)
            self.assertEqual(requests, [])
            self.assertEqual(state['run']['phase'], 'QUEUED')

    def test_limits_stop_before_execution_and_no_progress_is_bounded(self):
        scenario = load_scenario(FIXTURE, 'case_b')
        model, requests = fixture_model()
        with PurchaseAgentAdapter(self.root, model) as adapter:
            case = adapter.start_case(scenario.public_input)
            self.assertEqual(adapter.advance(case, AdvanceLimits(max_steps=0))['stop_reason'], 'step_limit')
            self.assertEqual(adapter.advance(case, AdvanceLimits(max_model_calls=0))['stop_reason'], 'model_call_limit')
            self.assertEqual(requests, [])
            with patch.object(adapter.app.state.purchase_agent, 'run_once', return_value=True) as worker:
                result = adapter.advance(case, AdvanceLimits(max_no_progress=2))
                self.assertEqual(result['stop_reason'], 'no_progress')
                self.assertEqual(worker.call_count, 2)

    def test_episode_turn_limit_does_not_force_a_purchase_decision(self):
        result, _, state = self.episode('case_a', max_turns=1)
        self.assertEqual(result['status'], 'turn_limit')
        self.assertEqual(state['run']['lifecycle'], 'OPEN')
        self.assertNotEqual(result['suitability'], 'SUITABLE')
        self.assertNotIn('evidence_invalidates_immediately', result['checks'])

    def test_nonresponsive_world_stops_without_closing_or_idle_worker_calls(self):
        scenario = load_scenario(FIXTURE, 'case_b')
        with PurchaseAgentAdapter(self.root) as adapter:
            runner = EpisodeRunner(adapter, scenario, max_no_progress=2)
            with patch.object(runner.world, 'next_event', return_value=None):
                result = runner.run()
            self.assertEqual(result['status'], 'no_progress')
            self.assertEqual(result['lifecycle'], 'OPEN')
            self.assertEqual(len(adapter.export_trace(runner.case_id)['results']), 1)

    def test_worker_true_with_failed_execution_is_not_accepted_as_success(self):
        scenario = load_scenario(FIXTURE, 'case_b')
        with PurchaseAgentAdapter(self.root) as adapter:
            runner = EpisodeRunner(adapter, scenario)
            original = adapter._open
            def open_failed():
                original()
                adapter.app.state.purchase_agent.executor.execute = lambda job: (_ for _ in ()).throw(RuntimeError('fixture failure'))
            with patch.object(adapter, '_open', side_effect=open_failed):
                with self.assertRaisesRegex(AssertionError, 'worker failed'):
                    runner.run()
            self.assertEqual(adapter.observe(runner.case_id)['run']['lifecycle'], 'OPEN')

    def test_fallback_is_rejected_by_model_acceptance(self):
        model, requests = fixture_model()
        with patch.object(model.model, 'complete', side_effect=ModelError('fixture_provider_failure')):
            with self.assertRaisesRegex(AssertionError, 'fallback'):
                self.episode('case_b', model=model)

    def test_model_budget_caps_round_before_fourth_provider_request(self):
        model, requests = fixture_model()
        messages = [{'role': 'user', 'content': json.dumps({'candidates': [{'candidate_id': 'gap:battery_capacity_pct'}]})}]
        for _ in range(3):
            model.complete(messages)
        with self.assertRaisesRegex(ModelError, 'simulation_model_call_limit'):
            model.complete(messages)
        self.assertEqual(len(requests), 3)
        self.assertEqual(model.remaining, 0)

    def test_concurrent_model_budget_cannot_exceed_three_calls(self):
        model, requests = fixture_model()
        messages = [{'role': 'user', 'content': json.dumps({'candidates': [{'candidate_id': 'gap:battery_capacity_pct'}]})}]
        def call(_):
            try:
                model.complete(messages)
                return True
            except ModelError:
                return False
        with ThreadPoolExecutor(max_workers=8) as pool:
            successes = list(pool.map(call, range(16)))
        self.assertEqual(sum(successes), 3)
        self.assertEqual(len(requests), 3)

    def test_wrong_recommendation_cannot_be_hidden_by_closing_the_task(self):
        scenario = load_scenario(FIXTURE, 'case_a')
        scenario.world_state['human_choice'] = 'crack'
        with PurchaseAgentAdapter(self.root) as adapter:
            runner = EpisodeRunner(adapter, scenario)
            with self.assertRaisesRegex(AssertionError, 'refusing simulated decision'):
                runner.run()
            self.assertEqual(adapter.observe(runner.case_id)['run']['lifecycle'], 'OPEN')

    def test_adapter_refuses_existing_non_simulation_data_and_multiple_cases(self):
        original = self.root / 'keep.txt'
        original.write_text('existing data')
        with self.assertRaisesRegex(ValueError, 'empty or existing simulation'):
            PurchaseAgentAdapter(self.root)
        self.assertEqual(original.read_text(), 'existing data')
        scenario = load_scenario(FIXTURE, 'case_b')
        with PurchaseAgentAdapter(self.root / 'isolated') as adapter:
            adapter.start_case(scenario.public_input)
            with self.assertRaisesRegex(ValueError, 'one isolated case'):
                adapter.start_case(scenario.public_input)

    def test_only_labelled_simulation_and_current_public_fields_are_accepted(self):
        scenario = load_scenario(FIXTURE, 'case_b')
        with PurchaseAgentAdapter(self.root) as adapter:
            with self.assertRaises(ValueError):
                adapter.start_case({**scenario.public_input, 'is_simulated': False})
            with self.assertRaises(ValueError):
                adapter.start_case({**scenario.public_input, 'use_llm': True})
            with self.assertRaises(httpx.HTTPStatusError) as caught:
                adapter.start_case({**scenario.public_input, 'world_state': scenario.world_state})
            self.assertEqual(caught.exception.response.status_code, 422)


if __name__ == '__main__':
    unittest.main()
