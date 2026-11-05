import json
import tempfile
import unittest

from inspectbeforebuy_api.goal_planner import GoalModel
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


class GoalStrategyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.model = GoalFixture()
        self.worker = GoalWorker(Store(self.temp.name), goal_model=self.model, planner_model=StagingModel(),
            reviewer_model=StagingModel(), market=MarketFixture(), sources=FixtureSources([]))
        self.service = GoalService(self.worker)
        self.repo = self.worker.repo

    def tearDown(self):
        self.temp.cleanup()

    def drain(self):
        for _ in range(150):
            if not self.worker.run_once():
                return
        self.fail('worker did not idle')

    def test_new_strategy_uses_new_receipt_without_changing_requirements_or_reinvestigating(self):
        goal = self.repo.create('alice', {'event_id': 'one', 'request': 'A phone at most USD 200 before tax', 'budget_scope': 'before_tax'})
        self.drain()
        before = self.service.view('alice', goal['goal_id'])
        self.service.action('alice', goal['goal_id'], {'event_id': 'replan', 'expected_revision': before['revision'], 'action': 'replan'})
        self.drain()
        after = self.service.view('alice', goal['goal_id'])
        self.assertEqual(after['strategy_revision'], 2)
        self.assertEqual(after['requirements_revision'], 1)
        self.assertEqual(before['intent'], after['intent'])
        self.assertEqual(after['model_requests_used'], before['model_requests_used'] + 1)
        self.assertEqual(set(after['recommendations']), set(before['recommendations']))
        self.assertEqual(len(after['candidates']), 2)
        for n in range(2):
            current = self.repo.get('alice', goal['goal_id'])
            if n:
                with self.assertRaises(ValueError):
                    self.service.action('alice', goal['goal_id'], {'event_id': 'r'+str(n), 'expected_revision': current['revision'], 'action': 'replan'})
            else:
                self.service.action('alice', goal['goal_id'], {'event_id': 'r'+str(n), 'expected_revision': current['revision'], 'action': 'replan'})
                self.drain()

    def test_unknown_root_result_cannot_be_bypassed_by_strategy_change(self):
        goal = self.repo.create('alice', {'event_id': 'one', 'request': 'A phone'})
        job = self.repo.claim('crash')
        identity, _ = self.repo.reserve_request(job, 'one', [], {'role': 'goal'})
        self.repo.receipt(identity, 'UNKNOWN', {})
        current = self.repo.get('alice', goal['goal_id'])
        with self.assertRaises(ValueError):
            self.service.action('alice', goal['goal_id'], {'event_id': 'replan', 'expected_revision': current['revision'], 'action': 'replan'})
        self.assertEqual(len(self.repo.requests('alice', goal['goal_id'])), 1)

    def test_requirement_change_after_replan_does_not_restore_previous_intent(self):
        goal = self.repo.create('alice', {'event_id': 'one', 'request': 'A phone at most USD 200 before tax', 'budget_scope': 'before_tax'})
        self.drain()
        current = self.repo.get('alice', goal['goal_id'])
        self.service.action('alice', goal['goal_id'], {'event_id': 'strategy', 'expected_revision': current['revision'], 'action': 'replan'})
        self.drain()
        current = self.repo.get('alice', goal['goal_id'])
        requirements = [{**r, 'target': 250 if r['attribute'] == 'total_price_usd' else r['target']} for r in current['intent']['requirements']]
        changed = self.repo.change('alice', goal['goal_id'], 'budget', current['revision'], 'A phone at most USD 250 before tax', requirements)
        self.assertIsNone(changed['intent'])
        self.drain()
        final = self.repo.get('alice', goal['goal_id'])
        self.assertEqual(final['intent']['requirements'][0]['target'], 250)
        self.assertEqual(final['requirements_revision'], 2)
        self.assertEqual(final['strategy_revision'], 2)
        self.assertEqual(len([c for c in self.repo.candidates('alice', goal['goal_id']) if c.get('admitted')]), 2)
