from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest

from contracts.purchase_goals import CreateGoal
from inspectbeforebuy_api.purchase_goal_store import GoalRepository
from inspectbeforebuy_api.tracking_store import Store, Conflict


class GoalStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.repo = GoalRepository(self.store)

    def tearDown(self):
        self.temp.cleanup()

    def create(self, owner='alice', event='one', **values):
        return self.repo.create(owner, {'event_id': event, 'request': 'A useful used phone under USD 200', **values})

    def test_ranking_coalesces_only_queued_work_for_the_same_goal_revision(self):
        goal, other = self.create(), self.create('bob')
        with self.store.connect() as db:
            first = self.repo.enqueue(db, goal, 'RANK', 'search')
            for item in range(34):
                self.assertEqual(self.repo.enqueue(db, goal, 'RANK', ['detail', item]), first)
            self.assertNotEqual(self.repo.enqueue(db, other, 'RANK', 'search'), first)
            newer = dict(goal, requirements_revision=goal['requirements_revision'] + 1)
            self.assertNotEqual(self.repo.enqueue(db, newer, 'RANK', 'search'), first)
            db.execute("UPDATE purchase_goal_jobs SET status='RUNNING' WHERE id=?", (first,))
            followup = self.repo.enqueue(db, goal, 'RANK', 'new-detail')
            self.assertNotEqual(followup, first)
            self.assertEqual(self.repo.enqueue(db, goal, 'RANK', 'last-detail'), followup)

    def test_create_replay_and_owner_scoping(self):
        first = self.create()
        self.assertEqual(self.create(), first)
        self.assertNotEqual(self.create('bob')['goal_id'], first['goal_id'])
        with self.assertRaises(KeyError):
            self.repo.get('bob', first['goal_id'])
        with self.assertRaises(Conflict):
            self.create(request='Different phone')
        self.assertEqual(len(self.repo.list('alice')), 1)

    def test_goal_requires_aware_deadline_and_nonempty_request(self):
        for value in [{'deadline_at': '2026-11-04T12:00:00'}, {'request': '   '}]:
            with self.assertRaises(ValueError):
                CreateGoal(event_id='one', **({'request': 'Phone'} | value))

    def test_concurrent_creation_is_one_goal_and_job(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            goals = list(pool.map(lambda _: self.create(), range(12)))
        self.assertEqual(len({g['goal_id'] for g in goals}), 1)
        self.assertIsNotNone(self.repo.claim('one'))
        self.assertIsNone(self.repo.claim('two'))

    def test_requirement_update_invalidates_and_fences_worker(self):
        goal = self.create()
        old = self.repo.claim('old')
        changed = self.repo.change('alice', goal['goal_id'], 'edit', 1, 'Phone under USD 250', [])
        self.assertEqual(changed['requirements_revision'], 2)
        self.assertEqual(changed['recommendations'], [])
        self.assertFalse(self.repo.finish(old))
        current = self.repo.claim('new')
        self.assertEqual(current['requirements_revision'], 2)
        self.assertEqual(self.repo.change('alice', goal['goal_id'], 'edit', 1, 'Phone under USD 250', []), changed)

    def test_progress_does_not_change_requirements_revision(self):
        goal = self.create()
        job = self.repo.claim('worker')
        self.assertTrue(self.repo.finish(job, lambda db, g: g.update(phase='DISCOVERING')))
        current = self.repo.get('alice', goal['goal_id'])
        self.assertEqual(current['requirements_revision'], 1)
        self.assertEqual(current['revision'], 2)

    def test_mutation_conflict_rolls_back_event(self):
        goal = self.create()
        with self.assertRaises(Conflict):
            self.repo.change('alice', goal['goal_id'], 'edit', 99, 'New phone', [])
        changed = self.repo.change('alice', goal['goal_id'], 'edit', 1, 'New phone', [])
        self.assertEqual(changed['revision'], 2)

    def test_one_job_can_only_be_claimed_once(self):
        self.create()
        with ThreadPoolExecutor(max_workers=6) as pool:
            jobs = list(pool.map(lambda n: self.repo.claim(str(n)), range(12)))
        self.assertEqual(sum(j is not None for j in jobs), 1)

    def test_worker_pool_limits_and_owner_fairness(self):
        for n in range(3):
            self.create(event=str(n))
        bob = self.create('bob')
        first = self.repo.claim('w1')
        second = self.repo.claim('w2')
        self.assertEqual({first['owner_id'], second['owner_id']}, {'alice', 'bob'})
        self.repo.claim('w3')
        self.assertIsNone(self.repo.claim('w4'))
        self.assertIn(bob['goal_id'], [first['goal_id'], second['goal_id']])

    def test_expired_worker_is_fenced(self):
        self.create()
        first = self.repo.claim('old', lease_seconds=-1)
        second = self.repo.claim('new')
        self.assertGreater(second['generation'], first['generation'])
        self.assertFalse(self.repo.heartbeat(first))
        self.assertFalse(self.repo.finish(first))
        self.assertTrue(self.repo.finish(second))

    def test_cancelled_goal_cannot_start_or_finish_work(self):
        goal = self.create()
        job = self.repo.claim('worker')
        self.repo.mutate('alice', goal['goal_id'], 'cancel', 1, {'action': 'cancel'}, lambda db, g: g.update(lifecycle='CANCELLED'))
        self.assertFalse(self.repo.finish(job))
        self.assertIsNone(self.repo.claim('new'))

    def test_shared_budget_is_not_reset_by_requirement_update(self):
        goal = self.create(limits={'model_requests': 2})
        job = self.repo.claim('worker')
        first, old = self.repo.reserve_request(job, 'one', [], {})
        self.assertIsNone(old)
        self.assertEqual(self.repo.reserve_request(job, 'one', [], {})[1]['status'], 'STARTED')
        self.repo.receipt(first, 'UNKNOWN', {'reason': 'model_timeout'})
        self.repo.change('alice', goal['goal_id'], 'change', 1, 'A different phone', [])
        updated = self.repo.claim('new')
        self.repo.reserve_request(updated, 'two', [], {})
        with self.assertRaisesRegex(ValueError, 'goal_model_budget_exhausted'):
            self.repo.reserve_request(updated, 'three', [], {})
        self.assertEqual(len(self.repo.requests('alice', goal['goal_id'])), 2)

    def test_receipts_are_immutable_and_private(self):
        goal = self.create()
        job = self.repo.claim('worker')
        request, _ = self.repo.reserve_request(job, 'one', [], {})
        self.repo.receipt(request, 'SUCCEEDED', {'data': {'value': 1}})
        self.repo.receipt(request, 'REJECTED', {'data': {'value': 2}})
        self.assertEqual(self.repo.requests('alice', goal['goal_id'])[0]['output']['data']['value'], 1)
        with self.assertRaises(KeyError):
            self.repo.requests('bob', goal['goal_id'])

    def test_preferences_are_scoped_versioned_and_explicit(self):
        first = self.repo.preference('alice', 'phone', 0, 'Minor scuffs are fine', 'one')
        self.assertEqual(self.repo.preference('alice', 'phone', 0, 'Minor scuffs are fine', 'one'), first)
        self.assertEqual(self.repo.preferences('bob'), [])
        second = self.repo.preference('alice', 'phone', 1, '', 'forget')
        self.assertEqual(second['revision'], 2)
        self.assertEqual(second['history'][0]['text'], 'Minor scuffs are fine')
        self.assertEqual(self.repo.preferences('alice', 'camera'), [])

    def test_notices_deduplicate_and_are_private(self):
        goal = self.create()
        with self.store.connect() as db:
            for _ in range(2):
                self.repo.notice(db, goal, 'waiting', 'Waiting for evidence')
        self.assertEqual(len(self.repo.notices('alice')), 1)
        self.assertEqual(self.repo.notices('bob'), [])
