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
        state = json.loads(messages[-1]['content']) if messages else {}
        requirements = []
        if not state.get('requirements') and 'at most USD 200' in state.get('request', ''):
            requirements = [{'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200,
                'evidence_kind': 'seller_statement', 'buyer_quote': 'at most USD 200'}]
        return Completion({'schema_version': 'purchase-goal-plan-v1', 'title': 'A phone', 'category': 'phone',
            'queries': ['used phone'], 'requirements': requirements, 'model_options': ['phone'], 'clarifications': [],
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
        result = copy.deepcopy(self.items[item_id])
        result['fetched_at'] = now()
        return result


class GoalWorkerTests(unittest.TestCase):
    def test_only_lock_acquisition_can_retry(self):
        from inspectbeforebuy_api.database import Connection
        busy = RuntimeError('lock timeout')
        busy.pgcode = '55P03'
        with patch.object(Connection, 'lock', side_effect=[busy, True]) as lock:
            with self.repo.locked_goal('example') as db:
                self.assertEqual(db.execute('SELECT 1').fetchone()[0], 1)
            self.assertEqual(lock.call_count, 2)
        with patch.object(Connection, 'lock', return_value=True) as lock:
            with self.assertRaises(RuntimeError):
                with self.repo.locked_goal('example'):
                    raise busy
            self.assertEqual(lock.call_count, 1)
        with patch.object(Connection, 'lock', side_effect=busy) as lock:
            with self.assertRaises(RuntimeError):
                with self.repo.locked_goal('example'):
                    self.fail('unlocked transaction')
            self.assertEqual(lock.call_count, 2)

    def test_cached_claims_follow_facts_and_do_not_share_mutations(self):
        from inspectbeforebuy_api.goal_listing_assessment import listing_claims
        aspect = {'name': 'Storage Capacity', 'value': '512 GB'}
        candidate = {'title': 'iPhone 15 Pro', 'snapshot': {'item': {'aspects': [aspect]}}}
        first = listing_claims(candidate)
        first['storage_gb']['entries'].clear()
        self.assertTrue(listing_claims(candidate)['storage_gb']['entries'])
        self.assertEqual(listing_claims(candidate)['storage_gb']['value'], 512)
        aspect['value'] = '256 GB'
        self.assertEqual(listing_claims(candidate)['storage_gb']['value'], 256)

    def test_compare_reads_only_selected_items(self):
        from inspectbeforebuy_api.goal_comparison import compare
        from inspectbeforebuy_api.purchase_goal_service import GoalService
        identity = self.goal()['goal_id']
        self.drain()
        ids = [c['candidate_id'] for c in self.repo.candidates('alice', identity)]
        service = GoalService(self.worker)
        with patch.object(service, 'view', side_effect=AssertionError('full board loaded')):
            report = compare(service, 'alice', identity, ids)
        self.assertCountEqual([c['candidate_id'] for c in report['items']], ids)
        self.assertEqual(len(ids), 2)

    def test_refresh_rebases_old_listing_parser_then_reuses_the_current_version(self):
        from inspectbeforebuy_api.purchase_goal_service import GoalService
        from inspectbeforebuy_api.goal_listing_assessment import VERSION
        service = GoalService(self.worker)
        goal = self.goal()
        self.drain()
        c = self.repo.candidates('alice', goal['goal_id'])[0]
        record = service.cases.get(c['case_id'])
        revision = record['revision']
        record['listing_assessment_version'] = 'listing-assessment-v3'
        c['listing_assessment']['version'] = 'listing-assessment-v3'
        with self.store.connect() as db:
            db.execute('UPDATE research_cases SET payload=? WHERE id=?', (json.dumps(record), c['case_id']))
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(c), c['candidate_id']))
        for event in ('parser-upgrade', 'same-parser'):
            current = self.repo.get('alice', goal['goal_id'])
            service.action('alice', goal['goal_id'], {'event_id': event, 'expected_revision': current['revision'],
                'action': 'refresh_candidate', 'candidate_id': c['candidate_id']})
            self.drain()
            updated = service.cases.get(c['case_id'])
            self.assertEqual(updated['listing_assessment_version'], VERSION)
            self.assertEqual(updated['revision'], revision + 1)
            if event == 'parser-upgrade':
                used = len(self.repo.requests('alice', goal['goal_id']))
            else:
                self.assertEqual(len(self.repo.requests('alice', goal['goal_id'])), used)
        self.assertIn(c['candidate_id'], self.repo.get('alice', goal['goal_id'])['recommendations'])

    def test_child_claim_contention_does_not_leave_a_candidate_queued_forever(self):
        from inspectbeforebuy_api.investigation_store import InvestigationRepository
        original = InvestigationRepository.claim
        missed = []
        def claim(repo, *args, **kwargs):
            if kwargs.get('only_case') and not missed:
                missed.append(kwargs['only_case'])
                return None
            return original(repo, *args, **kwargs)
        goal = self.goal()
        with patch.object(InvestigationRepository, 'claim', claim):
            self.drain()
        self.assertEqual(len(missed), 1)
        current = self.repo.get('alice', goal['goal_id'])
        self.assertEqual(len(current['recommendations']), 2)
        self.assertEqual(len(self.repo.requests('alice', goal['goal_id'])), 5)

    def test_known_item_price_is_not_hidden_by_unknown_shipping_or_long_descriptions(self):
        for snapshot in self.market.items.values():
            snapshot['item']['listing_facts']['shipping_price']=None
            snapshot['item']['description']='Long seller text. '*1000
        goal=self.goal();self.drain()
        candidate=self.repo.candidates('alice',goal['goal_id'])[0]
        record=self.worker.engine({}).repo.get(candidate['case_id'])
        self.assertIn('item USD 160.00; shipping unknown; sale type fixed_price',record['product']['description'])
        self.assertIn('Delivered price is unknown',record['product']['description'])
        self.assertLessEqual(len(record['product']['description']),10000)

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

    def test_review_packet_separates_seller_paths_from_observation_support(self):
        from inspectbeforebuy_api.purchase_goal_service import GoalService
        goal = self.goal(requirements=[
            {'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200, 'evidence_kind': 'seller_statement'},
            {'requirement_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 90, 'evidence_kind': 'observation'}])
        self.drain()
        candidate = self.repo.candidates('alice', goal['goal_id'])[0]
        current = self.repo.get('alice', goal['goal_id'])
        GoalService(self.worker).evidence('alice', goal['goal_id'], candidate['candidate_id'], {
            'event_id': 'proof', 'expected_revision': current['revision'], 'evidence': [
                {'evidence_id': 'battery-observed', 'attribute': 'battery_health_pct', 'value': 93, 'kind': 'observation',
                    'text': 'Same-unit Battery Health Maximum Capacity 93%.', 'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted'},
                {'evidence_id': 'battery-seller', 'attribute': 'battery_health_pct', 'value': 93, 'kind': 'seller_statement',
                    'text': 'This unit battery health is 93%.', 'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted'}]})
        self.drain()
        engine = self.worker.engine({})
        record = engine.repo.get(candidate['case_id'])
        engine.review_goals(record)
        packet = json.loads(engine.review_messages(record)[-1]['content'])
        battery = next(g for g in packet['goal_progress']['goals'] if g['attribute'] == 'battery_health_pct')
        self.assertEqual(battery['source_ids'], ['battery-seller'])
        self.assertEqual(battery['source_ids_scope'], 'seller_fulfillment_context_only')
        self.assertEqual(battery['support_evidence_ids'], ['battery-observed'])
        self.assertNotIn('covered_evidence_attributes', packet['decision_readiness'])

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
        with self.store.connect() as db:
            row = db.execute('SELECT payload FROM purchase_goal_jobs WHERE goal_id=? AND kind=?', (goal['goal_id'], 'PLAN')).fetchone()
        self.assertEqual(json.loads(row[0])['exception_type'], 'ModelError')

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
        self.repo.preference('alice', 'phone', 0, 'Prefer small phones', 'preference')
        goal = self.goal(category='phone')
        self.drain()
        current = self.repo.get('alice', goal['goal_id'])
        self.assertEqual(current['preference_snapshot'][0]['text'], 'Prefer small phones')
        self.assertEqual(len(self.repo.preferences('alice')), 1)

    def test_known_goal_receipt_recovers_child_crash_without_provider_redispatch(self):
        goal = self.goal()
        while True:
            with self.store.connect() as db:
                row = db.execute("SELECT id FROM purchase_goal_jobs WHERE status='QUEUED' AND kind<>'INVESTIGATE' ORDER BY rowid LIMIT 1").fetchone()
            if not row:
                break
            self.worker.run_once(row[0])
        original_engine = self.worker.engine
        def crashing_engine(job):
            engine = original_engine(job)
            engine.repo.receipt = lambda *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt('simulated process crash'))
            return engine
        with patch.object(self.worker.planner_model, 'complete', wraps=self.worker.planner_model.complete) as planner:
            self.worker.engine = crashing_engine
            with self.assertRaises(KeyboardInterrupt):
                self.worker.run_once()
            self.worker.engine = original_engine
            with self.store.connect() as db:
                db.execute("UPDATE purchase_goal_jobs SET lease_until=0 WHERE status='RUNNING'")
                db.execute("UPDATE research_jobs SET lease_until=0 WHERE status='RUNNING'")
            self.drain()
            self.assertEqual(planner.call_count, 2)
        self.assertEqual(len(self.repo.requests('alice', goal['goal_id'])), 5)
        self.assertEqual(len(self.repo.get('alice', goal['goal_id'])['recommendations']), 2)
