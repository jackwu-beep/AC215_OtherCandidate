import json
import tempfile
import unittest

from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


class GoalProgressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.worker = GoalWorker(Store(self.temp.name), goal_model=GoalFixture(), planner_model=StagingModel(),
            reviewer_model=StagingModel(), market=MarketFixture(), sources=FixtureSources([]))
        self.repo = self.worker.repo
        self.service = GoalService(self.worker)

    def tearDown(self):
        self.temp.cleanup()

    def create(self, total=2):
        return self.repo.create('alice', {'event_id': 'one', 'request': 'A phone at most USD 200 before tax',
            'budget_scope': 'before_tax', 'limits': {'investigations': total, 'parallel_investigations': 1},
            'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200, 'evidence_kind': 'seller_statement'}]})

    def drain(self, identity):
        for _ in range(100):
            values = self.repo.candidates('alice', identity)
            self.assertLessEqual(sum(c['status'] in ('INVESTIGATING', 'NEEDS_CONTINUATION', 'RESEARCHING') for c in values), 1)
            if not self.worker.run_once():
                return
        self.fail('worker did not idle')

    def test_completed_candidate_releases_capacity_without_refunding_total(self):
        goal = self.create()
        self.drain(goal['goal_id'])
        view = self.service.view('alice', goal['goal_id'])
        self.assertEqual(len(view['recommendations']), 2)
        self.assertEqual(view['allowances']['investigations_used'], 2)
        self.assertEqual(view['allowances']['active_investigations'], 0)
        self.assertEqual(view['model_requests_used'], 5)

    def test_exhaustion_is_explicit_and_expansion_is_replayed_without_new_allowance(self):
        goal = self.create(1)
        self.drain(goal['goal_id'])
        view = self.service.view('alice', goal['goal_id'])
        self.assertEqual(view['allowances']['investigations_used'], 1)
        self.assertTrue(any(not c.get('case_id') for c in view['candidates']))
        self.assertTrue(any(n['reason'] == 'investigation_allowance' for n in self.repo.notices('alice')))
        limits = {**view['limits'], 'investigations': 2}
        for _ in range(2):
            self.repo.expand('alice', goal['goal_id'], 'expand', view['revision'], limits)
        self.drain(goal['goal_id'])
        current = self.service.view('alice', goal['goal_id'])
        self.assertEqual(current['limits']['investigations'], 2)
        self.assertEqual(len(current['recommendations']), 2)
        with self.assertRaises(ValueError):
            self.repo.expand('alice', goal['goal_id'], 'lower', current['revision'], {**limits, 'model_requests': 2})

    def test_requirement_changes_do_not_reset_admission_usage(self):
        goal = self.create(1)
        self.drain(goal['goal_id'])
        current = self.repo.get('alice', goal['goal_id'])
        self.repo.change('alice', goal['goal_id'], 'edit', current['revision'], 'A phone at most USD 200 before tax', current['requirements'])
        self.drain(goal['goal_id'])
        view = self.service.view('alice', goal['goal_id'])
        self.assertEqual(view['allowances']['investigations_used'], 1)
        self.assertEqual(sum(bool(c.get('case_id')) for c in view['candidates']), 1)
