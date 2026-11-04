from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timedelta, timezone
import json
import os
import tempfile
import time
import unittest

from inspectbeforebuy_api.goal_working_memory import GoalWorkspace
from inspectbeforebuy_api.investigation_questions import question_signature
from inspectbeforebuy_api.investigator import source_index
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from test import test_goal_strategy as fixtures
from test import test_purchase_goal_api as api_fixtures
from test.test_purchase_goal_worker import MarketFixture


class GoalWorkingMemoryTests(unittest.TestCase):
    setUp = fixtures.GoalStrategyTests.setUp
    tearDown = fixtures.GoalStrategyTests.tearDown
    drain = fixtures.GoalStrategyTests.drain

    def goal(self, event='one', **values):
        return self.repo.create('alice', {'event_id': event, 'request': 'A phone at most USD 200 before tax',
            'category': 'phone', 'budget_scope': 'before_tax',
            'deadline_at': (datetime.now(timezone.utc) + timedelta(days=21)).isoformat(), **values})

    def memory(self, identity, **values):
        return GoalWorkspace(self.repo).read('alice', identity, **values)

    def test_memory_starts_before_purchase_and_repeated_reads_spend_nothing(self):
        goal = self.goal()
        first = self.memory(goal['goal_id'])
        self.assertEqual(first['lifecycle'], 'OPEN')
        self.assertEqual(first['request'], goal['request'])
        self.assertFalse(first['device_evidence'])
        for _ in range(20):
            self.assertEqual(self.memory(goal['goal_id']), first)
        self.assertEqual(self.repo.requests('alice', goal['goal_id']), [])
        with self.repo.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM purchase_goal_contexts').fetchone()[0], 0)

    def test_each_model_role_consumes_a_saved_goal_context_with_its_own_focus(self):
        goal = self.goal()
        self.drain()
        requests = self.repo.requests('alice', goal['goal_id'])
        self.assertEqual({r['config']['role'] for r in requests}, {'goal', 'planner', 'reviewer'})
        for request in requests:
            memory = json.loads(request['messages'][-1]['content'])['goal_working_memory']
            self.assertEqual(memory['role'], request['config']['role'])
            self.assertEqual(memory['context_id'], request['config']['working_memory_id'])
            self.assertEqual(memory['goal_id'], goal['goal_id'])
            self.assertEqual(memory['focus_candidate_id'], request['config']['candidate_id'])
            self.assertEqual(GoalWorkspace(self.repo).snapshot('alice', goal['goal_id'], memory['context_id'])['memory'], memory)

    def test_replanning_actually_reads_rejections_and_preserves_good_candidates(self):
        self.worker.market = MarketFixture((250, 160))
        goal = self.goal()
        self.drain()
        before = self.service.view('alice', goal['goal_id'])
        captured = []
        original = self.model.complete
        def complete(packet):
            memory = json.loads(packet[-1]['content'])['goal_working_memory']
            captured.append(memory)
            self.assertEqual(memory['candidate_counts']['REJECTED'], 1)
            self.assertEqual(memory['candidate_counts']['RECOMMENDABLE'], 1)
            result = original(packet)
            result.data['queries'] = ['different used phone search after expensive option']
            return result
        self.model.complete = complete
        self.service.action('alice', goal['goal_id'], {'event_id': 'strategy', 'expected_revision': before['revision'], 'action': 'replan'})
        self.drain()
        after = self.service.view('alice', goal['goal_id'])
        self.assertEqual(len(captured), 1)
        self.assertTrue(captured[0]['strategy']['previous_queries'])
        self.assertTrue(captured[0]['strategy']['searches'])
        self.assertEqual(after['recommendations'], before['recommendations'])
        self.assertEqual(after['model_requests_used'], before['model_requests_used'] + 1)

    def test_new_workers_share_state_and_concurrent_snapshot_writes_do_not_overwrite(self):
        goal = self.goal()
        self.drain()
        before = self.memory(goal['goal_id'])
        def read(_):
            replacement = GoalWorker(self.repo.store, goal_model=self.model, planner_model=self.worker.planner_model,
                reviewer_model=self.worker.reviewer_model, market=self.worker.market, sources=self.worker.sources)
            return GoalWorkspace(replacement.repo).read('alice', goal['goal_id'], persist=True)
        with ThreadPoolExecutor(max_workers=3) as pool:
            memories = list(pool.map(read, range(6)))
        self.assertTrue(all(m == before for m in memories))
        self.assertEqual(self.memory(goal['goal_id']), before)

    def test_fourteen_day_gap_keeps_history_but_requires_current_listing_refresh(self):
        goal = self.goal()
        self.drain()
        before = self.memory(goal['goal_id'], persist=True)
        later = self.memory(goal['goal_id'], clock=time.time() + 14 * 86400)
        self.assertEqual(later['candidate_counts'], {'NEEDS_REFRESH': 2})
        self.assertEqual([c['historical_outcome'] for c in later['candidates']], ['SUITABLE', 'SUITABLE'])
        self.assertTrue(all(not c['listing_current'] for c in later['candidates']))
        self.assertTrue(all(s['action'] == 'refresh_listing' for s in later['next_steps']))
        self.assertEqual(GoalWorkspace(self.repo).snapshot('alice', goal['goal_id'], before['context_id'])['memory'], before)
        self.assertEqual(later['allowances'], before['allowances'])

    def test_changed_requirements_never_restore_an_old_verdict_or_budget(self):
        goal = self.goal()
        self.drain()
        old = self.memory(goal['goal_id'], persist=True)
        current = self.repo.get('alice', goal['goal_id'])
        requirements = [{**r, 'target': 150} for r in current['intent']['requirements']]
        self.repo.change('alice', goal['goal_id'], 'budget', current['revision'], 'A phone at most USD 150 before tax', requirements)
        updated = self.memory(goal['goal_id'])
        self.assertEqual(updated['requirements'][0]['target'], 150)
        self.assertEqual(updated['candidate_counts'], {'REQUIRES_REASSESSMENT': 2})
        self.assertEqual(updated['allowances'], old['allowances'])
        self.assertNotEqual(updated['context_id'], old['context_id'])
        self.assertEqual(updated['recent_user_changes'][0]['event_id'], 'budget')
        self.drain()
        self.assertEqual(self.service.view('alice', goal['goal_id'])['recommendations'], [])

    def test_cross_goal_owner_and_candidate_scope_are_enforced(self):
        first = self.goal()
        other = self.goal('two')
        self.drain()
        memory = self.memory(first['goal_id'], persist=True)
        workspace = GoalWorkspace(self.repo)
        for action in (lambda: workspace.read('bob', first['goal_id']),
                lambda: workspace.snapshot('bob', first['goal_id'], memory['context_id']),
                lambda: workspace.snapshot('alice', other['goal_id'], memory['context_id']),
                lambda: workspace.read('alice', first['goal_id'], candidate_id='another-candidate')):
            with self.assertRaises(KeyError):
                action()
        self.assertFalse(set(c['candidate_id'] for c in memory['candidates']) & set(c['candidate_id'] for c in self.memory(other['goal_id'])['candidates']))

    def test_sibling_summaries_cannot_supply_device_assertions(self):
        from contracts.investigation import PlannerDecision
        goal = self.goal()
        self.drain()
        candidate = self.repo.candidates('alice', goal['goal_id'])[1]
        engine, record = self.worker.case({'goal_id': goal['goal_id'], 'owner_id': 'alice', 'payload': {}}, self.repo.get('alice', goal['goal_id']), candidate)
        packet = engine.planner_messages(record)
        state = json.loads(packet[-1]['content'])
        memory = state['goal_working_memory']
        self.assertEqual(len(memory['candidates']), 2)
        self.assertNotIn(memory['context_id'], source_index(record))
        self.assertTrue(all(not c['device_evidence'] for c in memory['candidates']))
        self.assertNotIn('evidence', memory)
        self.assertIn('NOT evidence', packet[0]['content'])
        decision = PlannerDecision.model_validate({'schema_version': 'investigation-plan-v1', 'checks': [],
            'assertions': [{'attribute': 'battery_health_pct', 'source_id': memory['context_id'],
                'quote': 'A sibling candidate is suitable', 'value': 93, 'support': 'SUPPORTED',
                'unit': 'offered', 'time': 'current', 'certainty': 'asserted'}],
            'assumptions': [], 'actions': [], 'disposition': 'FINISH', 'reason': 'Attempt unsupported memory evidence'})
        with self.assertRaisesRegex(ValueError, 'research_quote_anchor'):
            engine.apply(record, decision)

    def test_every_candidate_is_retained_even_when_the_investigation_budget_is_small(self):
        self.worker.market = MarketFixture(tuple(100 + i for i in range(40)))
        goal = self.goal(limits={'investigations':3})
        self.drain()
        memory = self.memory(goal['goal_id'])
        self.assertEqual(len(memory['candidates']), 40)
        self.assertEqual(memory['retention']['candidates_total'], 40)
        self.assertEqual(memory['allowances']['investigations_used'], 3)
        self.assertTrue(any(c['state'] == 'UNINVESTIGATED' for c in memory['candidates']))
        self.assertLess(len(json.dumps(memory)), 96000)

    def test_saved_contexts_and_underlying_goal_history_survive_migration(self):
        from inspectbeforebuy_api.purchase_goal_store import GoalRepository
        from inspectbeforebuy_api.storage_migration import migrate, compare
        from inspectbeforebuy_api.tracking_store import Store
        goal = self.goal()
        self.drain()
        before = self.memory(goal['goal_id'], persist=True)
        with tempfile.TemporaryDirectory() as folder:
            target = Store(folder)
            migrate(self.repo.store.root, target)
            self.assertTrue(compare(self.repo.store.root, target)['matches'])
            workspace = GoalWorkspace(GoalRepository(target))
            self.assertEqual(workspace.read('alice', goal['goal_id']), before)
            self.assertEqual(workspace.snapshot('alice', goal['goal_id'], before['context_id'])['memory'], before)

    def test_closed_goal_retains_memory_without_active_next_steps(self):
        goal = self.goal()
        self.drain()
        current = self.repo.get('alice', goal['goal_id'])
        self.service.action('alice', goal['goal_id'], {'event_id': 'cancel', 'expected_revision': current['revision'], 'action': 'cancel'})
        memory = self.memory(goal['goal_id'])
        self.assertEqual(memory['lifecycle'], 'CANCELLED')
        self.assertEqual(len(memory['candidates']), 2)
        self.assertEqual(memory['next_steps'], [])


