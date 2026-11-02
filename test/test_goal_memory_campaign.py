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
