import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.llm import ModelError
from inspectbeforebuy_api.purchase_goal_worker import goal_role_settings
from scripts import check_goal_memory_five as runner


class GoalMemoryFiveTests(unittest.TestCase):
    def test_five_call_fixture_checks_rejection_correction_recall_and_price_revocation(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(runner.base, 'allowance', side_effect=AssertionError('fixture_read_live_ledger')), \
                patch.object(runner, 'budget_status', side_effect=AssertionError('fixture_read_live_ledger')):
            report = runner.run(Path(folder), fixture=True)
            frozen = json.loads((Path(folder) / 'freeze.json').read_text())
        self.assertTrue(report['passed'], report['checks'])
        self.assertEqual(report['provider_requests'], 0)
        self.assertIsNone(report['original_allowance_after'])
        self.assertIsNone(frozen['budget_before'])
        self.assertIsNone(frozen['ledger'])
        self.assertEqual(report['role_calls'], {'goal': 1, 'planner': 1, 'reviewer': 3})
        self.assertTrue(report['checks']['negative_observation_withheld'])
        self.assertTrue(report['checks']['correction_recalled'])
        self.assertTrue(report['checks']['new_workers_recovered_correction_context'])
        self.assertTrue(report['checks']['price_change_revokes'])
        self.assertEqual(report['recommendation_recall'], 1.0)
        self.assertEqual(len(report['role_receipts']), 5)
        self.assertTrue(all(r['status'] == 'SUCCEEDED' for r in report['role_receipts']))

    def test_three_call_fixture_does_not_read_a_live_ledger(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(runner.base, 'allowance', side_effect=AssertionError('fixture_read_live_ledger')):
            report = runner.base.run(Path(folder), fixture=True)
            frozen = json.loads((Path(folder) / 'freeze.json').read_text())
        self.assertTrue(report['passed'], report['checks'])
        self.assertEqual(report['provider_requests'], 0)
        self.assertIsNone(report['original_allowance_after'])
        self.assertIsNone(frozen['budget_before'])

    def test_missing_live_ledger_still_fails_closed(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runner.base, 'GLOBAL_LEDGER', Path(folder) / 'missing.sqlite3'):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'unable to open database'):
                runner.base.allowance()
            self.assertFalse(runner.base.GLOBAL_LEDGER.exists())

    def test_goal_role_timeout_profile_preserves_explicit_overrides_and_offline(self):
        with patch.dict(os.environ, {'IBB_ENV_FILE': '/dev/null', 'LLM_PROVIDER': 'offline', 'LLM_TIMEOUT_SECONDS': '90'}, clear=True):
            self.assertEqual(goal_role_settings('planner').timeout, 180)
            self.assertEqual(goal_role_settings('reviewer').timeout, 90)
            with patch.dict(os.environ, {'LLM_PROVIDER': 'openai_compatible', 'LLM_API_KEY': 'fixture',
                    'LLM_MODEL': 'fixture', 'LLM_BASE_URL': 'https://model.invalid', 'LLM_PLANNER_TIMEOUT_SECONDS': '45'}):
                self.assertEqual(goal_role_settings('planner').timeout, 45)
                with patch.dict(os.environ, {'LLM_PROVIDER': 'offline'}):
                    self.assertEqual(goal_role_settings('planner').provider, 'offline')

    def test_new_allowance_requires_explicit_authorization_and_never_resets(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runner, 'LEDGER', Path(folder) / 'budget.sqlite3'):
            with self.assertRaisesRegex(ValueError, 'authorization_required'):
                runner.FiveCallCampaign(folder, fixture=False)
            self.assertFalse(runner.LEDGER.exists())
            self.assertEqual(runner.budget_status(), {'authorized': 5, 'used': 0, 'remaining': 5})

    def test_fixture_sixth_call_is_blocked_without_dispatch(self):
        with tempfile.TemporaryDirectory() as folder:
            campaign = runner.FiveCallCampaign(folder, fixture=True)
            packet = [{'role': 'user', 'content': json.dumps({'goal_working_memory':
                {'context_id': 'fixture', 'requirements_revision': 2, 'focus_candidate_id': None}})}]
            model = campaign.model('goal')
            model.complete(packet)
            with self.assertRaisesRegex(ModelError, 'campaign_cap'):
                model.complete(packet)
            self.assertEqual(campaign.used['goal'], 1)

    def test_native_completion_gate_rejects_any_unknown_among_five_roles(self):
        requests = [{'config': {'role': role, 'requirements_revision': 2}, 'status': 'SUCCEEDED',
            'output': {'telemetry': {'origin': 'live_provider', 'dispatched': True}}} for role in ('goal', 'planner', 'reviewer', 'reviewer', 'reviewer')]
        checks = runner.base.completion_checks(requests, revision=2, fixture=False, role_caps=runner.CAPS)
        self.assertTrue(all(checks.values()))
        requests[3]['status'] = 'UNKNOWN'
        checks = runner.base.completion_checks(requests, revision=2, fixture=False, role_caps=runner.CAPS)
        self.assertFalse(checks['all_three_roles_succeeded'])
        self.assertFalse(checks['no_unresolved_provider_outcomes'])

    def test_failed_goal_returns_failed_report_without_spending_followup_calls(self):
        original = runner.FiveCallCampaign.model
        def model(campaign, role):
            wrapped = original(campaign, role)
            if role == 'goal':
                complete = wrapped.complete
                def fail(packet):
                    complete(packet)
                    raise ModelError('model_http_429')
                wrapped.complete = fail
            return wrapped
        with tempfile.TemporaryDirectory() as folder, patch.object(runner.FiveCallCampaign, 'model', model):
            report = runner.run(Path(folder), fixture=True)
        self.assertFalse(report['passed'])
        self.assertEqual(report['role_calls'], {'goal': 1, 'planner': 0, 'reviewer': 0})
        self.assertEqual(report['new_budget_after']['remaining'], 4)
