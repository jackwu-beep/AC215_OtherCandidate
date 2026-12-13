import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from contracts.conditions import matches
from contracts.investigation import Requirement
from inspectbeforebuy_api.goal_conditions import parse_explicit
from inspectbeforebuy_api.goal_scope import scope
from inspectbeforebuy_api.goals_app import create_goal_app
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test import test_purchase_goal_worker as fixtures


class ConditionTests(unittest.TestCase):
    def test_every_numeric_boundary_and_closed_range(self):
        for op,target,yes,no in [('eq',256,[256],[128,512]),('gt',90,[91],[90,89]),('gte',90,[90,91],[89]),
                ('lt',90,[89],[90,91]),('lte',90,[90,89],[91]),('between',[200,500],[200,350,500],[199,501])]:
            row=Requirement(requirement_id='test',attribute='test',operator=op,target=target).model_dump()
            for value in yes:
                self.assertTrue(matches(value,row),(op,value))
            for value in no:
                self.assertFalse(matches(value,row),(op,value))
            self.assertIsNone(matches(None,row))
        for target in ([500,200],[1],[0,float('inf')],[False,10]):
            with self.assertRaises(ValueError):
                Requirement(requirement_id='x',attribute='x',operator='between',target=target)

    def test_original_typed_request_extracts_real_constraints(self):
        rows={r['attribute']:r for r in parse_explicit('iphone 15pro with 90%+ batery capacity 256gb')}
        self.assertEqual((rows['storage_gb']['operator'],rows['storage_gb']['target']),('eq',256))
        self.assertEqual((rows['battery_health_pct']['operator'],rows['battery_health_pct']['target']),('gte',90))
        rows={r['attribute']:r for r in parse_explicit('MacBook 512GB SSD 16GB RAM battery > 90%')}
        self.assertEqual(rows['storage_gb']['target'],512)
        self.assertEqual(rows['memory_gb']['target'],16)
        self.assertEqual(rows['battery_health_pct']['operator'],'gt')
        rows={r['attribute']:r for r in parse_explicit('MacBook 16GB RAM 512GB SSD')}
        self.assertEqual(rows['storage_gb']['target'],512)
        from inspectbeforebuy_api.goal_scope import storage_values
        self.assertEqual(storage_values({'title':'MacBook 16GB RAM 512GB SSD'}),[512])
        self.assertEqual(storage_values({'title':'MacBook 16GB RAM 512GB SSD'},'memory_gb'),[16])

    def test_exact_variant_and_storage_gate_ignores_accessory_parent(self):
        goal={'search_query':'iphone 15pro','requirements':[{'attribute':'storage_gb','operator':'eq','target':256}]}
        def candidate(title):
            return {'title':title,'summary':{'leafCategoryIds':['9355'],'categories':[{'categoryId':'9355','categoryName':'Cell Phones & Smartphones'},
                {'categoryId':'parent','categoryName':'Cell Phones & Accessories'}]}}
        self.assertEqual(scope(goal,candidate('Apple iPhone 15 Pro 256GB'))['status'],'MATCH')
        for title in ('iPhone 15 Plus 256GB','iPhone 15 Pro Max 256GB','iPhone 15 Pro 128GB','iPhone 15 Pro 512GB'):
            self.assertEqual(scope(goal,candidate(title))['status'],'MISMATCH',title)
        self.assertEqual(scope(goal,candidate('iPhone 15 Pro 128/256/512GB'))['status'],'UNCERTAIN')
        goal['requirements'][0]['operator']='gte'
        self.assertEqual(scope(goal,candidate('iPhone 15 Pro 512GB'))['status'],'MATCH')


class ShoppingApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.market=fixtures.MarketFixture((160,190))
        self.worker=GoalWorker(Store(self.temp.name),goal_model=fixtures.GoalFixture(),planner_model=StagingModel(),reviewer_model=StagingModel(),market=self.market,sources=FixtureSources([]))
        self.service=GoalService(self.worker)
        self.client=TestClient(create_goal_app(self.worker.repo.store,authenticate=lambda _: 'alice',worker_factory=lambda:self.worker))

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def create(self):
        return self.client.post('/v1/goals',json={'event_id':'one','request':'A phone','search_query':'used phone','category':'phone','budget_scope':'before_tax',
            'requirements':[{'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':200,'evidence_kind':'seller_statement'}]}).json()['goal_id']

    def drain(self):
        for _ in range(150):
            if not self.worker.run_once():return
        self.fail('worker_did_not_finish')

    def view(self,identity):
        return self.client.get('/v1/goals/'+identity).json()

    def test_edit_keeps_goal_id_reuses_discovery_and_fences_old_jobs(self):
        identity=self.create();self.drain()
        old=self.view(identity);searches=list(self.market.searches)
        result=self.client.put('/v1/goals/'+identity+'/specification',json={'event_id':'range','expected_revision':old['revision'],'search_query':'used phone',
            'category':'phone','budget_scope':'before_tax','conditions':[{'requirement_id':'price','attribute':'total_price_usd','operator':'between','target':[150,180]}]})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['goal_id'],identity)
        self.assertEqual(len(self.client.get('/v1/goals').json()),1)
        self.drain();current=self.view(identity)
        self.assertEqual(self.market.searches,searches)
        self.assertEqual(current['requirements_revision'],old['requirements_revision']+1)
        self.assertEqual(len(current['recommendations']),1)
        self.assertTrue(all(self.worker.repo.candidate('alice',identity,c)['snapshot']['item']['listing_facts']['item_price']['amount_minor']<=18000 for c in current['recommendations']))

    def test_price_lower_and_strict_upper_ranges_change_real_eligibility(self):
        for op,target,expected in [('gt',160,[19000]),('gte',160,[16000,19000]),('lt',190,[16000]),('lte',190,[16000,19000]),('between',[160,190],[16000,19000])]:
            with self.subTest(operator=op):
                with tempfile.TemporaryDirectory() as folder:
                    worker=GoalWorker(Store(folder),goal_model=fixtures.GoalFixture(),planner_model=StagingModel(),reviewer_model=StagingModel(),market=fixtures.MarketFixture(),sources=FixtureSources([]))
                    goal=worker.repo.create('owner',{'event_id':'one','request':'A phone','budget_scope':'before_tax','requirements':[{'requirement_id':'price','attribute':'total_price_usd','operator':op,'target':target,'evidence_kind':'seller_statement'}]})
                    for _ in range(120):
                        if not worker.run_once():break
                    view=GoalService(worker).view('owner',goal['goal_id'])
                    prices=sorted(worker.repo.candidate('owner',goal['goal_id'],c)['snapshot']['item']['listing_facts']['item_price']['amount_minor'] for c in view['recommendations'])
                    self.assertEqual(prices,expected)

    def test_archive_stops_work_hides_record_and_restore_is_paused(self):
        identity=self.create();goal=self.view(identity)
        archived=self.client.post('/v1/goals/'+identity+'/actions',json={'event_id':'remove','expected_revision':goal['revision'],'action':'archive'})
        self.assertEqual(archived.status_code,200,archived.text)
        self.assertEqual(self.client.get('/v1/goals').json(),[])
        self.assertTrue(self.client.get('/v1/goals?include_archived=true').json()[0]['archived'])
        self.assertFalse(self.worker.run_once())
        current=self.view(identity)
        restored=self.client.post('/v1/goals/'+identity+'/actions',json={'event_id':'restore','expected_revision':current['revision'],'action':'restore_archived'})
        self.assertEqual(restored.status_code,200,restored.text)
        self.assertEqual(self.view(identity)['lifecycle'],'PAUSED')
        self.assertEqual(len(self.client.get('/v1/goals').json()),1)

    def test_battery_strict_boundary_and_changed_conditions_do_not_reuse_old_pass(self):
        identity=self.client.post('/v1/goals',json={'event_id':'strict','request':'A phone battery more than 90%',
            'category':'phone','requirements':[{'requirement_id':'battery','attribute':'battery_health_pct','operator':'gt','target':90,'evidence_kind':'observation'}]}).json()['goal_id']
        self.drain()
        candidate=self.view(identity)['candidates'][0]
        for value,supersedes,expected in [(90,[],False),(91,['observed-90'],True)]:
            response=self.client.post('/v1/goals/'+identity+'/candidates/'+candidate['candidate_id']+'/evidence',json={
                'event_id':'observed-'+str(value),'expected_revision':self.view(identity)['revision'],
                'evidence':[{'evidence_id':'observed-'+str(value),'attribute':'battery_health_pct','value':value,'kind':'observation',
                    'text':'The offered unit Battery Health is '+str(value)+'%.','subject':candidate['item_id'],'time':'current','certainty':'asserted','supersedes':supersedes}]})
            self.assertEqual(response.status_code,200,response.text)
            self.drain()
            self.assertEqual(candidate['candidate_id'] in self.view(identity)['recommendations'],expected)
        old=self.view(identity)
        response=self.client.put('/v1/goals/'+identity+'/specification',json={'event_id':'stricter','expected_revision':old['revision'],
            'search_query':'used phone','category':'phone','conditions':[{'requirement_id':'battery','attribute':'battery_health_pct','operator':'gt','target':95}]})
        self.assertEqual(response.status_code,200,response.text)
        report=self.client.post('/v1/goals/'+identity+'/comparison',json={'candidate_ids':[c['candidate_id'] for c in old['candidates']]}).json()
        self.assertEqual(report['investigated_count'],0)
        self.assertTrue(all(c['cells']['battery_health_pct']['condition_status']=='UNKNOWN' for c in report['items']))
        self.assertEqual(report['purchase_recommendations'],[])

    def test_new_search_can_replace_full_old_cohort_without_deleting_history(self):
        identity=self.create();self.drain()
        with self.worker.repo.store.connect() as db:
            first=self.worker.repo.candidates('alice',identity)[0]
            for n in range(40):
                row={**first,'candidate_id':'old-'+str(n),'search_query':'previous product'}
                db.execute('INSERT INTO purchase_goal_candidates VALUES(?,?,?,?,?)',(row['candidate_id'],identity,None,1,json.dumps(row)))
        goal=self.view(identity)
        response=self.client.put('/v1/goals/'+identity+'/specification',json={'event_id':'new-query','expected_revision':goal['revision'],
            'search_query':'different phone','category':'phone','conditions':[]})
        self.assertEqual(response.status_code,200,response.text)
        self.drain()
        current=self.view(identity)
        self.assertEqual(current['goal_id'],identity)
        self.assertEqual(sum(c.get('search_query')=='different phone' for c in current['candidates']),2)
        self.assertTrue(all(c['display_group']=='hidden' for c in current['candidates'] if c.get('search_query')=='previous product'))

    def test_comparison_is_itemized_read_only_and_never_turns_unknowns_into_pass(self):
        identity=self.create();self.drain()
        goal=self.view(identity);ids=[c['candidate_id'] for c in goal['candidates']]
        before=len(self.worker.repo.requests('alice',identity))
        result=self.client.post('/v1/goals/'+identity+'/comparison',json={'candidate_ids':ids})
        self.assertEqual(result.status_code,200,result.text)
        report=result.json()
        self.assertEqual(len(report['items']),2)
        self.assertIn('repair_disclosure',{r['attribute'] for r in report['rows']})
        self.assertTrue(all(c['cells']['repair_disclosure']['value'] is None for c in report['items']))
        self.assertEqual(len(self.worker.repo.requests('alice',identity)),before)
        self.assertEqual(report['investigated_count'],2)
        self.assertTrue(all(c['cells']['battery_health_pct']['state']=='UNKNOWN' for c in report['items']))

    def test_approved_unknown_investigation_is_explicitly_not_a_purchase_recommendation(self):
        class FinishUnknown(StagingModel):
            def complete(self,messages):
                result=super().complete(messages)
                if result.data.get('schema_version')=='investigation-plan-v1':result.data['disposition']='FINISH'
                return result
        self.worker.planner_model=FinishUnknown()
        identity=self.client.post('/v1/goals',json={'event_id':'unknown','request':'A phone battery at least 90%','category':'phone',
            'requirements':[{'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':'observation'}]}).json()['goal_id']
        self.drain()
        goal=self.view(identity)
        response=self.client.post('/v1/goals/'+identity+'/comparison',json={'candidate_ids':[c['candidate_id'] for c in goal['candidates']]})
        self.assertEqual(response.status_code,200,response.text)
        report=response.json()
        self.assertEqual(report['purchase_recommendations'],[])
        self.assertTrue(all(i['review_status']=='APPROVE' and not i['eligible'] and 'Not approved for purchase' in i['cautions'] for i in report['items']))

    def test_other_owner_cannot_edit_archive_or_compare_and_stale_edit_is_rejected(self):
        identity=self.create();self.drain()
        other=TestClient(create_goal_app(self.worker.repo.store,authenticate=lambda _: 'bob',worker_factory=lambda:self.worker))
        goal=self.view(identity)
        payload={'event_id':'edit','expected_revision':goal['revision'],'search_query':'used phone','category':'phone','conditions':[]}
        self.assertEqual(other.put('/v1/goals/'+identity+'/specification',json=payload).status_code,404)
        self.assertEqual(other.post('/v1/goals/'+identity+'/actions',json={'event_id':'archive','expected_revision':goal['revision'],'action':'archive'}).status_code,404)
        self.assertEqual(other.post('/v1/goals/'+identity+'/comparison',json={'candidate_ids':[c['candidate_id'] for c in goal['candidates']]}).status_code,404)
        self.assertEqual(self.client.put('/v1/goals/'+identity+'/specification',json={**payload,'expected_revision':goal['revision']-1}).status_code,409)
        other.close()

    def test_explicit_investigate_reads_missing_details_and_preserves_budget(self):
        identity=self.create()
        self.worker.run_once();self.worker.run_once()
        candidates=self.worker.repo.candidates('alice',identity)
        candidate=candidates[0]
        with self.worker.repo.store.connect() as db:
            db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED' WHERE candidate_id=?",(candidate['candidate_id'],))
        goal=self.view(identity)
        response=self.client.post('/v1/goals/'+identity+'/candidates/'+candidate['candidate_id']+'/feedback',json={
            'event_id':'deeper','expected_revision':goal['revision'],'action':'deeper'})
        self.assertEqual(response.status_code,200,response.text)
        self.drain()
        current=self.worker.repo.candidate('alice',identity,candidate['candidate_id'])
        self.assertTrue(current.get('snapshot'))
        self.assertTrue(current.get('case_id'))

    def test_real_page_can_create_strict_and_range_conditions_without_models(self):
        from streamlit.testing.v1 import AppTest
        bodies=[]
        def call(method,path,body=None):
            response=self.client.request(method,path,json=body)
            response.raise_for_status()
            if path=='/v1/input/preview':bodies.append(body)
            return response.json()
        file=Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=call):
            app=AppTest.from_file(str(file),default_timeout=10)
            app.session_state['goal_access_token']='1'
            app.run()
            next(w for w in app.text_area if w.label=='What do you want to buy, and what matters?').set_value('iPhone 15 Pro 256GB with 90%+ battery for travel').run()
            self.assertFalse(app.exception)
            next(w for w in app.checkbox if w.label=='Set a price condition (optional)').check().run()
            next(w for w in app.selectbox if w.label=='Price comparison').select('between').run()
            next(w for w in app.number_input if w.label=='Price lower bound (USD)').set_value(100).run()
            next(w for w in app.number_input if w.label=='Price upper bound (USD)').set_value(50).run()
            self.assertTrue(next(w for w in app.button if w.label=='Start search').disabled)
            next(w for w in app.number_input if w.label=='Price upper bound (USD)').set_value(300).run()
            next(w for w in app.selectbox if w.label=='Battery health comparison').select('gt').run()
            next(w for w in app.number_input if w.label=='Decision period in days (optional)').set_value(3).run()
            next(w for w in app.button if w.label=='Start search').click().run()
            self.assertFalse(app.exception)
            self.assertFalse(any(w.label=='Apply confirmed instruction' for w in app.button))
            conditions={r['attribute']:r for r in bodies[-1]['conditions']}
            self.assertEqual(conditions['total_price_usd']['target'],[100,300])
            self.assertEqual(conditions['storage_gb']['operator'],'eq')
            self.assertEqual(conditions['battery_health_pct']['operator'],'gt')
            self.assertEqual(len(self.worker.repo.list('alice')),1)
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual(len(self.worker.repo.list('alice')),1)

    def test_real_page_opens_itemized_comparison_after_investigation(self):
        from streamlit.testing.v1 import AppTest
        identity=self.create();self.drain()
        with self.worker.repo.store.connect() as db:
            for candidate in self.worker.repo.candidates('alice',identity):
                candidate['source_mode']='live_marketplace'
                candidate['url']='https://www.ebay.com/itm/'+candidate['item_id'].split('|')[1]
                db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),candidate['candidate_id']))
        def call(method,path,body=None):
            response=self.client.request(method,path,json=body)
            response.raise_for_status()
            return response.json()
        file=Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=call):
            app=AppTest.from_file(str(file),default_timeout=10)
            app.session_state['goal_access_token']='1'
            app.query_params['goal_id']=identity
            app.run()
            self.assertFalse(app.exception)
            compares=[w for w in app.checkbox if w.label=='Compare']
            compares[0].check().run()
            next(w for w in app.checkbox if w.label=='Compare' and not w.value).check().run()
            next(w for w in app.button if w.label=='Compare (2)').click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any('2 of 2 investigated' in c.value for c in app.caption))
            self.assertTrue(any('Repair disclosures' in table.value['Detail'].tolist() for table in app.dataframe))
            self.assertFalse(any(w.label=='Updating listing link…' for w in app.button))
            with self.worker.repo.store.connect() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM purchase_goal_navigation_events WHERE goal_id=?',(identity,)).fetchone()[0],2)
