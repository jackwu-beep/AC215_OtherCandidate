import copy
from datetime import datetime,timedelta,timezone
import json
from unittest import TestCase,skipUnless
from unittest.mock import patch

from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.ebay import EbayError,normalize_item
from inspectbeforebuy_api.goal_exceptions import active,proposals,requirements
from inspectbeforebuy_api.goal_working_memory import GoalWorkspace
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.tracking_store import Conflict
from test import test_purchase_goal_worker as helpers


class AvailabilityExceptionTests(TestCase):
    setUp=helpers.GoalWorkerTests.setUp
    tearDown=helpers.GoalWorkerTests.tearDown
    goal=helpers.GoalWorkerTests.goal
    drain=helpers.GoalWorkerTests.drain

    def change_market(self,item_id,**changes):
        raw=copy.deepcopy(self.market.items[item_id]['raw']);raw.update(changes)
        self.market.items[item_id].update(raw=raw,item=normalize_item(raw),sha256=digest(raw))

    def refresh(self,goal,candidate):
        service=GoalService(self.worker)
        service.action('alice',goal['goal_id'],{'event_id':'refresh-'+str(self.repo.get('alice',goal['goal_id'])['revision']),
            'expected_revision':self.repo.get('alice',goal['goal_id'])['revision'],'action':'refresh_candidate','candidate_id':candidate['candidate_id']})

    def battery_goal(self,kind='observation'):
        for identity in self.market.items:self.change_market(identity,description='Battery health is 89%. Light scratches on screen.')
        goal=self.goal(request='A phone with at least 90% battery health',requirements=[{'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':kind}])
        self.drain()
        return goal,self.repo.candidates('alice',goal['goal_id'])[0]

    def accept(self,goal,candidate,event='accept'):
        proposal=proposals(self.repo.get('alice',goal['goal_id']),candidate)[0]
        data={'event_id':event,'expected_revision':self.repo.get('alice',goal['goal_id'])['revision'],
            'candidate_version':candidate['version'],'action':'accept','requirement_id':'battery',
            'proposal_id':proposal['proposal_id'],'confirmed':True}
        GoalService(self.worker).exception('alice',goal['goal_id'],candidate['candidate_id'],data)
        return data

    def test_sold_before_investigation_spends_no_candidate_model_calls(self):
        for identity in self.market.items:self.change_market(identity,estimatedAvailabilities=[{'estimatedAvailabilityStatus':'OUT_OF_STOCK','estimatedAvailableQuantity':0,'estimatedSoldQuantity':1}])
        goal=self.goal();self.drain()
        self.assertEqual([r['config']['role'] for r in self.repo.requests('alice',goal['goal_id'])],['goal'])
        self.assertTrue(all(c['status']=='UNAVAILABLE' and not c.get('case_id') for c in self.repo.candidates('alice',goal['goal_id'])))

    def test_sold_refresh_withdraws_recommendation_and_cancels_pending_work(self):
        goal=self.goal();self.drain();candidate=self.repo.candidates('alice',goal['goal_id'])[0]
        before=len(self.repo.requests('alice',goal['goal_id']))
        self.change_market(candidate['item_id'],estimatedAvailabilities=[{'estimatedRemainingQuantity':0,'estimatedSoldQuantity':1}])
        with self.store.connect() as db:
            self.repo.enqueue(db,self.repo.get('alice',goal['goal_id']),'INVESTIGATE','old-queued',candidate_id=candidate['candidate_id'])
        self.refresh(goal,candidate);self.drain()
        current=self.repo.candidate('alice',goal['goal_id'],candidate['candidate_id'])
        self.assertEqual(current['status'],'UNAVAILABLE')
        self.assertNotIn(candidate['candidate_id'],GoalService(self.worker).view('alice',goal['goal_id'])['recommendations'])
        self.assertEqual(len(self.repo.requests('alice',goal['goal_id'])),before)
        with self.store.connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM purchase_goal_jobs WHERE candidate_id=? AND kind='INVESTIGATE' AND status IN ('QUEUED','RUNNING')",(candidate['candidate_id'],)).fetchone())
        self.assertEqual(GoalWorkspace(self.repo).read('alice',goal['goal_id'])['candidates'][0]['state'],'UNAVAILABLE')

    def test_stale_queued_investigation_checks_market_before_spending(self):
        goal=self.goal();self.drain();candidate=self.repo.candidates('alice',goal['goal_id'])[0]
        before=len(self.repo.requests('alice',goal['goal_id']))
        candidate['snapshot']['fetched_at']=(datetime.now(timezone.utc)-timedelta(minutes=6)).isoformat()
        with self.store.connect() as db:
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),candidate['candidate_id']))
            self.repo.enqueue(db,self.repo.get('alice',goal['goal_id']),'INVESTIGATE','stale-resume',candidate_id=candidate['candidate_id'])
        self.change_market(candidate['item_id'],itemEndDate='2020-01-01T00:00:00Z')
        self.drain()
        self.assertEqual(self.repo.candidate('alice',goal['goal_id'],candidate['candidate_id'])['status'],'UNAVAILABLE')
        self.assertEqual(len(self.repo.requests('alice',goal['goal_id'])),before)

    def test_listing_404_is_unavailable_but_access_errors_remain_errors(self):
        for code,status in [('ebay_item_unavailable',404),('ebay_access_denied',403),('ebay_rate_limited',429)]:
            goal=self.goal(event=code);self.drain();candidate=self.repo.candidates('alice',goal['goal_id'])[0]
            self.refresh(goal,candidate);before=len(self.repo.requests('alice',goal['goal_id']))
            with patch.object(self.market,'detail',side_effect=EbayError(status,code,'source error')):self.drain()
            current=self.repo.candidate('alice',goal['goal_id'],candidate['candidate_id'])
            self.assertEqual(current['status'],'UNAVAILABLE' if status==404 else 'DETAIL_FAILED')
            self.assertEqual(len(self.repo.requests('alice',goal['goal_id'])),before)

    def test_sold_quantity_alone_does_not_hide_remaining_units(self):
        identity=next(iter(self.market.items))
        self.change_market(identity,estimatedAvailabilities=[{'estimatedAvailabilityStatus':'IN_STOCK','estimatedAvailableQuantity':5,'estimatedSoldQuantity':4,'estimatedRemainingQuantity':1}])
        self.assertIsNone(self.market.items[identity]['item']['unavailable_reason'])

    def test_refresh_fences_a_claimed_investigation(self):
        goal=self.goal();self.drain();candidate=self.repo.candidates('alice',goal['goal_id'])[0]
        with self.store.connect() as db:
            identity=self.repo.enqueue(db,self.repo.get('alice',goal['goal_id']),'INVESTIGATE','claimed-before-refresh',candidate_id=candidate['candidate_id'])
        job=self.repo.claim('old-worker',job_id=identity)
        self.assertTrue(self.repo.is_live(job))
        self.refresh(goal,candidate)
        self.assertFalse(self.repo.is_live(job))
        self.assertFalse(self.repo.finish(job,lambda *_:self.fail('stale worker committed')))

    def test_sold_listing_blocks_seller_send_and_poll_before_network(self):
        from inspectbeforebuy_api.goal_messages import GoalMessages
        goal=self.goal();self.drain();candidate=self.repo.candidates('alice',goal['goal_id'])[0]
        self.change_market(candidate['item_id'],estimatedAvailabilities=[{'estimatedRemainingQuantity':0}])
        self.refresh(goal,candidate);self.drain()
        messages=GoalMessages(GoalService(self.worker),client_factory=lambda *_:self.fail('seller network was called'))
        with self.assertRaisesRegex(Conflict,'listing_unavailable'):
            messages.send('alice',goal['goal_id'],candidate['candidate_id'],{'confirmed':True})
        with self.assertRaisesRegex(Conflict,'listing_unavailable'):
            messages.poll('alice',goal['goal_id'],candidate['candidate_id'])

    def test_near_match_never_auto_relaxes_and_confirmation_is_listing_scoped(self):
        goal,candidate=self.battery_goal();self.assertFalse(candidate.get('case_id'))
        self.assertEqual(len(self.repo.requests('alice',goal['goal_id'])),1)
        with self.assertRaisesRegex(ValueError,'conditions_need_confirmation'):
            GoalService(self.worker).feedback('alice',goal['goal_id'],candidate['candidate_id'],{'event_id':'unconfirmed-deeper',
                'expected_revision':self.repo.get('alice',goal['goal_id'])['revision'],'action':'deeper'})
        before=self.repo.get('alice',goal['goal_id'])
        data=self.accept(goal,candidate)
        GoalService(self.worker).exception('alice',goal['goal_id'],candidate['candidate_id'],data)
        self.drain()
        current=self.repo.get('alice',goal['goal_id']);selected=self.repo.candidate('alice',goal['goal_id'],candidate['candidate_id'])
        self.assertEqual(current['requirements'],before['requirements'])
        self.assertEqual(current['intent'],before['intent'])
        self.assertEqual(requirements(current,selected)[0]['target'],89)
        self.assertEqual(requirements(current,selected)[0]['evidence_kind'],'observation')
        self.assertNotIn(candidate['candidate_id'],current['recommendations'])
        other=next(c for c in self.repo.candidates('alice',goal['goal_id']) if c['candidate_id']!=candidate['candidate_id'])
        self.assertFalse(other.get('case_id'))
        self.assertEqual(requirements(current,other)[0]['target'],90)
        record=self.worker.engine({}).repo.get(selected['case_id'])
        self.assertIn('Review listing photos for disclosed wear or scratches',record['intent']['use'])
        self.assertIn('Light scratches',record['product']['description'])
        memory=GoalWorkspace(self.repo).read('alice',goal['goal_id'])
        self.assertTrue(next(c for c in memory['candidates'] if c['candidate_id']==candidate['candidate_id'])['accepted_listing_exceptions'])

    def test_exception_still_needs_unit_evidence_then_can_recommend_and_revoke(self):
        goal,candidate=self.battery_goal();self.accept(goal,candidate);self.drain()
        service=GoalService(self.worker);current=self.repo.get('alice',goal['goal_id'])
        self.assertNotIn(candidate['candidate_id'],current['recommendations'])
        service.evidence('alice',goal['goal_id'],candidate['candidate_id'],{'event_id':'unit-proof','expected_revision':current['revision'],'evidence':[
            {'evidence_id':'unit-battery89','attribute':'battery_health_pct','value':89,'kind':'observation','text':'Current exact-unit battery screenshot shows 89%.','subject':candidate['item_id'],'time':'current','certainty':'asserted'}]})
        self.drain();current=self.repo.get('alice',goal['goal_id']);candidate=self.repo.candidate('alice',goal['goal_id'],candidate['candidate_id'])
        self.assertIn(candidate['candidate_id'],current['recommendations'],json.dumps({'result':candidate.get('result'),'error':current.get('last_error'),'status':candidate['status']}))
        service.exception('alice',goal['goal_id'],candidate['candidate_id'],{'event_id':'revoke','expected_revision':current['revision'],
            'candidate_version':candidate['version'],'action':'revoke','requirement_id':'battery','confirmed':True})
        self.drain()
        self.assertNotIn(candidate['candidate_id'],self.repo.get('alice',goal['goal_id'])['recommendations'])

    def test_exception_does_not_survive_changed_claim_or_requirement(self):
        goal,candidate=self.battery_goal();self.accept(goal,candidate)
        current=self.repo.get('alice',goal['goal_id']);candidate=self.repo.candidate('alice',goal['goal_id'],candidate['candidate_id'])
        self.assertTrue(active(current,candidate))
        changed=copy.deepcopy(candidate);changed['snapshot']['item']['description']='Battery health is 88%.'
        self.assertFalse(active(current,changed))
        current['requirements_revision']+=1
        self.assertFalse(active(current,candidate))

    def test_stale_or_sold_or_changed_proposal_cannot_be_accepted(self):
        goal,candidate=self.battery_goal();proposal=proposals(self.repo.get('alice',goal['goal_id']),candidate)[0]
        service=GoalService(self.worker)
        body={'event_id':'bad','expected_revision':self.repo.get('alice',goal['goal_id'])['revision'],
            'candidate_version':candidate['version'],'action':'accept','requirement_id':'battery','proposal_id':'0'*64,'confirmed':True}
        with self.assertRaisesRegex(ValueError,'proposal_changed'):service.exception('alice',goal['goal_id'],candidate['candidate_id'],body)
        body['proposal_id']=proposal['proposal_id']
        other=next(c for c in self.repo.candidates('alice',goal['goal_id']) if c['candidate_id']!=candidate['candidate_id'])
        with self.assertRaisesRegex(ValueError,'proposal_changed'):service.exception('alice',goal['goal_id'],other['candidate_id'],body)
        body['candidate_version']+=1
        with self.assertRaises(Conflict):service.exception('alice',goal['goal_id'],candidate['candidate_id'],body)
        candidate['snapshot']['item']['unavailable_reason']='Sold'
        self.assertFalse(proposals(self.repo.get('alice',goal['goal_id']),candidate))
        candidate['snapshot']['item']['unavailable_reason']=None
        candidate['snapshot']['fetched_at']='2020-01-01T00:00:00+00:00'
        self.assertFalse(proposals(self.repo.get('alice',goal['goal_id']),candidate))

    def test_large_mismatches_are_not_presented_as_near_matches(self):
        goal,candidate=self.battery_goal()
        candidate['snapshot']['item']['description']='Battery health is 79%.'
        self.assertFalse(proposals(self.repo.get('alice',goal['goal_id']),candidate))

    def test_http_exception_requires_confirmation_and_is_owner_scoped(self):
        from fastapi.testclient import TestClient
        from inspectbeforebuy_api.goals_app import create_goal_app
        goal,candidate=self.battery_goal();current=self.repo.get('alice',goal['goal_id'])
        proposal=proposals(current,candidate)[0]
        body={'event_id':'http-accept','expected_revision':current['revision'],'candidate_version':candidate['version'],
            'action':'accept','requirement_id':'battery','proposal_id':proposal['proposal_id'],'confirmed':True}
        app=create_goal_app(self.store,authenticate=lambda request:request.headers.get('x-test-owner','alice'),worker_factory=lambda:self.worker)
        with TestClient(app) as client:
            path='/v1/goals/'+goal['goal_id']+'/candidates/'+candidate['candidate_id']+'/exceptions'
            self.assertEqual(client.post(path,json={**body,'confirmed':False}).status_code,422)
            self.assertEqual(client.post(path,json=body,headers={'x-test-owner':'bob'}).status_code,404)
            response=client.post(path,json=body)
            self.assertEqual(response.status_code,200,response.text)
            selected=next(c for c in response.json()['candidates'] if c['candidate_id']==candidate['candidate_id'])
            self.assertEqual(selected['accepted_exceptions'][0]['disclosed_value'],89)
            self.assertIn(path.replace(goal['goal_id'],'{identity}').replace(candidate['candidate_id'],'{candidate_id}'),client.get('/openapi.json').json()['paths'])


@skipUnless(__import__('os').getenv('IBB_TEST_POSTGRES_URL'),'Requires isolated PostgreSQL test database')
class AvailabilityExceptionPostgresTests(AvailabilityExceptionTests):
    def setUp(self):
        import os
        from uuid import uuid4
        from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
        from inspectbeforebuy_api.tracking_store import Store
        super().setUp()
        self.schema='availability_'+uuid4().hex
        old=self.worker
        self.worker=GoalWorker(Store(self.temp.name,database_url=os.environ['IBB_TEST_POSTGRES_URL'],database_schema=self.schema),
            goal_model=old.goal_model,planner_model=old.planner_model,reviewer_model=old.reviewer_model,market=self.market,sources=old.sources)
        self.repo=self.worker.repo;self.store=self.repo.store

    def tearDown(self):
        import os
        from contextlib import closing
        import psycopg2
        with closing(psycopg2.connect(os.environ['IBB_TEST_POSTGRES_URL'])) as db:
            db.autocommit=True
            db.cursor().execute('DROP SCHEMA "'+self.schema+'" CASCADE')
        super().tearDown()
