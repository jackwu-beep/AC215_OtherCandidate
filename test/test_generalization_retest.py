import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.llm import Completion, ModelError, ModelSettings
from scripts import check_generalization_retest as runner
from test.test_investigator import proposal


class GeneralizationRetestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.output = patch.object(runner, 'OUTPUT', self.root)
        self.output.start()
        self.env = patch.dict('os.environ', {'LLM_PROVIDER': 'offline', 'LLM_AUTH_MODE': 'api_key',
            'IBB_DATABASE_URL': '', 'IBB_GCS_BUCKET': '', 'IBB_PROVIDER_BUDGET_DB': ''})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.output.stop()
        self.temp.cleanup()

    def configured(self):
        return ModelSettings('vertex', 'https://aiplatform.googleapis.com/v1/projects/ac215-508614/locations/global/endpoints/openapi',
            'deepseek-ai/deepseek-v4.1-flash-maas', max_output_tokens=4096, auth_mode='adc', google_project='ac215-508614')

    def test_one_call_separates_model_strategy_from_controller_correction(self):
        def received(messages):
            state = json.loads(messages[-1]['content'])
            data = proposal(actions=[{'tool': 'prepare_seller_question', 'params': {
                'check_ids': list(state['checks']), 'question': 'Could you check the battery health of the actual unit?'}}], disposition='WAIT')
            return Completion(data, 'vertex', 'fixture-response', {'completion_tokens': 80}, 'fixture-id')
        with patch.object(runner, 'settings', side_effect=self.configured), patch.object(runner.JsonModel, '_complete', side_effect=received) as model:
            runner.prepare()
            self.assertEqual(runner.run('g01'), 1)
            self.assertEqual(model.call_count, 1)
        report = json.loads((self.root / 'g01.json').read_text())
        self.assertFalse(report['raw_model_proposal']['frozen_score']['passed'])
        self.assertTrue(report['effective_agent_score']['passed'])
        self.assertTrue(report['controller_action_changed'])
        self.assertEqual(report['phase_remaining'], 5)
        self.assertEqual(len(report['trace']['model_requests']), 1)
        self.assertEqual(report['real_platform_sends'], 0)
        baseline = runner.HISTORY / 'g01.json'
        self.assertEqual(report['historical_report_sha256'], hashlib.sha256(baseline.read_bytes()).hexdigest())
        self.assertEqual(report['historical_raw_score'], json.loads(baseline.read_text())['score'])
        with self.assertRaisesRegex(ValueError, 'existing_retest_report'):
            runner.run('g01')

    def test_incomplete_response_counts_and_cannot_be_reported_as_controller_pass(self):
        failure = ModelError('model_output_incomplete', receipt={'provider_request_id': 'fixture-length',
            'usage': {'completion_tokens': 4096}, 'finish_reason': 'length', 'raw_content': '{'})
        with patch.object(runner, 'settings', side_effect=self.configured), patch.object(runner.JsonModel, '_complete', side_effect=failure) as model:
            runner.prepare()
            self.assertEqual(runner.run('g01'), 1)
            self.assertEqual(model.call_count, 1)
        report = json.loads((self.root / 'g01.json').read_text())
        self.assertFalse(report['raw_model_proposal']['frozen_score']['passed'])
        self.assertFalse(report['effective_agent_score']['passed'])
        self.assertEqual(report['after']['status'], 'RESPONSE_INCOMPLETE')
        self.assertFalse(report['after']['result_fresh'])
        self.assertEqual(report['after']['pending_tasks'], [])
        self.assertEqual(report['phase_remaining'], 5)
        self.assertEqual(report['provider_request_id'], 'fixture-length')

    def test_missing_baseline_blocks_before_reserving_or_dispatching(self):
        with patch.object(runner, 'settings', side_effect=self.configured):
            runner.prepare()
            with patch.object(runner, 'HISTORY', self.root / 'missing'), \
                    patch.object(runner.JsonModel, '_complete', side_effect=AssertionError('unexpected_dispatch')) as model:
                with self.assertRaises(FileNotFoundError):
                    runner.run('g01')
        self.assertEqual(model.call_count, 0)
        self.assertEqual(runner.ProviderBudget(self.root / 'provider-budget.sqlite3').remaining, 6)

    def test_committed_baselines_preserve_original_bytes(self):
        manifest = json.loads((runner.HISTORY / 'source-hashes.json').read_text())
        self.assertEqual(set(manifest['files']), {'g01.json', 'g02.json', 'g03.json', 'g04.json', 'g05.json', 'g06.json', 'raw/1-response.json'})
        for name, checksum in manifest['files'].items():
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((runner.HISTORY / name).read_bytes()).hexdigest(), checksum)

    def test_round_limit_blocks_a_fourth_request_even_after_failures(self):
        with patch.object(runner.JsonModel, '_complete', side_effect=ModelError('model_timeout')) as model:
            for index in range(3):
                with self.assertRaisesRegex(ModelError, 'model_timeout'):
                    runner.PhaseModel(self.configured(), 'failure-' + str(index), 1).complete([])
            with self.assertRaisesRegex(ModelError, 'budget_exhausted'):
                runner.PhaseModel(self.configured(), 'fourth', 1).complete([])
            self.assertEqual(model.call_count, 3)
        self.assertEqual(runner.ProviderBudget(self.root / 'provider-budget.sqlite3').remaining, 3)

    def test_phase_limit_blocks_seventh_request(self):
        completion = Completion({}, 'fixture', 'fixture', {}, 'fixture')
        with patch.object(runner.JsonModel, '_complete', return_value=completion) as model:
            for index in range(6):
                runner.PhaseModel(self.configured(), 'case-' + str(index), index // 3 + 1).complete([])
            with self.assertRaisesRegex(ModelError, 'budget_exhausted'):
                runner.PhaseModel(self.configured(), 'seventh', 2).complete([])
            self.assertEqual(model.call_count, 6)
