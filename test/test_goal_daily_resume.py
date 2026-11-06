from datetime import datetime, timedelta, timezone
import copy
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from inspectbeforebuy_api.tracking_store import Store
from test import test_purchase_goal_api as fixtures


class DailyResumeTests(unittest.TestCase):
    def setUp(self):
        self.config=patch.dict(os.environ,{'IBB_GOAL_USER_DAILY_REQUESTS':'1','IBB_GOAL_GLOBAL_DAILY_REQUESTS':'1000'})
        self.config.start()
        self.base=fixtures.GoalAPITests();self.base.setUp()
        self.goal=self.base.create();self.base.drain()
        self.identity=self.goal['goal_id'];self.owner=self.goal['owner_id']

    def tearDown(self):
        self.base.tearDown();self.config.stop()

    def reset_test_day(self):
        yesterday=(datetime.now(timezone.utc)-timedelta(days=1)).isoformat()
        with self.base.store.connect() as db:
            for identity,raw in db.execute('SELECT id,payload FROM purchase_goal_requests'):
                value=json.loads(raw);value['reserved_at']=yesterday
                db.execute('UPDATE purchase_goal_requests SET payload=? WHERE id=?',(json.dumps(value),identity))

    def count_queued(self):
        with self.base.store.connect() as db:
            return db.execute("SELECT COUNT(*) FROM purchase_goal_jobs WHERE goal_id=? AND status='QUEUED'",(self.identity,)).fetchone()[0]

    def test_wait_is_free_and_available_daily_allowance_resumes_once_until_recommendation(self):
        self.base.service.tick()
        value=self.base.service.view(self.owner,self.identity)
        self.assertEqual(value['progress']['stage'],'RATE_LIMITED')
        self.assertTrue(value['quota_wait']['automatic'])
        self.assertEqual(value['model_requests_used'],1)
        self.base.service.tick();self.base.drain()
        self.assertEqual(self.base.service.view(self.owner,self.identity)['model_requests_used'],1)
        for _ in range(4):
            self.reset_test_day();self.base.service.tick()
            count=self.count_queued();self.base.service.tick()
            self.assertEqual(self.count_queued(),count)
            self.base.drain()
        current=self.base.service.view(self.owner,self.identity)
        self.assertEqual(current['model_requests_used'],5)
        self.assertEqual(len(current['recommendations']),2)
        self.assertNotIn('quota_wait',current)

    def test_paused_and_cancelled_goals_never_resume_old_work(self):
        for action in ('pause','cancel'):
            with self.subTest(action=action):
                value=self.base.service.view(self.owner,self.identity)
                if value['lifecycle']!='OPEN':break
                self.base.service.action(self.owner,self.identity,{'event_id':action,'expected_revision':value['revision'],'action':action})
                self.reset_test_day();self.base.service.tick()
                self.assertEqual(self.count_queued(),0)
                if action=='pause':
                    paused=self.base.service.view(self.owner,self.identity)
                    self.base.service.action(self.owner,self.identity,{'event_id':'resume','expected_revision':paused['revision'],'action':'resume'})
                    self.base.drain()
        self.assertEqual(self.base.service.view(self.owner,self.identity)['lifecycle'],'CANCELLED')

    def test_unknown_request_outcome_blocks_automatic_resume(self):
        self.reset_test_day()
        with self.base.store.connect() as db:
            row=db.execute('SELECT id FROM purchase_goal_requests LIMIT 1').fetchone()
            db.execute("UPDATE purchase_goal_requests SET status='UNKNOWN' WHERE id=?",(row[0],))
        self.base.service.tick()
        value=self.base.service.view(self.owner,self.identity)
        self.assertEqual(value['last_error'],'goal_prior_model_outcome_unknown')
        self.assertEqual(self.count_queued(),0)
        self.assertEqual(value['model_requests_used'],1)

    def test_lifetime_model_allowance_is_not_refunded_by_daily_rollover(self):
        self.reset_test_day();self.base.service.tick();self.base.drain()
        self.reset_test_day()
        with self.base.store.connect() as db:
            goal=self.base.worker.repo.get(self.owner,self.identity,db)
            goal['limits']['model_requests']=2
            self.base.worker.repo.write(db,goal)
        self.base.service.tick()
        value=self.base.service.view(self.owner,self.identity)
        self.assertEqual(value['last_error'],'goal_model_budget_exhausted')
        self.assertEqual(value['model_requests_used'],2)
        self.assertEqual(self.count_queued(),0)

    def test_expired_goal_and_changed_requirements_cannot_resume_stale_cases(self):
        self.reset_test_day()
        with self.base.store.connect() as db:
            goal=self.base.worker.repo.get(self.owner,self.identity,db)
            goal['requirements_revision']+=1
            self.base.worker.repo.write(db,goal)
        self.base.service.tick()
        self.assertEqual(self.count_queued(),0)
        with self.base.store.connect() as db:
            goal=self.base.worker.repo.get(self.owner,self.identity,db)
            goal['requirements_revision']-=1
            goal['deadline_at']=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()
            self.base.worker.repo.write(db,goal)
        self.base.service.tick()
        self.assertEqual(self.base.service.view(self.owner,self.identity)['lifecycle'],'EXPIRED')
        self.assertEqual(self.count_queued(),0)

    def test_global_quota_also_defers_a_different_owner_plan(self):
        with patch.dict(os.environ,{'IBB_GOAL_GLOBAL_DAILY_REQUESTS':'1'}):
            other=self.base.worker.repo.create('bob',{'event_id':'other','request':'A phone','is_simulated':True})
            self.base.drain();self.base.service.tick()
            saved=self.base.service.view('bob',other['goal_id'])
            self.assertEqual(saved['progress']['stage'],'RATE_LIMITED')
            self.assertEqual(saved['model_requests_used'],0)
            with self.base.store.connect() as db:
                value=self.base.worker.repo.get('bob',other['goal_id'],db)
                value['daily_quota_step']['payload']['_queued_at']=0
                self.base.worker.repo.write(db,value)
            self.reset_test_day();self.base.service.tick()
            with self.base.store.connect() as db:
                jobs=[json.loads(raw) for raw, in db.execute("SELECT payload FROM purchase_goal_jobs WHERE goal_id=? AND status='QUEUED'",(other['goal_id'],))]
            self.assertTrue(jobs)
            self.assertTrue(all(p['_queued_at']>datetime.now(timezone.utc).timestamp()-60 for p in jobs))
            self.base.drain()
            with self.base.store.connect() as db:
                today=datetime.now(timezone.utc).date().isoformat()
                used=sum(json.loads(raw)['reserved_at'].startswith(today) for raw, in db.execute('SELECT payload FROM purchase_goal_requests'))
            self.assertEqual(used,1)

    def test_replacement_worker_resumes_persisted_daily_wait(self):
        self.base.service.tick();self.reset_test_day()
        worker=self.base.factory()
        from inspectbeforebuy_api.purchase_goal_service import GoalService
        service=GoalService(worker);service.tick()
        self.assertGreater(self.count_queued(),0)
        count=self.count_queued();service.tick()
        self.assertEqual(self.count_queued(),count)

    def make_snapshots_stale(self):
        with self.base.store.connect() as db:
            for identity,raw in db.execute('SELECT id,payload FROM purchase_goal_candidates WHERE goal_id=?',(self.identity,)):
                value=json.loads(raw);value['snapshot']['fetched_at']=(datetime.now(timezone.utc)-timedelta(days=1)).isoformat()
                db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(value),identity))

    def test_stale_listing_is_refreshed_before_spending_another_model_request(self):
        self.reset_test_day();self.make_snapshots_stale()
        events=[];detail=self.base.market.detail;complete=self.base.worker.planner_model.complete
        def read(*args):
            events.append('detail');return detail(*args)
        def model(*args):
            events.append('model');return complete(*args)
        with patch.object(self.base.market,'detail',side_effect=read),patch.object(self.base.worker.planner_model,'complete',side_effect=model):
            self.base.service.tick();self.base.drain()
        self.assertEqual(events[:2],['detail','model'])
        self.assertEqual(self.base.service.view(self.owner,self.identity)['model_requests_used'],2)

    def test_refreshed_over_budget_listing_is_rejected_without_more_model_calls(self):
        self.reset_test_day();self.make_snapshots_stale();detail=self.base.market.detail
        def more_expensive(*args):
            value=copy.deepcopy(detail(*args));value['item']['listing_facts']['item_price']['amount_minor']=25000
            return value
        with patch.object(self.base.market,'detail',side_effect=more_expensive):
            self.base.service.tick();self.base.drain()
        value=self.base.service.view(self.owner,self.identity)
        self.assertEqual(value['model_requests_used'],1)
        self.assertTrue(any(c['status']=='REJECTED' for c in value['candidates']))

    def test_exhausted_detail_allowance_does_not_resume_analysis_on_stale_facts(self):
        self.reset_test_day();self.make_snapshots_stale()
        with self.base.store.connect() as db:
            goal=self.base.worker.repo.get(self.owner,self.identity,db);goal['detail_count']=goal['limits']['candidate_details']
            self.base.worker.repo.write(db,goal)
        self.base.service.tick()
        self.assertEqual(self.count_queued(),0)
        self.assertEqual(self.base.service.view(self.owner,self.identity)['last_error'],'goal_detail_budget_exhausted')


@unittest.skipUnless(os.getenv('IBB_TEST_POSTGRES_URL'),'Requires isolated PostgreSQL test database')
class PostgreSQLDailyResumeTests(DailyResumeTests):
    def setUp(self):
        self.schema='daily_resume_'+uuid4().hex
        with patch.object(fixtures,'Store',lambda root:Store(root,database_url=os.environ['IBB_TEST_POSTGRES_URL'],database_schema=self.schema)):
            super().setUp()

    def tearDown(self):
        from contextlib import closing
        import psycopg2
        super().tearDown()
        with closing(psycopg2.connect(os.environ['IBB_TEST_POSTGRES_URL'])) as db:
            db.autocommit=True
            db.cursor().execute('DROP SCHEMA "'+self.schema+'" CASCADE')
