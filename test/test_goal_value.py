import copy
import json
import unittest

from contracts.purchase_goals import GoalValueChange
from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.goal_allocation import allocate
from inspectbeforebuy_api.goal_candidates import priority
from inspectbeforebuy_api.goal_value import comparison_key, reviewed_values
from test import test_goal_progression as progression
from test.test_purchase_goal_worker import MarketFixture


class ValuePolicyTests(unittest.TestCase):
    def test_bounded_exploration_uses_one_existing_slot_and_preserves_order_without_gaps(self):
        market = MarketFixture((100, 110, 120, 115))
        goal = {'requirements': [], 'budget_scope': 'before_tax', 'limits': {'investigations': 3}}
        candidates = [{'candidate_id': str(n), 'item_id': i, 'snapshot': s} for n, (i, s) in enumerate(market.items.items())]
        unknown = candidates[-1]
        unknown['snapshot']['item']['listing_facts']['shipping_price'] = None
        ready = sorted(candidates, key=lambda c: priority(goal, c)[0])
        chosen = allocate(goal, ready, candidates, 3, 2)
        self.assertEqual([c['candidate_id'] for c, reason in chosen], ['0', '3'])
        self.assertEqual(chosen[-1][1], 'bounded_exploration')
        unknown.update(admitted=True, allocation_reason='bounded_exploration')
        chosen = allocate(goal, [c for c in ready if c['candidate_id'] != '3'], candidates, 1, 1)
        self.assertEqual(chosen[0][0]['candidate_id'], '0')
        resumed = allocate(goal, ready, candidates, 0, 2)
        self.assertTrue(all(c.get('admitted') and reason == 'resume_existing_case' for c, reason in resumed))

    def test_exploration_does_not_override_single_investigation_budget_or_known_hard_mismatch(self):
        market = MarketFixture((100, 150))
        goal = {'requirements': [], 'budget_scope': 'before_tax', 'limits': {'investigations': 1}}
        candidates = [{'candidate_id': str(n), 'item_id': i, 'snapshot': s} for n, (i, s) in enumerate(market.items.items())]
        candidates[1]['snapshot']['item']['listing_facts']['shipping_price'] = None
        self.assertEqual(allocate(goal, candidates, candidates, 1, 1)[0][0]['candidate_id'], '0')
        goal['limits']['investigations'] = 3
        goal['requirements'] = [{'attribute': 'total_price_usd', 'operator': 'lte', 'target': 120}]
        self.assertEqual(allocate(goal, candidates, candidates, 2, 1)[0][0]['candidate_id'], '0')

    def test_missing_values_are_json_safe_and_do_not_become_zero_price(self):
        market = MarketFixture((160,))
        identity, snapshot = next(iter(market.items.items()))
        snapshot['item']['listing_facts']['shipping_price'] = None
        goal = {'requirements': [], 'budget_scope': 'before_tax', 'value_priorities': [{'attribute': 'total_price_usd', 'direction': 'lower'}]}
        candidate = {'item_id': identity, 'snapshot': snapshot}
        key, details = comparison_key(goal, candidate)
        self.assertEqual(key, ((1, 0),))
        self.assertIsNone(details[0]['value'])
        json.dumps(priority(goal, candidate), allow_nan=False)

    def test_directions_and_duplicate_priorities_require_supported_explicit_choices(self):
        for priorities in ([{'attribute': 'total_price_usd', 'direction': 'higher'}],
                [{'attribute': 'storage_gb', 'direction': 'higher'}] * 2):
            with self.assertRaises(ValueError):
                GoalValueChange(event_id='x', expected_revision=1, priorities=priorities, confirmed=True)
        with self.assertRaises(ValueError):
            GoalValueChange(event_id='x', expected_revision=1, priorities=[], confirmed=False)

    def test_optional_value_requires_current_numeric_user_support_without_conflict(self):
        snapshot = next(iter(MarketFixture((160,)).items.values()))
        base = {'revision': 2, 'purchase_goal_requirements_revision': 1, 'result_fresh': True, 'product': {'subject': 'unit'},
            'result': {'coverage_reviewed': True, 'suitability': 'SUITABLE', 'findings': []}, 'assertions': [],
            'evidence': [{'evidence_id': 'storage', 'attribute': 'storage_gb', 'value': 256, 'kind': 'observation',
                'subject': 'unit', 'time': 'current', 'certainty': 'asserted', 'text': 'Storage 256 GB'}]}
        self.assertEqual(reviewed_values(base, snapshot)['facts']['storage_gb']['value'], 256)
        for changes in ({'text': 'Storage 128 GB'}, {'kind': 'seller_statement'}, {'subject': 'other'}, {'time': 'past'}):
            record = copy.deepcopy(base)
            record['evidence'][0].update(changes)
            self.assertNotIn('storage_gb', reviewed_values(record, snapshot)['facts'])
        record = copy.deepcopy(base)
        record['evidence'].append({**record['evidence'][0], 'evidence_id': 'conflict', 'kind': 'seller_statement', 'value': 128, 'text': 'Storage 128 GB'})
        self.assertNotIn('storage_gb', reviewed_values(record, snapshot)['facts'])


