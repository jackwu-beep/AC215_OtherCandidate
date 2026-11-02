import copy
import json
import tempfile
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.ebay import normalize_item
from inspectbeforebuy_api.goal_planner import GoalModel, validate_plan
from inspectbeforebuy_api.llm import Completion, ModelError
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from inspectbeforebuy_api.tracking_store import now


class GoalFixture:
    settings = StagingModel.settings

    def complete(self, messages):
        return Completion({'schema_version': 'purchase-goal-plan-v1', 'title': 'A phone', 'category': 'phone',
            'queries': ['used phone'], 'requirements': [], 'model_options': ['phone'], 'clarifications': [],
            'rationale': 'Deterministic test fixture, not model quality evidence'}, 'fixture', 'goal-fixture')


class MarketFixture:
    def __init__(self, prices=(160, 190)):
        self.items = {}
        for n, price in enumerate(prices):
            identity = 'v1|' + str(123456789010 + n) + '|0'
            raw = {'itemId': identity, 'title': 'Simulated inspected phone ' + str(n), 'seller': {'username': 'fixture-seller'},
                'price': {'value': str(price), 'currency': 'USD'}, 'buyingOptions': ['FIXED_PRICE'],
                'shippingOptions': [{'shippingCostType': 'FIXED', 'shippingCost': {'value': '0.00', 'currency': 'USD'}}],
                'description': 'Synthetic offered phone. Physical condition is not established by this description.', 'localizedAspects': []}
            self.items[identity] = {'item': normalize_item(raw), 'raw': raw, 'sha256': digest(raw), 'fetched_at': now()}
        self.searches = []

    def search(self, query, **kwargs):
        self.searches.append(query)
        return {'query': query, 'items': [{'itemId': i, 'title': r['item']['title']} for i, r in self.items.items()],
            'fetched_at': '2026-11-01T12:00:00+00:00', 'sha256': digest(query), 'raw': {'fixture': True}}

    def detail(self, item_id):
        return copy.deepcopy(self.items[item_id])


class GoalWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.market = MarketFixture()
        self.worker = GoalWorker(self.store, goal_model=GoalFixture(), planner_model=StagingModel(),
            reviewer_model=StagingModel(), market=self.market, sources=FixtureSources([]))
        self.repo = self.worker.repo

    def tearDown(self):
        self.temp.cleanup()

    def goal(self, owner='alice', event='one', **values):
        return self.repo.create(owner, {'event_id': event, 'request': 'A phone at most USD 200 before tax',
            'budget_scope': 'before_tax', 'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd',
                'operator': 'lte', 'target': 200, 'evidence_kind': 'seller_statement'}], 'is_simulated': True, **values})

    def drain(self, limit=80):
        for _ in range(limit):
            if not self.worker.run_once():
                return
        self.fail('worker did not reach idle')

    def test_discovery_two_candidates_use_one_shared_goal_budget(self):
        goal = self.goal()
        self.drain()
        current = self.repo.get('alice', goal['goal_id'])
        candidates = self.repo.candidates('alice', goal['goal_id'])
        self.assertEqual(len(candidates), 2)
        self.assertEqual(len(current['recommendations']), 2)
        self.assertEqual(current['phase'], 'DECISION_READY')
        requests = self.repo.requests('alice', goal['goal_id'])
        self.assertEqual(len(requests), 5)
        self.assertEqual([r['config']['role'] for r in requests].count('reviewer'), 2)
        self.assertTrue(all(r['status'] == 'SUCCEEDED' for r in requests))
        self.assertEqual(self.repo.candidate('alice', goal['goal_id'], current['recommendations'][0])['snapshot']['item']['listing_facts']['item_price']['amount_minor'], 16000)
        self.assertFalse(self.worker.run_once())
        self.assertEqual(len(self.repo.requests('alice', goal['goal_id'])), 5)

    def test_unknown_tax_does_not_approve_all_in_budget(self):
        goal = self.goal(budget_scope='all_in')
        self.drain()
        self.assertEqual(self.repo.get('alice', goal['goal_id'])['recommendations'], [])

    def test_known_overbudget_rejected_without_investigation(self):
        self.worker.market = MarketFixture((250, 160))
        goal = self.goal()
        self.drain()
        rows = self.repo.candidates('alice', goal['goal_id'])
        self.assertEqual(sum(r['status'] == 'REJECTED' for r in rows), 1)
        self.assertEqual(len(self.repo.requests('alice', goal['goal_id'])), 3)

    def test_candidate_de_duplication_across_queries(self):
        goal = self.goal()
        self.drain()
        current = self.repo.get('alice', goal['goal_id'])
        with self.store.connect() as db:
            self.repo.enqueue(db, current, 'SEARCH', 'repeat', payload={'query': 'same phones different expression'})
        self.drain()
        self.assertEqual(len(self.repo.candidates('alice', goal['goal_id'])), 2)
        self.assertEqual(len(self.repo.requests('alice', goal['goal_id'])), 5)

    def test_requirement_update_retains_evidence_and_lifetime_budget(self):
        goal = self.goal()
        self.drain()
        current = self.repo.get('alice', goal['goal_id'])
        old_cases = {c['case_id'] for c in self.repo.candidates('alice', goal['goal_id'])}
        self.repo.change('alice', goal['goal_id'], 'edit', current['revision'], 'A phone at most USD 180 before tax',
            [{'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 180, 'evidence_kind': 'seller_statement'}])
        self.assertEqual(self.repo.get('alice', goal['goal_id'])['recommendations'], [])
        self.drain()
        current = self.repo.get('alice', goal['goal_id'])
        self.assertEqual(len(current['recommendations']), 1)
        self.assertEqual(old_cases, {c['case_id'] for c in self.repo.candidates('alice', goal['goal_id'])})
        self.assertGreater(len(self.repo.requests('alice', goal['goal_id'])), 5)

    def test_model_timeout_is_not_automatically_redispatched(self):
        goal = self.goal()
        with patch.object(self.worker.goal_model, 'complete', side_effect=ModelError('model_timeout')) as native:
            self.drain()
            self.drain()
        self.assertEqual(native.call_count, 1)
        self.assertEqual(self.repo.requests('alice', goal['goal_id'])[0]['status'], 'UNKNOWN')
        self.assertEqual(self.repo.get('alice', goal['goal_id'])['phase'], 'NEEDS_ATTENTION')

    def test_goal_budget_cannot_expand_through_candidate_parallelism(self):
        goal = self.goal(limits={'model_requests': 3})
        self.drain()
        self.assertEqual(len(self.repo.requests('alice', goal['goal_id'])), 3)
        self.assertLessEqual(len(self.repo.get('alice', goal['goal_id'])['recommendations']), 1)

    def test_goal_plan_cannot_invent_quote_or_comparison(self):
        goal = self.goal()
        row = {'requirement_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 95,
            'evidence_kind': 'observation', 'buyer_quote': 'Battery at least 95'}
        plan = GoalFixture().complete([]).data
        with self.assertRaises(ValueError):
            validate_plan({**plan, 'requirements': [row]}, goal)
        goal['request'] = 'Battery at most 95'
        with self.assertRaises(ValueError):
            validate_plan({**plan, 'requirements': [{**row, 'buyer_quote': goal['request']}]}, goal)

    def test_sources_cannot_become_user_preferences(self):
        goal = self.goal(category='phone')
        self.repo.preference('alice', 'phone', 0, 'Prefer small phones', 'preference')
        self.drain()
        current = self.repo.get('alice', goal['goal_id'])
        self.assertEqual(current['preference_snapshot'][0]['text'], 'Prefer small phones')
        self.assertEqual(len(self.repo.preferences('alice')), 1)
