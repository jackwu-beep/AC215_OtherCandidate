import copy
import json
import tempfile
import unittest

from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.goal_allocation import allocate
from inspectbeforebuy_api.goal_candidates import priority
from inspectbeforebuy_api.goal_review import battery_question, clean_reason, exclusion, explicit_battery, signals, feedback_options
from inspectbeforebuy_api.goal_working_memory import GoalWorkspace
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Conflict, Store
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


class GoalReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.market = MarketFixture()
        self.worker = GoalWorker(Store(self.temp.name), goal_model=GoalFixture(), planner_model=StagingModel(),
            reviewer_model=StagingModel(), market=self.market, sources=FixtureSources([]))
        self.repo, self.service = self.worker.repo, GoalService(self.worker)

    def tearDown(self):
        self.temp.cleanup()

    def create(self, owner='alice', event='one', requirements=None):
        return self.repo.create(owner, {'event_id': event, 'request': 'A phone at most USD 200 before tax',
            'budget_scope': 'before_tax', 'is_simulated': True, 'requirements': requirements or [
                {'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200, 'evidence_kind': 'seller_statement'}]})

    def drain(self):
        for _ in range(100):
            if not self.worker.run_once():
                return
        self.fail('worker did not idle')

    def feedback(self, goal, candidate, action, **values):
        return self.service.feedback('alice', goal['goal_id'], candidate['candidate_id'], {
            'event_id': values.pop('event_id', action), 'expected_revision': self.repo.get('alice', goal['goal_id'])['revision'],
            'action': action, **values})

    def test_unset_budget_explores_without_price_rejection_and_can_be_added_or_removed(self):
        from inspectbeforebuy_api.goal_input import GoalInputService
        inputs=GoalInputService(self.service)
        for scope in ['before_tax','all_in']:
            draft=inputs.preview('alice',{'request':'A phone, at least 128 GB, within 3 days','budget_scope':scope})
            self.assertTrue(draft['ready'],draft['clarifications'])
            identity=inputs.commit('alice',draft['draft_id'],'open-'+scope)['goal_id']
            self.drain()
            for candidate in self.repo.candidates('alice',identity):
                self.service.evidence('alice',identity,candidate['candidate_id'],{'event_id':'storage-'+candidate['candidate_id'],
                    'expected_revision':self.repo.get('alice',identity)['revision'],'evidence':[{'evidence_id':'unit-storage','attribute':'storage_gb',
                    'value':128,'kind':'observation','text':'This exact unit shows Storage 128 GB.','subject':candidate['item_id'],'time':'current','certainty':'asserted'}]})
                self.drain()
            self.assertEqual(len(self.service.view('alice',identity)['recommendations']),2)
            if scope=='all_in':
                continue
            for event,value,clear,count in [('cap',180.0,False,1),('uncap',None,True,2)]:
                update=inputs.preview('alice',{'request':'Update my purchase budget.','selected_goal_id':identity,'budget_usd':value,'clear_budget':clear})
                self.assertTrue(update['ready'],update['clarifications'])
                inputs.commit('alice',update['draft_id'],event)
                self.drain()
                self.assertEqual(len(self.service.view('alice',identity)['recommendations']),count)

    def test_meaningless_feedback_does_not_become_a_preference(self):
        for text in ['', '   ', '...', '哈哈哈哈', 'aaaaa', '123456', 'asdf', 'n/a', 'test', '\u200b']:
            self.assertEqual(clean_reason(text), '', text)
        for text in ['不接受划痕', 'no cracked screens', '太重', '贵', 'hot']:
            self.assertTrue(clean_reason(text), text)
        goal = self.create(); self.drain()
        candidate = self.repo.candidates('alice', goal['goal_id'])[0]
        view = self.feedback(goal, candidate, 'reject', reason_code='custom', note='asdf')
        self.assertNotIn(candidate['candidate_id'], view['recommendations'])
        self.assertEqual(view.get('review_notes', []), [])
        self.assertTrue(next(c for c in view['candidates'] if c['candidate_id'] == candidate['candidate_id'])['user_feedback']['reason_filtered'])
        with self.assertRaises(ValueError):
            self.feedback(goal, candidate, 'reject', event_id='bad-goal-note', reason_code='custom', note='...', scope='goal')

    def test_multiple_reasons_apply_atomically_and_can_be_removed_independently(self):
        self.worker.market = MarketFixture((160,170,180))
        for snapshot, description in zip(self.worker.market.items.values(), ['Wi-Fi only. SIM tray missing', 'Wi-Fi only', 'SIM tray missing']):
            snapshot['item']['description'] = description
        goal=self.create(); self.drain()
        candidate=self.repo.candidates('alice',goal['goal_id'])[0]
        view=self.feedback(goal,candidate,'reject',reason_codes=['wifi_only','missing_sim_tray'],scope='goal')
        self.assertEqual({r['reason_code'] for r in view['review_rules']},{'wifi_only','missing_sim_tray'})
        memory=GoalWorkspace(self.repo).read('alice',goal['goal_id'])
        self.assertEqual(memory['candidate_feedback'][0]['reason_codes'],['wifi_only','missing_sim_tray'])
        self.assertEqual(view['recommendations'],[])
        view=self.feedback(goal,candidate,'forget_rule',event_id='forget-wifi',reason_code='wifi_only')
        self.assertEqual([r['reason_code'] for r in view['review_rules']],['missing_sim_tray'])
        saved=next(c for c in view['candidates'] if c['candidate_id']==candidate['candidate_id'])['user_feedback']
        self.assertEqual(saved['scope'],'goal')
        self.assertEqual(saved['goal_reason_codes'],['missing_sim_tray'])

    def test_reasons_derive_from_requirements_and_generic_notes_do_not_become_hard_rules(self):
        requirements=[{'requirement_id':'mount','attribute':'lens_mount','operator':'eq','target':'Canon EF','evidence_kind':'observation'}]
        options=feedback_options({'category':'camera','requirements':requirements},{'candidate_id':'camera'})
        codes={r['code'] for r in options}
        self.assertNotIn('wifi_only',codes)
        self.assertNotIn('missing_sim_tray',codes)
        self.assertTrue(any('lens mount' in r['label'].lower() for r in options))
        goal=self.create(); self.drain(); candidate=self.repo.candidates('alice',goal['goal_id'])[0]
        view=self.feedback(goal,candidate,'reject',reason_codes=['condition','compatibility'],note='asdf',scope='goal')
        self.assertEqual(view['review_rules'],[])
        self.assertEqual(len(view['review_notes']),1)
        self.assertIn('Condition',view['review_notes'][0]['text'])
        self.assertEqual(len(view['recommendations']),1)
        self.assertTrue(next(c for c in view['candidates'] if c['candidate_id']==candidate['candidate_id'])['user_feedback']['reason_filtered'])

    def test_unknown_or_duplicate_multiselect_codes_do_not_change_feedback(self):
        goal=self.create(); self.drain(); candidate=self.repo.candidates('alice',goal['goal_id'])[0]
        revision=self.repo.get('alice',goal['goal_id'])['revision']
        for codes in [['wifi_only','wifi_only'],['invented_attribute']]:
            with self.assertRaises(ValueError):
                self.feedback(goal,candidate,'reject',event_id='invalid-'+str(len(codes)),reason_codes=codes)
        self.assertEqual(self.repo.get('alice',goal['goal_id'])['revision'],revision)
        self.assertNotIn('user_feedback',self.repo.candidate('alice',goal['goal_id'],candidate['candidate_id']))

    def test_legacy_single_reason_receipt_can_be_replayed_after_upgrade(self):
        goal=self.create(); self.drain(); candidate=self.repo.candidates('alice',goal['goal_id'])[0]
        payload={'event_id':'legacy-ack','expected_revision':self.repo.get('alice',goal['goal_id'])['revision'],
            'action':'reject','reason_code':'custom','note':'too heavy','scope':'listing'}
        self.repo.mutate('alice',goal['goal_id'],payload['event_id'],payload['expected_revision'],
            {**payload,'candidate_id':candidate['candidate_id']},lambda db,current:None)
        revision=self.repo.get('alice',goal['goal_id'])['revision']
        self.service.feedback('alice',goal['goal_id'],candidate['candidate_id'],payload)
        self.assertEqual(self.repo.get('alice',goal['goal_id'])['revision'],revision)

    def test_removing_one_custom_note_preserves_another_candidates_feedback(self):
        goal=self.create(); self.drain(); first,second=self.repo.candidates('alice',goal['goal_id'])
        self.feedback(goal,first,'reject',event_id='first-note',reason_code='custom',note='too heavy',scope='goal')
        self.feedback(goal,second,'reject',event_id='second-note',reason_code='custom',note='delivery too slow',scope='goal')
        view=self.feedback(goal,first,'forget_rule',reason_code='custom')
        self.assertEqual([n['text'] for n in view['review_notes']],['delivery too slow'])
        saved=next(c for c in view['candidates'] if c['candidate_id']==second['candidate_id'])['user_feedback']
        self.assertEqual(saved['note'],'delivery too slow')
        self.assertEqual(saved['scope'],'goal')

    def test_goal_rule_survives_worker_replacement_and_is_owner_and_goal_scoped(self):
        for row in self.market.items.values():
            row['item']['description'] = 'Wi-Fi ONLY. Will not connect with any network.'
        goal = self.create(); self.drain()
        candidate = self.repo.candidates('alice', goal['goal_id'])[0]
        view = self.feedback(goal, candidate, 'reject', reason_code='wifi_only', scope='goal')
        self.assertEqual(view['recommendations'], [])
        self.assertEqual(view['review_rules'][0]['reason_code'], 'wifi_only')
        replacement = GoalWorker(self.repo.store, goal_model=GoalFixture(), planner_model=StagingModel(), reviewer_model=StagingModel(), market=self.market, sources=FixtureSources([]))
        memory = GoalWorkspace(replacement.repo).read('alice', goal['goal_id'], role='reviewer', persist=True)
        self.assertEqual(memory['review_rules'], view['review_rules'])
        self.assertEqual(memory['candidate_feedback'][0]['decision'], 'reject')
        self.assertEqual(set(c['state'] for c in memory['candidates']), {'REJECTED'})
        self.assertFalse(memory['device_evidence'])
        other = self.create(event='other')
        self.assertEqual(GoalWorkspace(self.repo).read('alice', other['goal_id'])['review_rules'], [])
        with self.assertRaises(KeyError):
            self.service.feedback('bob', goal['goal_id'], candidate['candidate_id'], {'event_id':'wrong-owner','expected_revision':view['revision'],'action':'reject'})
        view = self.feedback(goal, candidate, 'forget_rule', reason_code='wifi_only', scope='goal')
        self.assertEqual(view['review_rules'], [])
        self.assertEqual(GoalWorkspace(self.repo).read('alice', goal['goal_id'])['candidate_feedback'][0]['scope'], 'listing')
        self.assertEqual(len(view['recommendations']), 1)
        view = self.feedback(goal, candidate, 'restore')
        self.assertEqual(len(view['recommendations']), 2)

    def test_feedback_replay_and_stale_change_do_not_duplicate_or_override(self):
        goal = self.create(); self.drain(); candidate = self.repo.candidates('alice', goal['goal_id'])[0]
        payload = {'event_id':'same','expected_revision':self.repo.get('alice',goal['goal_id'])['revision'],'action':'reject','reason_code':'custom','note':'too heavy','scope':'goal'}
        first = self.service.feedback('alice',goal['goal_id'],candidate['candidate_id'],payload)
        second = self.service.feedback('alice',goal['goal_id'],candidate['candidate_id'],payload)
        self.assertEqual(first['revision'], second['revision'])
        self.assertEqual(len(second['review_notes']),1)
        with self.assertRaises(Conflict):
            self.service.feedback('alice',goal['goal_id'],candidate['candidate_id'],{**payload,'event_id':'stale','action':'restore'})
        self.assertNotIn(candidate['candidate_id'],self.service.view('alice',goal['goal_id'])['recommendations'])

    def test_rejected_item_cannot_reappear_after_replan_or_receive_new_evidence(self):
        goal = self.create(); self.drain(); candidate = self.repo.candidates('alice',goal['goal_id'])[0]
        self.feedback(goal,candidate,'reject')
        self.service.action('alice',goal['goal_id'],{'event_id':'replan','expected_revision':self.repo.get('alice',goal['goal_id'])['revision'],'action':'replan'})
        self.drain()
        self.assertNotIn(candidate['candidate_id'],self.service.view('alice',goal['goal_id'])['recommendations'])
        with self.assertRaises(Conflict):
            self.service.evidence('alice',goal['goal_id'],candidate['candidate_id'],{'event_id':'reply','expected_revision':self.repo.get('alice',goal['goal_id'])['revision'],'evidence':[{'evidence_id':'x','attribute':'storage_gb','value':128,'kind':'observation','text':'Storage 128 GB','subject':candidate['item_id'],'time':'current','certainty':'asserted'}]})

    def test_seller_floor_and_range_are_not_exact_negative_observations(self):
        candidate = {'snapshot':{'item':{'description':''}},'candidate_id':'one'}
        for text in ['Battery health at least 80%', 'Battery Health Level: 85-91%', '80%-90% new', 'Battery health: good', 'Battery health: 79% or 93%', 'Battery health: 80% or higher', 'Battery health: 80%+']:
            candidate['snapshot']['item']['description']=text
            self.assertIsNone(explicit_battery(candidate)[0],text)
        candidate['snapshot']['item']['description']='Battery is at 79% maximum capacity'
        self.assertEqual(explicit_battery(candidate)[0],79)

    def test_known_storage_and_battery_failures_never_consume_investigation_slots(self):
        snapshots=list(self.market.items.values())
        snapshots[0]['item']['listing_facts']['storage_gb']=64
        snapshots[1]['item']['description']='Battery is at 79% maximum capacity'
        goal=self.create(requirements=[{'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':200,'evidence_kind':'seller_statement'},
            {'requirement_id':'storage','attribute':'storage_gb','operator':'gte','target':128,'evidence_kind':'observation'},
            {'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':'observation'}])
        self.drain()
        candidates=self.repo.candidates('alice',goal['goal_id'])
        self.assertEqual(len(candidates),2)
        self.assertTrue(all(c['status']=='REJECTED' and not c.get('case_id') for c in candidates))
        self.assertEqual(self.repo.admitted_count('alice',goal['goal_id']) if hasattr(self.repo,'admitted_count') else sum(bool(c.get('admitted')) for c in candidates),0)
        memory=GoalWorkspace(self.repo).read('alice',goal['goal_id'])
        self.assertEqual(memory['candidate_counts'],{'REJECTED':2})

    def test_router_uses_risky_fallback_after_promising_options_fail(self):
        goal={'intent':{'requirements':[]},'requirements_revision':1,'limits':{'investigations':3}}
        normal={'candidate_id':'B','snapshot':{'item':{'listing_facts':{},'description':'Specific phone'}},'status':'WAITING','case_id':'case','admitted':True}
        risky={'candidate_id':'A','snapshot':{'item':{'listing_facts':{},'description':'One phone chosen at random'}},'status':'DETAIL_READY'}
        risky['priority']=priority(goal,risky)[0]
        self.assertEqual(allocate(goal,[risky],[normal,risky],1,1),[])
        normal['result']={'suitability':'UNSUITABLE'}
        self.assertEqual(allocate(goal,[risky],[normal,risky],1,1)[0][0]['candidate_id'],'A')

        normal['result']={}
        risky['user_feedback']={'decision':'deeper'}
        self.assertEqual(allocate(goal,[risky],[normal,risky],1,1)[0][0]['candidate_id'],'A')

    def test_fresh_reviewed_unit_storage_can_correct_an_advertised_mismatch(self):
        self.market.items[next(iter(self.market.items))]['item']['listing_facts']['storage_gb']=64
        goal=self.create(requirements=[{'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':200,'evidence_kind':'seller_statement'},
            {'requirement_id':'storage','attribute':'storage_gb','operator':'gte','target':128,'evidence_kind':'observation'}])
        self.drain()
        candidate=self.repo.candidates('alice',goal['goal_id'])[0]
        self.assertEqual(candidate['status'],'REJECTED')
        self.service.evidence('alice',goal['goal_id'],candidate['candidate_id'],{'event_id':'unit-correction','expected_revision':self.repo.get('alice',goal['goal_id'])['revision'],'evidence':[
            {'evidence_id':'unit-storage','attribute':'storage_gb','value':128,'kind':'observation','text':'The current offered unit screenshot shows Storage 128 GB.',
                'subject':candidate['item_id'],'time':'current','certainty':'asserted'}]})
        self.drain()
        view=self.service.view('alice',goal['goal_id'])
        self.assertIn(candidate['candidate_id'],view['recommendations'])

    def test_router_does_not_fill_spare_capacity_with_risky_items_while_a_good_option_is_viable(self):
        for index,snapshot in enumerate(self.market.items.values()):
            if index:
                snapshot['item']['description']='SIM TRAY MISSING'
        goal=self.create();self.drain()
        candidates=self.repo.candidates('alice',goal['goal_id'])
        self.assertEqual(sum(bool(c.get('case_id')) for c in candidates),1)
        risky=next(c for c in candidates if signals(c))
        self.feedback(goal,risky,'deeper')
        self.drain()
        self.assertTrue(self.repo.candidate('alice',goal['goal_id'],risky['candidate_id']).get('case_id'))

    def test_waiting_on_promising_evidence_does_not_report_fallback_allowance_exhaustion(self):
        self.worker.market=MarketFixture((100,120,140,29))
        snapshots=list(self.worker.market.items.values())
        snapshots[-1]['item']['description']='One phone chosen at random'
        goal=self.create(requirements=[{'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':200,'evidence_kind':'seller_statement'},
            {'requirement_id':'storage','attribute':'storage_gb','operator':'gte','target':128,'evidence_kind':'observation'}])
        self.drain()
        view=self.service.view('alice',goal['goal_id'])
        self.assertEqual(view['allowances']['investigations_used'],3)
        self.assertEqual(view['phase'],'WAITING')
        self.assertIsNone(view.get('last_error'))

    def test_followup_asks_for_threshold_exact_unit_and_screenshot(self):
        text=battery_question({'purchase_goal_id':'goal'},[{'attribute':'battery_health_pct','operator':'gte','target':90}],'Please confirm battery health.')
        self.assertIn('at least 90%',text)
        self.assertIn('exact unit',text)
        self.assertIn('screenshot',text)
        self.assertEqual(battery_question({},[{'attribute':'battery_health_pct','operator':'gte','target':90}],'original'),'original')

    def test_ordinary_wifi_capability_does_not_become_wifi_only(self):
        self.assertEqual(signals({'snapshot':{'item':{'description':'Connectivity: Wi-Fi, Bluetooth. Not Wi-Fi only.'}}}),[])

    def test_rejection_during_model_call_cannot_publish_a_late_recommendation(self):
        test = self
        class RejectingModel:
            settings = StagingModel.settings
            rejected = False
            def complete(self, messages):
                state = json.loads(messages[-1]['content'])
                memory = state['goal_working_memory']
                if not self.rejected:
                    self.rejected = True
                    goal = test.repo.get('alice', memory['goal_id'])
                    candidate = test.repo.candidate('alice', memory['goal_id'], memory['focus_candidate_id'])
                    test.feedback(goal,candidate,'reject',event_id='during-call')
                return StagingModel().complete(messages)
        self.worker.planner_model = RejectingModel()
        goal = self.create(); self.drain()
        rows=self.repo.candidates('alice',goal['goal_id'])
        rejected=next(c for c in rows if (c.get('user_feedback') or {}).get('decision')=='reject')
        self.assertNotIn(rejected['candidate_id'],self.service.view('alice',goal['goal_id'])['recommendations'])
        self.assertEqual(len(self.service.view('alice',goal['goal_id'])['recommendations']),1)


class GoalReviewAPITests(unittest.TestCase):
    def setUp(self):
        from test.test_purchase_goal_api import GoalAPITests
        self.base=GoalAPITests()
        self.base.setUp()

    def tearDown(self):
        self.base.tearDown()

    def test_http_feedback_replay_owner_isolation_and_memory(self):
        base=self.base
        goal=base.create(); base.drain()
        current=base.client.get('/v1/goals/'+goal['goal_id']).json()
        candidate=current['candidates'][0]
        path='/v1/goals/'+goal['goal_id']+'/candidates/'+candidate['candidate_id']+'/feedback'
        payload={'event_id':'http-reject','expected_revision':current['revision'],'action':'reject','reason_code':'custom','note':'不要有裂痕','scope':'goal'}
        response=base.client.post(path,json=payload)
        self.assertEqual(response.status_code,200,response.text)
        self.assertNotIn(candidate['candidate_id'],response.json()['recommendations'])
        self.assertEqual(base.client.post(path,json=payload).json()['revision'],response.json()['revision'])
        memory=base.client.get('/v1/goals/'+goal['goal_id']+'/working-memory').json()
        self.assertEqual(memory['review_notes'][0]['text'],'不要有裂痕')
        response=base.client.post(path,json={**payload,'event_id':'wrong-owner'},headers={'Authorization':'Bearer '+'b'*40})
        self.assertEqual(response.status_code,404)

    def test_rejecting_an_item_blocks_seller_send_before_connector_access(self):
        from inspectbeforebuy_api.goal_messages import GoalMessages
        from test.test_goal_messages import FakeAccount,FakeMessages
        base=self.base
        goal=base.create(); base.drain()
        candidate=base.service.view(goal['owner_id'],goal['goal_id'])['candidates'][0]
        base.service.feedback(goal['owner_id'],goal['goal_id'],candidate['candidate_id'],{'event_id':'reject','expected_revision':base.service.repo.get(goal['owner_id'],goal['goal_id'])['revision'],'action':'reject'})
        provider=FakeMessages()
        messages=GoalMessages(base.service,accounts=FakeAccount(),client_factory=lambda _:provider)
        with self.assertRaises(Conflict):
            messages.send(goal['owner_id'],goal['goal_id'],candidate['candidate_id'],{'event_id':'send','expected_revision':base.service.repo.get(goal['owner_id'],goal['goal_id'])['revision'],'task_id':'none','text':'Confirm battery','confirmed':True})
        self.assertEqual(provider.sends,[])


    def test_late_seller_reply_after_rejection_is_archived_without_more_investigation(self):
        from datetime import datetime,timezone
        from test.test_goal_messages import GoalMessageTests
        fixture=GoalMessageTests()
        fixture.setUp()
        try:
            goal,candidate,payload=fixture.prepare()
            sent=fixture.messages.send('alice',goal,candidate,payload)['outgoing'][0]
            before=len(fixture.repo.requests('alice',goal))
            fixture.service.feedback('alice',goal,candidate,{'event_id':'reject-before-reply','expected_revision':fixture.repo.get('alice',goal)['revision'],'action':'reject'})
            fixture.messages.receive('alice',goal,candidate,sent,'conversation-one',{'messageId':'late-reply','messageBody':'Battery health is 93%',
                'senderUsername':'fixture-seller','recipientUsername':'buyer-alice','createdDate':datetime.now(timezone.utc).isoformat()})
            incoming=fixture.messages.list('alice',goal,candidate)['incoming']
            self.assertEqual(incoming[0]['status'],'REVIEW_REQUIRED')
            self.assertEqual(len(fixture.repo.requests('alice',goal)),before)
        finally:
            fixture.tearDown()


@unittest.skipUnless(__import__('os').getenv('IBB_TEST_POSTGRES_URL'), 'Requires isolated PostgreSQL test database')
class GoalReviewPostgresTests(GoalReviewTests):
    def setUp(self):
        import os
        from uuid import uuid4
        super().setUp()
        self.schema='review_'+uuid4().hex
        self.worker=GoalWorker(Store(self.temp.name,database_url=os.environ['IBB_TEST_POSTGRES_URL'],database_schema=self.schema),
            goal_model=GoalFixture(),planner_model=StagingModel(),reviewer_model=StagingModel(),market=self.market,sources=FixtureSources([]))
        self.repo,self.service=self.worker.repo,GoalService(self.worker)

    def tearDown(self):
        import os
        from contextlib import closing
        import psycopg2
        with closing(psycopg2.connect(os.environ['IBB_TEST_POSTGRES_URL'])) as db:
            db.autocommit=True
            db.cursor().execute('DROP SCHEMA "'+self.schema+'" CASCADE')
        super().tearDown()