class GoalValueServiceTests(unittest.TestCase):
    setUp = progression.GoalProgressionTests.setUp
    tearDown = progression.GoalProgressionTests.tearDown

    def drain(self):
        for _ in range(150):
            if not self.worker.run_once():
                return
        self.fail('worker did not idle')

    def test_verified_comparison_can_rank_costlier_better_match_without_new_model_request(self):
        goal = self.repo.create('alice', {'event_id': 'one', 'request': 'A phone at most USD 200 before tax, storage at least 128 GB',
            'budget_scope': 'before_tax', 'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200, 'evidence_kind': 'seller_statement'},
                {'requirement_id': 'storage', 'attribute': 'storage_gb', 'operator': 'gte', 'target': 128, 'evidence_kind': 'observation'}]})
        self.drain()
        candidates = self.repo.candidates('alice', goal['goal_id'])
        for n, candidate in enumerate(candidates):
            self.service.evidence('alice', goal['goal_id'], candidate['candidate_id'], {'event_id': 'storage-' + str(n),
                'expected_revision': self.repo.get('alice', goal['goal_id'])['revision'], 'evidence': [{'evidence_id': 'storage-' + str(n),
                    'attribute': 'storage_gb', 'value': 128 if n == 0 else 256, 'kind': 'observation',
                    'text': 'Storage observed on this actual unit: ' + str(128 if n == 0 else 256) + ' GB.',
                    'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted'}]})
            self.drain()
        before = self.service.view('alice', goal['goal_id'])
        self.assertEqual(before['recommendations'][0], candidates[0]['candidate_id'])
        data = {'event_id': 'prefer-storage', 'expected_revision': before['revision'], 'priorities': [{'attribute': 'storage_gb', 'direction': 'higher'}], 'confirmed': True}
        for _ in range(2):
            self.service.value_priorities('alice', goal['goal_id'], data)
            self.drain()
        after = self.service.view('alice', goal['goal_id'])
        self.assertEqual(after['recommendations'][0], candidates[1]['candidate_id'])
        self.assertEqual(after['model_requests_used'], before['model_requests_used'])
        self.assertEqual(after['requirements_revision'], before['requirements_revision'])
        self.assertEqual(after['value_priority_revision'], 1)
        self.assertEqual(after['allowances']['investigations_used'], 2)
        ranked = next(c for c in after['candidates'] if c['candidate_id'] == after['recommendations'][0])
        self.assertEqual(ranked['value_comparison'][0]['value'], 256)
        self.assertEqual(ranked['value_comparison'][0]['source_ids'], ['storage-1'])
        with self.assertRaises(KeyError):
            self.service.value_priorities('bob', goal['goal_id'], data)
        stale = copy.deepcopy(ranked)
        stale['case_revision'] += 1
        self.assertIsNone(comparison_key(after, stale, verified=True)[1][0]['value'])
        stale = copy.deepcopy(ranked)
        stale['snapshot']['item']['title'] += ' changed'
        self.assertIsNone(comparison_key(after, stale, verified=True)[1][0]['value'])
