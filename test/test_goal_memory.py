import copy
import time
import unittest

from inspectbeforebuy_api.goal_memory import GoalMemory
from inspectbeforebuy_api.goal_planner import messages, validate_plan
from test import test_goal_input as input_tests
from test import test_purchase_goal_runtime as runtime_tests


class GoalMemoryTests(unittest.TestCase):
    setUp = input_tests.InputServiceTests.setUp
    tearDown = input_tests.InputServiceTests.tearDown

    def source(self, event='source', **extra):
        goal = self.repo.create('alice', {'event_id': event, 'request': 'A phone at most USD 200 before tax', 'category': 'phone', **extra})
        self.service.action('alice', goal['goal_id'], {'event_id': 'close-' + event, 'expected_revision': goal['revision'], 'action': 'cancel'})
        return self.repo.get('alice', goal['goal_id'])

    def record(self, goal, **extra):
        return GoalMemory(self.repo).record('alice', goal['goal_id'], {'event_id': 'feedback-' + goal['goal_id'],
            'expected_revision': goal['revision'], 'outcome': 'decided_against', 'lesson': 'Compare the complete checkout price before deciding.',
            'topics': ['price'], 'reuse_for_future': True, 'confirmed': True, **extra})

    def target(self, event='target', owner='alice', **extra):
        return self.repo.create(owner, {'event_id': event, 'request': 'A phone at most USD 500 before tax', 'category': 'phone',
            'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 500, 'evidence_kind': 'seller_statement'}], **extra})

    def test_closure_alone_never_creates_experience_and_feedback_is_zero_inference(self):
        source = self.source()
        memory = GoalMemory(self.repo)
        self.assertEqual(memory.list('alice'), [])
        entry = self.record(source)
        self.assertEqual(entry['source_kind'], 'user_reported_experience')
        self.assertEqual(self.repo.requests('alice', source['goal_id']), [])
        self.assertEqual(memory.list('bob'), [])
        self.assertEqual(self.repo.preferences('alice'), [])

    def test_old_budget_and_price_are_context_not_current_requirements_or_device_evidence(self):
        self.record(self.source(), lesson='My old budget was USD 200. The old listing cost USD 173.')
        goal = self.target()
        self.assertEqual(goal['requirements'][0]['target'], 500)
        self.assertEqual(len(goal['experience_context']), 1)
        self.assertFalse(goal['experience_context'][0]['device_evidence'])
        packet = messages(goal, [])
        self.assertIn('historical lessons', packet[0]['content'])
        self.assertNotIn('experience:', str(goal['requirements']))
        proposed = {'schema_version': 'purchase-goal-plan-v1', 'title': 'Phone', 'category': 'phone', 'queries': ['used phone'],
            'requirements': [{'requirement_id': 'old-budget', 'attribute': 'storage_gb', 'operator': 'gte', 'target': 200,
                'evidence_kind': 'observation', 'buyer_quote': 'My old budget was USD 200'}], 'rationale': 'Invalid memory constraint'}
        with self.assertRaises(ValueError):
            validate_plan(proposed, goal)

    def test_category_owner_and_beneficiary_scope_do_not_leak(self):
        self.record(self.source())
        for owner, extra in [('bob', {}), ('alice', {'category': 'camera'}), ('alice', {'beneficiary': 'other', 'beneficiary_id': 'mother'})]:
            goal = self.target(event='target-' + owner + str(extra), owner=owner, **extra)
            self.assertEqual(goal['experience_context'], [])
            self.service.action(owner, goal['goal_id'], {'event_id': 'close', 'expected_revision': 1, 'action': 'cancel'})
        mother = self.source('mother', beneficiary='other', beneficiary_id='mother')
        self.record(mother)
        goal = self.target('for-mother', beneficiary='other', beneficiary_id='mother')
        self.assertEqual(len(goal['experience_context']), 1)
        self.assertEqual(goal['experience_context'][0]['source_goal_id'], mother['goal_id'])

    def test_history_only_expired_or_unrelated_topics_are_not_retrieved(self):
        self.record(self.source('history'), reuse_for_future=False)
        self.record(self.source('portable'), topics=['portability'], lesson='Light weight matters to me while travelling.')
        self.record(self.source('price'))
        goal = self.target()
        self.assertEqual(len(goal['experience_context']), 1)
        later = GoalMemory(self.repo, clock=lambda: time.time() + 366 * 86400)
        self.assertEqual(later.context('alice', goal), [])

    def test_forget_invalidates_saved_context_and_is_idempotent_and_owner_scoped(self):
        entry = self.record(self.source())
        goal = self.target()
        memory = GoalMemory(self.repo)
        payload = {'event_id': 'forget', 'expected_revision': 1}
        with self.assertRaises(KeyError):
            memory.forget('bob', entry['experience_id'], payload)
        for _ in range(2):
            memory.forget('alice', entry['experience_id'], payload)
        self.assertEqual(memory.list('alice')[0]['revision'], 2)
        self.assertEqual(self.service.view('alice', goal['goal_id'])['experience_context'], [])
        self.assertEqual(memory.validate_context('alice', goal, goal['experience_context']), [])
        self.assertEqual(memory.context('alice', goal), [])

    def test_versioned_feedback_cannot_silently_replace_existing_goal_context(self):
        source = self.source()
        entry = self.record(source)
        goal = self.target()
        memory = GoalMemory(self.repo)
        source = self.repo.get('alice', source['goal_id'])
        self.record(source, event_id='updated-feedback', expected_memory_revision=entry['revision'],
            lesson='I now compare return conditions as well as the full checkout price.')
        self.assertEqual(self.service.view('alice', goal['goal_id'])['experience_context'], [])
        self.service.action('alice', goal['goal_id'], {'event_id': 'apply', 'expected_revision': goal['revision'], 'action': 'apply_experiences'})
        current = self.service.view('alice', goal['goal_id'])
        self.assertEqual(current['experience_context'][0]['revision'], 2)
        self.assertEqual(current['requirements'], goal['requirements'])
        self.assertEqual(current['model_requests_used'], 0)

    def test_replay_and_invalid_outcomes_do_not_create_duplicate_memories(self):
        source = self.source()
        first = self.record(source)
        self.assertEqual(self.record(source)['revision'], 1)
        self.assertEqual(len(GoalMemory(self.repo).list('alice')), 1)
        open_goal = self.target()
        with self.assertRaises(ValueError):
            self.record(open_goal)
        with self.assertRaises(ValueError):
            self.record(self.repo.get('alice', source['goal_id']), event_id='invalid-purchase-experience', outcome='satisfied', expected_memory_revision=first['revision'])
        unnamed = self.source('unnamed', beneficiary='other')
        with self.assertRaises(ValueError):
            self.record(unnamed)

    def test_unknown_category_is_not_a_shared_cross_category_memory_bucket(self):
        source = self.source('unknown-category', category='unknown')
        with self.assertRaises(ValueError):
            self.record(source)
        self.record(source, reuse_for_future=False)
        goal = self.target(category='unknown')
        self.assertEqual(goal['experience_context'], [])

    def test_top_three_bound_and_twenty_paired_retrieval_journeys_keep_current_intent(self):
        for n in range(20):
            source = self.source('source-' + str(n))
            entry = self.record(source, lesson='I compare checkout price and shipping for purchase ' + str(n) + '.')
            goal = self.target('target-' + str(n))
            context = goal['experience_context']
            self.assertGreater(len(context), 0)
            self.assertLessEqual(len(context), 3)
            self.assertLessEqual(sum(len(c['lesson_excerpt']) for c in context), 720)
            self.assertTrue(all(not c['device_evidence'] and 'price' in c['topics'] for c in context))
            self.assertEqual(goal['requirements'][0]['target'], 500)
            self.service.action('alice', goal['goal_id'], {'event_id': 'close', 'expected_revision': goal['revision'], 'action': 'cancel'})

    def test_experiences_and_forget_receipts_survive_storage_migration(self):
        import tempfile
        from inspectbeforebuy_api.purchase_goal_store import GoalRepository
        from inspectbeforebuy_api.storage_migration import migrate, compare
        from inspectbeforebuy_api.tracking_store import Store
        active = self.record(self.source('active'))
        forgotten = self.record(self.source('forgotten'))
        GoalMemory(self.repo).forget('alice', forgotten['experience_id'], {'event_id': 'forget', 'expected_revision': 1})
        target_goal = self.target()
        with tempfile.TemporaryDirectory() as folder:
            target = Store(folder)
            migrate(self.repo.store.root, target)
            self.assertTrue(compare(self.repo.store.root, target)['matches'])
            repository = GoalRepository(target)
            memories = GoalMemory(repository)
            self.assertEqual(len(memories.list('alice')), 2)
            context = memories.context('alice', repository.get('alice', target_goal['goal_id']))
            self.assertEqual([r['experience_id'] for r in context], [active['experience_id']])
            self.assertEqual(memories.list('bob'), [])


@unittest.skipUnless(__import__('os').getenv('IBB_TEST_POSTGRES_URL'), 'Requires isolated PostgreSQL test database')
class PostgreSQLGoalMemoryTests(GoalMemoryTests):
    def setUp(self):
        from inspectbeforebuy_api.purchase_goal_service import GoalService
        runtime_tests.PostgreSQLGoalWorkerTests.setUp(self)
        self.service = GoalService(self.worker)

    tearDown = runtime_tests.PostgreSQLGoalWorkerTests.tearDown

    def test_experiences_and_forget_receipts_survive_storage_migration(self):
        import tempfile
        from inspectbeforebuy_api.purchase_goal_store import GoalRepository
        from inspectbeforebuy_api.storage_migration import migrate, compare
        from inspectbeforebuy_api.tracking_store import Store
        with tempfile.TemporaryDirectory() as folder:
            source = GoalRepository(Store(folder))
            memory = GoalMemory(source)
            identities = []
            for n in range(2):
                goal = source.create('alice', {'event_id': 'source-' + str(n), 'request': 'A phone at most USD 200 before tax', 'category': 'phone'})
                source.mutate('alice', goal['goal_id'], 'closed', goal['revision'], {'closed': True}, lambda db, current: current.update(lifecycle='CANCELLED'))
                goal = source.get('alice', goal['goal_id'])
                identities.append(memory.record('alice', goal['goal_id'], {'event_id': 'feedback', 'expected_revision': goal['revision'],
                    'outcome': 'decided_against', 'lesson': 'Compare the complete checkout price.', 'topics': ['price'], 'reuse_for_future': True, 'confirmed': True}))
            memory.forget('alice', identities[1]['experience_id'], {'event_id': 'forget', 'expected_revision': 1})
            migrate(folder, self.repo.store)
            self.assertTrue(compare(folder, self.repo.store)['matches'])
            restored = GoalMemory(self.repo)
            self.assertEqual(len(restored.list('alice')), 2)
            target = self.target()
            self.assertEqual([r['experience_id'] for r in target['experience_context']], [identities[0]['experience_id']])
            self.assertEqual(restored.list('bob'), [])
