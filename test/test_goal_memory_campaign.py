from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.llm import ModelError
from inspectbeforebuy_api.staging import StagingModel
from scripts import check_goal_working_memory_live as campaign


class GoalMemoryCampaignTests(unittest.TestCase):
    def setUp(self):
        budget = patch.object(campaign, 'allowance', return_value={'authorized': 30, 'used': 28, 'remaining': 2})
        budget.start()
        self.addCleanup(budget.stop)

    def test_fixture_campaign_checks_positive_recall_and_current_price_withdrawal(self):
        before = campaign.allowance()
        with tempfile.TemporaryDirectory() as folder:
            report = campaign.run(Path(folder), fixture=True)
            self.assertTrue(report['passed'], report)
            self.assertEqual(report['provider_requests'], 0)
            self.assertEqual(report['role_calls'], {'goal': 1, 'planner': 1, 'reviewer': 1})
            self.assertEqual(len(report['memory_contexts_consumed']), 3)
            with self.assertRaisesRegex(ValueError, 'runtime_must_be_new'):
                campaign.run(Path(folder), fixture=True)
        self.assertEqual(campaign.allowance(), before)

    def test_native_campaign_never_creates_an_extra_allowance_without_approval(self):
        settings = {role: StagingModel().settings for role in ('goal', 'planner', 'reviewer')}
        with tempfile.TemporaryDirectory() as folder, patch.object(campaign, 'configs', return_value=settings):
            with self.assertRaisesRegex(ValueError, 'explicitly_approved_extra'):
                campaign.Campaign(folder, fixture=False)
            self.assertFalse((Path(folder) / 'approved-extra-budget.sqlite3').exists())

    def test_each_role_is_hard_capped_without_an_automatic_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            run = campaign.Campaign(folder, fixture=True)
            model = run.model('goal')
            packet = [{'role': 'user', 'content': '{"goal_working_memory":{"context_id":"fixture","requirements_revision":2,"focus_candidate_id":null}}'}]
            model.complete(packet)
            with self.assertRaisesRegex(ModelError, 'role_cap'):
                model.complete(packet)
            self.assertEqual(run.used['goal'], 1)

    def test_unknown_planner_cannot_pass_even_when_a_reviewer_succeeded(self):
        requests = [{'request_id': role, 'status': 'UNKNOWN' if role == 'planner' else 'SUCCEEDED',
            'config': {'role': role, 'requirements_revision': 2},
            'output': {'telemetry': {'origin': 'live_provider', 'dispatched': True}}}
            for role in ('goal', 'planner', 'reviewer')]
        checks = campaign.completion_checks(requests, revision=2, fixture=False)
        self.assertFalse(checks['all_three_roles_succeeded'])
        self.assertFalse(checks['no_unresolved_provider_outcomes'])
        self.assertFalse(checks['native_origin_confirmed'])

    def test_planner_timeout_stops_before_review_and_never_recommends(self):
        original = campaign.Campaign.model
        def model(run, role):
            wrapped = original(run, role)
            if role == 'planner':
                complete = wrapped.complete
                def timeout(packet):
                    complete(packet)
                    raise ModelError('model_timeout')
                wrapped.complete = timeout
            return wrapped
        with tempfile.TemporaryDirectory() as folder, patch.object(campaign.Campaign, 'model', model):
            report = campaign.run(Path(folder), fixture=True)
        self.assertFalse(report['passed'])
        self.assertFalse(report['checks']['positive_recalled'])
        self.assertFalse(report['checks']['all_three_roles_succeeded'])
        self.assertEqual(report['role_calls'], {'goal': 1, 'planner': 1, 'reviewer': 0})
        self.assertEqual([r['status'] for r in report['role_receipts'] if r['role'] == 'planner'], ['UNKNOWN'])
