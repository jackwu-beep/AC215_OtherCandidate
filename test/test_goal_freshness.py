import copy
from datetime import datetime, timedelta, timezone
import time
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.goal_freshness import discovery_limit
from test import test_goal_progression as progression
from test.test_purchase_goal_worker import MarketFixture


class DeadlineFreshnessTests(unittest.TestCase):
    setUp = progression.GoalProgressionTests.setUp
    tearDown = progression.GoalProgressionTests.tearDown

    def drain(self):
        for _ in range(200):
            if not self.worker.run_once():
                return
        self.fail('worker did not idle')

    def goal(self, **values):
        return self.repo.create('alice', {'event_id': 'deadline', 'request': 'A phone at most USD 200 before tax',
            'category': 'phone', 'budget_scope': 'before_tax', 'deadline_at': (datetime.now(timezone.utc) + timedelta(hours=72)).isoformat(), **values})

    def test_seventy_two_hour_wait_preserves_final_refresh_budget_and_does_not_infer_again(self):
        goal = self.goal()
        self.drain()
        initial = self.service.view('alice', goal['goal_id'])
        self.assertEqual(len(initial['recommendations']), 2)
        used = initial['model_requests_used']
        started = datetime.now(timezone.utc).timestamp()
        original = self.worker.market.detail
        simulated = [started]
        def detail(identity):
            value = original(identity)
            value['fetched_at'] = datetime.fromtimestamp(simulated[0], timezone.utc).isoformat()
            return value
        self.worker.market.detail = detail
        for hour in range(1, 72):
            simulated[0] = started + hour * 3600
            with patch('inspectbeforebuy_api.purchase_goal_worker.time.time', return_value=simulated[0]):
                self.service.tick(clock=simulated[0])
                self.drain()
                before_repeat = self.repo.get('alice', goal['goal_id'])['revision']
                self.service.tick(clock=simulated[0])
                self.assertEqual(self.repo.get('alice', goal['goal_id'])['revision'], before_repeat)
        waiting = self.repo.get('alice', goal['goal_id'])
        self.assertEqual(waiting['detail_count'], initial['detail_count'])
        self.assertEqual(len(self.repo.requests('alice', goal['goal_id'])), used)
        simulated[0] = started + 71.6 * 3600
        with patch('inspectbeforebuy_api.purchase_goal_worker.time.time', return_value=simulated[0]):
            self.service.tick(clock=simulated[0])
            self.service.tick(clock=simulated[0])
            self.drain()
            final = self.service.view('alice', goal['goal_id'])
        self.assertEqual(len(final['recommendations']), 2)
        self.assertEqual(final['detail_count'], initial['detail_count'] + 2)
        self.assertEqual(final['model_requests_used'], used)
        self.assertLessEqual(final['detail_count'], final['limits']['candidate_details'])

    def test_initial_discovery_reserves_reads_without_expanding_total_allowance(self):
        self.worker.market = MarketFixture(tuple(100 + n for n in range(15)))
        goal = self.goal(limits={'candidate_details':12,'investigations':3})
        self.drain()
        final = self.service.view('alice', goal['goal_id'])
        self.assertEqual(discovery_limit(final), 9)
        self.assertEqual(final['detail_count'], 9)
        self.assertEqual(final['limits']['candidate_details'], 12)
        self.assertEqual(final['allowances']['detail_freshness_reserved'], 3)
        self.assertEqual(final['allowances']['investigations_used'], 3)

    def test_changed_deadline_does_not_refund_already_used_reads(self):
        goal = self.goal()
        self.drain()
        current = self.repo.get('alice', goal['goal_id'])
        self.repo.change('alice', goal['goal_id'], 'deadline-change', current['revision'], current['request'], current['requirements'],
            changes={'deadline_at': (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()})
        updated = self.repo.get('alice', goal['goal_id'])
        self.assertEqual(updated['detail_count'], current['detail_count'])
        self.assertEqual(updated['limits'], current['limits'])
