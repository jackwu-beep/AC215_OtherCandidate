import os
import unittest

from contracts.purchase_goals import GoalCheckoutInput
from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.ebay import normalize_item
from test import test_goal_input as input_tests
from test import test_purchase_goal_runtime as runtime_tests
from inspectbeforebuy_api.purchase_goal_service import GoalService


class CheckoutTests(unittest.TestCase):
    setUp = input_tests.InputServiceTests.setUp
    tearDown = input_tests.InputServiceTests.tearDown

    def drain(self):
        for _ in range(150):
            if not self.service.worker.run_once():
                return
        self.fail('worker did not idle')

    def prepare(self):
        goal = self.repo.create('alice', {'event_id': 'checkout-goal', 'request': 'A phone at most USD 200 including item, shipping and tax',
            'category': 'phone', 'budget_scope': 'all_in', 'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd',
                'operator': 'lte', 'target': 200, 'evidence_kind': 'buyer_confirmation'}]})
        self.drain()
        candidate = self.repo.candidates('alice', goal['goal_id'])[0]
        return goal['goal_id'], candidate

    def confirm(self, goal_id, candidate, amount, event='checkout'):
        payload = {'event_id': event, 'expected_revision': self.repo.get('alice', goal_id)['revision'],
            'total_minor': amount, 'includes_item_shipping_and_tax': True}
        self.service.checkout('alice', goal_id, candidate['candidate_id'], payload)
        self.drain()
        return payload, self.service.view('alice', goal_id)

    def test_all_in_quote_can_complete_and_over_budget_quote_revokes_without_refund(self):
        goal_id, candidate = self.prepare()
        self.assertEqual(self.service.view('alice', goal_id)['recommendations'], [])
        payload, ready = self.confirm(goal_id, candidate, 17300)
        self.assertIn(candidate['candidate_id'], ready['recommendations'])
        original_used = ready['model_requests_used']
        case_id = ready['candidates'][0]['case_id']
        self.service.checkout('alice', goal_id, candidate['candidate_id'], payload)
        self.drain()
        self.assertEqual(self.service.view('alice', goal_id)['model_requests_used'], original_used)
        self.assertEqual(self.service.view('alice', goal_id)['candidates'][0]['case_id'], case_id)
        _, stopped = self.confirm(goal_id, candidate, 21000, 'over-budget')
        self.assertNotIn(candidate['candidate_id'], stopped['recommendations'])
        self.assertEqual(stopped['model_requests_used'], original_used)
        self.assertEqual(stopped['allowances']['investigations_used'], ready['allowances']['investigations_used'])
        record = self.service.detail('alice', goal_id, candidate['candidate_id'])['investigation']
        price = next(c for c in record['checks'].values() if c['attribute'] == 'total_price_usd')
        self.assertEqual(price['requirement_status'], 'UNMET')

    def test_unscoped_claim_and_seller_text_cannot_become_checkout_proof(self):
        goal_id, candidate = self.prepare()
        self.service.evidence('alice', goal_id, candidate['candidate_id'], {'event_id': 'plain-price', 'expected_revision': self.repo.get('alice', goal_id)['revision'],
            'evidence': [{'evidence_id': 'plain-confirmation', 'attribute': 'total_price_usd', 'value': 173, 'kind': 'buyer_confirmation',
                'text': 'Checkout is USD 173 including tax', 'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted'}]})
        self.drain()
        self.assertEqual(self.service.view('alice', goal_id)['recommendations'], [])
        for amount in (True, 173.5, 0):
            with self.assertRaises(ValueError):
                GoalCheckoutInput(event_id='x', expected_revision=1, total_minor=amount, includes_item_shipping_and_tax=True)
        with self.assertRaises(ValueError):
            GoalCheckoutInput(event_id='x', expected_revision=1, total_minor=17300, includes_item_shipping_and_tax=False)
        with self.assertRaises(KeyError):
            self.service.checkout('bob', goal_id, candidate['candidate_id'], {'event_id': 'bob', 'expected_revision': 1, 'total_minor': 17300, 'includes_item_shipping_and_tax': True})

    def test_quote_binds_current_listing_and_location_and_cannot_undercut_known_minimum(self):
        goal_id, candidate = self.prepare()
        with self.assertRaises(ValueError):
            self.confirm(goal_id, candidate, 10000)
        _, ready = self.confirm(goal_id, candidate, 17300)
        self.assertTrue(ready['candidates'][0]['checkout_current'])
        market = self.service.worker.market
        snapshot = market.items[candidate['item_id']]
        snapshot['raw']['price']['value'] = '180'
        snapshot.update(item=normalize_item(snapshot['raw']), sha256=digest(snapshot['raw']))
        self.service.action('alice', goal_id, {'event_id': 'refresh', 'expected_revision': ready['revision'], 'action': 'refresh_candidate', 'candidate_id': candidate['candidate_id']})
        self.drain()
        changed = self.service.view('alice', goal_id)
        self.assertFalse(changed['candidates'][0]['checkout_current'])
        self.assertNotIn(candidate['candidate_id'], changed['recommendations'])
        _, ready = self.confirm(goal_id, candidate, 19500, 'new-quote')
        self.assertIn(candidate['candidate_id'], ready['recommendations'])
        with self.repo.store.connect() as db:
            goal = self.repo.get('alice', goal_id, db)
            goal['delivery_postal_code'] = '10001'
            self.repo.write(db, goal)
        self.assertNotIn(candidate['candidate_id'], self.service.view('alice', goal_id)['recommendations'])


@unittest.skipUnless(os.getenv('IBB_TEST_POSTGRES_URL'), 'Requires isolated PostgreSQL test database')
class PostgreSQLCheckoutTests(CheckoutTests):
    def setUp(self):
        runtime_tests.PostgreSQLGoalWorkerTests.setUp(self)
        self.service = GoalService(self.worker)

    tearDown = runtime_tests.PostgreSQLGoalWorkerTests.tearDown
