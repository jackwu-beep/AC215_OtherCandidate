from datetime import datetime, timedelta, timezone
import json
import time

from test.test_goal_input import InputServiceTests


class SupervisionTests(InputServiceTests):
    def create(self, **extra):
        return self.repo.create('alice', {'event_id': 'one', 'request': 'A phone at most USD 200',
            'deadline_at': (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(), **extra})

    def test_abandoned_queue_and_expired_lease_are_distinct_and_idle_is_free(self):
        goal = self.create()
        with self.repo.store.connect() as db:
            row = db.execute('SELECT id,payload FROM purchase_goal_jobs').fetchone()
            payload = json.loads(row[1]); payload['_queued_at'] = time.time() - 400
            db.execute('UPDATE purchase_goal_jobs SET payload=? WHERE id=?', (json.dumps(payload), row[0]))
        self.service.tick()
        value = self.repo.get('alice', goal['goal_id'])
        self.assertEqual(value['supervision']['reason'], 'worker_unavailable')
        self.assertEqual(value['deadline_summary']['requirements_revision'], 1)
        notices = self.repo.notices('alice')
        self.service.tick()
        self.assertEqual(notices, self.repo.notices('alice'))
        self.assertEqual(value['revision'], self.repo.get('alice', goal['goal_id'])['revision'])
        self.assertEqual(self.repo.requests('alice', goal['goal_id']), [])
        job = self.repo.claim('dead')
        with self.repo.store.connect() as db:
            db.execute('UPDATE purchase_goal_jobs SET lease_until=0 WHERE id=?', (job['job_id'],))
        self.service.tick()
        self.assertEqual(self.repo.get('alice', goal['goal_id'])['supervision']['reason'], 'expired_lease')
        recovered = self.repo.claim('replacement')
        self.assertGreater(recovered['generation'], job['generation'])
        self.assertFalse(self.repo.is_live(job))

    def test_deadline_saves_outcome_and_cancels_jobs(self):
        goal = self.create(deadline_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
        self.service.tick()
        current = self.repo.get('alice', goal['goal_id'])
        self.assertEqual(current['lifecycle'], 'EXPIRED')
        self.assertEqual(current['final_summary']['stop_reason'], 'decision_deadline')
        self.assertEqual(current['final_summary']['requirements_revision'], 1)
        self.assertIsNone(self.repo.claim('later'))

    def test_empty_pool_can_schedule_only_one_bounded_strategy_without_inference(self):
        goal = self.create()
        with self.repo.store.connect() as db:
            db.execute("UPDATE purchase_goal_jobs SET status='DONE'")
            goal.update(plan={'queries': ['phone']}, intent={'requirements': []}, phase='NO_MATCH_IN_SEARCHED_SCOPE',
                last_progress_at=(datetime.now(timezone.utc) - timedelta(hours=2)).isoformat())
            self.repo.write(db, goal)
        self.service.tick()
        current = self.repo.get('alice', goal['goal_id'])
        self.assertEqual(current['strategy_revision'], 2)
        self.assertEqual(current['supervision']['reason'], 'bounded_strategy_change')
        self.service.tick()
        self.assertEqual(self.repo.get('alice', goal['goal_id'])['strategy_revision'], 2)
        self.assertEqual(self.repo.requests('alice', goal['goal_id']), [])

    def test_queued_investigations_are_not_reported_as_no_match(self):
        goal = self.repo.create('alice', {'event_id': 'waiting', 'request': 'A phone at most USD 200, battery at least 90%',
            'budget_scope': 'before_tax', 'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200, 'evidence_kind': 'seller_statement'},
                {'requirement_id': 'battery', 'attribute': 'battery_health_pct',
                'operator': 'gte', 'target': 90, 'evidence_kind': 'observation'}]})
        for _ in range(100):
            if not self.service.worker.run_once():
                break
        self.service.tick()
        current = self.repo.get('alice', goal['goal_id'])
        self.assertEqual(current['phase'], 'WAITING')
        self.assertEqual(current['supervision']['reason'], 'waiting_for_evidence')
        self.assertFalse(any(n['reason'] == 'no_match' for n in self.repo.notices('alice')))