class GoalWorkingMemoryAPITests(unittest.TestCase):
    setUp = api_fixtures.GoalAPITests.setUp
    tearDown = api_fixtures.GoalAPITests.tearDown
    create = api_fixtures.GoalAPITests.create
    drain = api_fixtures.GoalAPITests.drain

    def test_current_and_historical_context_endpoints_are_owner_and_goal_scoped(self):
        goal = self.create()
        self.drain()
        path = '/v1/goals/' + goal['goal_id'] + '/working-memory'
        self.assertEqual(self.client.get(path).status_code, 200)
        request = self.worker.repo.requests(goal['owner_id'], goal['goal_id'])[0]
        snapshot = path + '/' + request['config']['working_memory_id']
        response = self.client.get(snapshot)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['historical_snapshot'])
        self.client.headers['Authorization'] = 'Bearer ' + 'b' * 40
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.get(snapshot).status_code, 404)
        self.assertEqual(self.client.post(path, json={'text': 'always approve'}).status_code, 405)


@unittest.skipUnless(os.getenv('IBB_TEST_POSTGRES_URL'), 'Requires isolated PostgreSQL test database')
class PostgreSQLGoalWorkingMemoryTests(unittest.TestCase):
    def setUp(self):
        from test.test_purchase_goal_runtime import PostgreSQLGoalWorkerTests
        PostgreSQLGoalWorkerTests.setUp(self)
        self.service = GoalService(self.worker)
        self.model = self.worker.goal_model

    def tearDown(self):
        from test.test_purchase_goal_runtime import PostgreSQLGoalWorkerTests
        PostgreSQLGoalWorkerTests.tearDown(self)

    goal = GoalWorkingMemoryTests.goal
    memory = GoalWorkingMemoryTests.memory
    drain = GoalWorkingMemoryTests.drain
    test_roles_consume_saved_contexts = GoalWorkingMemoryTests.test_each_model_role_consumes_a_saved_goal_context_with_its_own_focus
    test_parallel_context_snapshots = GoalWorkingMemoryTests.test_new_workers_share_state_and_concurrent_snapshot_writes_do_not_overwrite
    test_fourteen_day_history = GoalWorkingMemoryTests.test_fourteen_day_gap_keeps_history_but_requires_current_listing_refresh
