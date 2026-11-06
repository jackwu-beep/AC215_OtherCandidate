import base64
from io import BytesIO
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from inspectbeforebuy_api.goal_input import analyze
from inspectbeforebuy_api.goal_conditions import parse_explicit
from inspectbeforebuy_app.goal_board import suggest_query
from inspectbeforebuy_api.llm import ModelError
from scripts.run_live_purchase_goals import TrialBudget
from test import test_goal_shopping_controls as shopping


class IntentCompletionTests(unittest.TestCase):
    def test_missing_required_applicability_uses_immutable_buyer_metadata_only(self):
        from inspectbeforebuy_api.investigation_reconciliation import parse_plan
        row={'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':'observation'}
        record={'intent':{'requirements':[row]},'checks':{}}
        check={**row,'importance':'required','question':'What is the current battery health?','why_material':'Buyer requires at least ninety percent'}
        packet={'schema_version':'investigation-plan-v1','checks':[check],'assertions':[],'assumptions':[],'actions':[],'disposition':'WAIT','reason':'Await same-unit evidence'}
        parsed,repairs=parse_plan(packet,record)
        self.assertEqual(parsed.checks[0].applicability,'APPLICABLE')
        self.assertEqual(repairs[0]['origin'],'immutable_buyer_requirement')
        packet['checks'][0]['applicability']='NOT_APPLICABLE'
        parsed,repairs=parse_plan(packet,record)
        self.assertEqual(parsed.checks[0].applicability,'NOT_APPLICABLE')
        self.assertFalse(repairs)

    def test_suffixes_strict_operators_and_optional_deadline(self):
        for request,attribute,op,value in [
            ('iPhone 15 Pro 256GB以上，电池健康度90%以上','storage_gb','gte',256),
            ('iPhone 15 Pro with 256GB or more and 90% plus battery health','battery_health_pct','gte',90),
            ('iPhone 15 Pro 256GB以下','storage_gb','lte',256),
            ('iPhone storage less than 256GB','storage_gb','lt',256),
            ('Camera shutter count > 20,000','shutter_count','gt',20000),
            ('A phone under USD 200','total_price_usd','lt',200),
            ('Sony A7C II，预算500到800美元','total_price_usd','between',[500,800])]:
            with self.subTest(request=request):
                result=analyze({'request':request})
                self.assertTrue(result['ready'],result['clarifications'])
                row=next(r for r in result['requirements'] if r['attribute']==attribute)
                self.assertEqual((row['operator'],row['target']),(op,value))
                self.assertIsNone(result['deadline_at'])
        self.assertFalse(analyze({'request':'A camera budget USD 200 or USD 300'})['ready'])
        self.assertEqual(suggest_query('iPhone 15 Pro 256GB以上，电池健康度90%以上'),'iPhone 15 Pro')

    def test_numeric_range_preserves_both_boundaries(self):
        for text,attribute,target in [('Phone battery between 90 and 95%','battery_health_pct',[90,95]),
            ('Phone 128GB to 512GB','storage_gb',[128,512])]:
            row=next(r for r in parse_explicit(text) if r['attribute']==attribute)
            self.assertEqual((row['operator'],row['target']),('between',target))

    def test_compact_ram_units_do_not_create_storage_requirements(self):
        result=analyze({'request':'ThinkPad T14, at least 16GB RAM and 512GB SSD','category':'computer'})
        self.assertTrue(result['ready'],result['clarifications'])
        rows={r['attribute']:r for r in result['requirements']}
        self.assertEqual((rows['memory_gb']['operator'],rows['memory_gb']['target']),('gte',16))
        self.assertEqual(rows['storage_gb']['target'],512)
        result=analyze({'request':'A laptop with at least 16GB RAM','category':'computer'})
        self.assertEqual({r['attribute'] for r in result['requirements']},{'memory_gb'})


class WorkflowCompletionTests(unittest.TestCase):
    setUp=shopping.ShoppingApiTests.setUp
    tearDown=shopping.ShoppingApiTests.tearDown
    create=shopping.ShoppingApiTests.create
    drain=shopping.ShoppingApiTests.drain
    view=shopping.ShoppingApiTests.view

    def battery_goal(self):
        result=self.client.post('/v1/goals',json={'event_id':'battery','request':'A phone battery at least 90%',
            'category':'phone','budget_scope':'before_tax','requirements':[{'requirement_id':'battery','attribute':'battery_health_pct',
            'operator':'gte','target':90,'evidence_kind':'observation'}]})
        identity=result.json()['goal_id'];self.drain()
        return identity,self.view(identity)['candidates'][0]

    def test_manual_investigate_starts_from_page_action_and_preserves_global_limit(self):
        with patch.dict('os.environ',{'IBB_GOAL_AUTO_INVESTIGATE':'0'}):
            identity=self.create();self.drain()
            self.assertTrue(all(not c.get('case_id') for c in self.view(identity)['candidates']))
            for n,candidate in enumerate(self.view(identity)['candidates']):
                goal=self.view(identity)
                result=self.client.post('/v1/goals/'+identity+'/candidates/'+candidate['candidate_id']+'/feedback',
                    json={'event_id':'investigate-'+str(n),'expected_revision':goal['revision'],'action':'deeper'})
                self.assertEqual(result.status_code,200,result.text)
                self.drain()
                record=self.service.detail('alice',identity,candidate['candidate_id'])['investigation']
                self.assertTrue(record)
                self.assertEqual(record['status'],'COMPLETE')

    def test_selected_item_can_load_after_automatic_detail_allocation_is_used(self):
        with patch.dict('os.environ',{'IBB_GOAL_AUTO_INVESTIGATE':'0'}):
            identity=self.create();self.drain()
            goal=self.view(identity);candidate=goal['candidates'][0]
            with self.worker.repo.store.connect() as db:
                current=self.worker.repo.get('alice',identity,db)
                current['limits']['candidate_details']=12
                current['detail_count']=current['limits']['candidate_details']
                self.worker.repo.write(db,current)
                candidate.pop('snapshot',None);candidate['status']='DISCOVERED'
                db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),candidate['candidate_id']))
            result=self.client.post('/v1/goals/'+identity+'/candidates/'+candidate['candidate_id']+'/feedback',
                json={'event_id':'selected-detail','expected_revision':self.view(identity)['revision'],'action':'deeper'})
            self.assertEqual(result.status_code,200,result.text)
            self.drain()
            self.assertTrue(self.service.detail('alice',identity,candidate['candidate_id'])['investigation'])
            self.assertEqual(self.view(identity)['limits']['model_requests'],goal['limits']['model_requests'])

    def test_batch_evidence_preview_is_read_only_and_new_evidence_can_continue_old_trial_case(self):
        identity,candidate=self.battery_goal()
        path='/v1/goals/'+identity+'/candidates/'+candidate['candidate_id']
        before=len(self.worker.repo.requests('alice',identity))
        record=self.service.detail('alice',identity,candidate['candidate_id'])['investigation']
        with self.worker.repo.store.connect() as db:
            record['limits']['model_requests']=2
            self.service.cases._write(db,record)
        draft=self.client.post(path+'/evidence/preview',json={'text':'Battery health: 93%.','kind':'observation'})
        self.assertEqual(draft.status_code,200,draft.text)
        self.assertEqual(len(self.worker.repo.requests('alice',identity)),before)
        self.assertEqual(self.service.detail('alice',identity,candidate['candidate_id'])['investigation']['revision'],record['revision'])
        result=self.client.post(path+'/evidence',json={'event_id':'reply','expected_revision':self.view(identity)['revision'],
            'evidence':draft.json()['evidence']})
        self.assertEqual(result.status_code,200,result.text)
        self.drain()
        self.assertIn(candidate['candidate_id'],self.view(identity)['recommendations'])
        latest=self.service.detail('alice',identity,candidate['candidate_id'])['investigation']
        self.assertGreater(latest['limits']['model_requests'],2)
        self.assertGreater(len(self.worker.repo.requests('alice',identity)),before)

    def test_seller_claim_does_not_become_observed_evidence_and_ambiguous_numbers_stay_unresolved(self):
        identity,candidate=self.battery_goal()
        path='/v1/goals/'+identity+'/candidates/'+candidate['candidate_id']
        for text in ['Battery is excellent','Battery health: 93%, battery health: 87%.','My old phone battery health: 93%.']:
            result=self.client.post(path+'/evidence/preview',json={'text':text})
            self.assertEqual(result.status_code,200,result.text)
            self.assertFalse(result.json()['evidence'])
        draft=self.client.post(path+'/evidence/preview',json={'text':'Battery health: 93%.'}).json()
        self.assertEqual(draft['evidence'][0]['kind'],'seller_statement')
        result=self.client.post(path+'/evidence',json={'event_id':'claim','expected_revision':self.view(identity)['revision'],'evidence':draft['evidence']})
        self.assertEqual(result.status_code,200,result.text);self.drain()
        self.assertNotIn(candidate['candidate_id'],self.view(identity)['recommendations'])

    def test_original_image_is_bound_to_listing_and_owner_without_claiming_visual_verification(self):
        identity,candidate=self.battery_goal()
        image=BytesIO();Image.new('RGB',(20,20),'white').save(image,format='PNG')
        path='/v1/goals/'+identity+'/candidates/'+candidate['candidate_id']
        result=self.client.post(path+'/evidence/preview',json={'image_base64':base64.b64encode(image.getvalue()).decode()})
        self.assertEqual(result.status_code,200,result.text)
        sha=result.json()['artifact_sha256'];self.assertTrue(sha)
        self.assertEqual(self.client.get(path+'/photos/'+sha).content,image.getvalue())
        self.assertFalse(result.json()['evidence'])
        with self.assertRaises(KeyError):
            self.service.detail('bob',identity,candidate['candidate_id'])

    def test_paused_search_can_be_edited_without_starting_work(self):
        identity=self.create();self.drain();goal=self.view(identity)
        self.client.post('/v1/goals/'+identity+'/actions',json={'event_id':'pause','expected_revision':goal['revision'],'action':'pause'})
        goal=self.view(identity)
        result=self.client.put('/v1/goals/'+identity+'/specification',json={'event_id':'edit-paused','expected_revision':goal['revision'],
            'search_query':'different phone','category':'phone','conditions':[]})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['lifecycle'],'PAUSED')
        self.assertFalse(self.worker.run_once())


class CostGuardTests(unittest.TestCase):
    def receipt(self, budget, identity, payload):
        with sqlite3.connect(budget.path) as db:
            db.execute('UPDATE costs SET payload=? WHERE call_id=?',(json.dumps(payload),identity))

    def test_completed_usage_releases_excess_hold_without_resetting_history(self):
        with tempfile.TemporaryDirectory() as root:
            budget=TrialBudget(root,{'model':2,'ebay':1},max_usd=.05)
            identity=budget.take('model','planner',.04)
            payload={'status':'SUCCEEDED','usage':{'prompt_tokens':30000,'completion_tokens':1000,'total_tokens':31000}}
            self.receipt(budget,identity,payload)
            restored=TrialBudget(root,{'model':2,'ebay':1},max_usd=.05)
            restored.take('model','reviewer',.03)
            status=restored.status()
            self.assertEqual(status['used'],2)
            self.assertAlmostEqual(status['reserved_usd'],.07)
            self.assertAlmostEqual(status['estimated_completed_usd'],.0102)
            self.assertAlmostEqual(status['unresolved_reserved_usd'],.03)
            self.assertAlmostEqual(status['committed_usd'],.0402)
            self.assertAlmostEqual(status['remaining_usd'],.0098)
            with sqlite3.connect(budget.path) as db:
                hold,raw=db.execute('SELECT reserved_usd,payload FROM costs WHERE call_id=?',(identity,)).fetchone()
            self.assertEqual(hold,.04)
            self.assertEqual(json.loads(raw),payload)
            with self.assertRaises(ModelError):
                restored.take('model','planner',.001)

    def test_unknown_failed_and_invalid_usage_keep_the_entire_hold(self):
        valid={'prompt_tokens':30000,'completion_tokens':1000,'total_tokens':31000}
        payloads=[{},None,[],{'status':'UNKNOWN','usage':valid},{'status':'FAILED','usage':valid}]
        for usage in [None,{}, {'prompt_tokens':30000}, {'prompt_tokens':True,'completion_tokens':0},
            {'prompt_tokens':-1,'completion_tokens':1000}, {'prompt_tokens':0,'completion_tokens':0},
            {**valid,'total_tokens':30000}, {**valid,'total_tokens':31000.0}]:
            payloads.append({'status':'SUCCEEDED','usage':usage})
        for payload in payloads:
            with self.subTest(payload=payload),tempfile.TemporaryDirectory() as root:
                budget=TrialBudget(root,{'model':4,'ebay':1},max_usd=.05)
                identity=budget.take('model','planner',.04)
                self.receipt(budget,identity,payload)
                self.assertAlmostEqual(budget.status()['committed_usd'],.04)
                with self.assertRaises(ModelError):
                    budget.take('model','planner',.02)

    def test_parallel_workers_reserve_atomically_after_usage_settlement(self):
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.TemporaryDirectory() as root:
            budget=TrialBudget(root,{'model':10,'ebay':1},max_usd=.05)
            identity=budget.take('model','planner',.04)
            self.receipt(budget,identity,{'status':'SUCCEEDED','usage':{'prompt_tokens':30000,'completion_tokens':1000}})
            workers=[TrialBudget(root,{'model':10,'ebay':1},max_usd=.05) for _ in range(2)]
            def take(worker):
                try:
                    worker.take('model','reviewer',.03)
                    return True
                except ModelError:
                    return False
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sum(pool.map(take,workers)),1)
            self.assertEqual(budget.status()['used'],2)
            self.assertAlmostEqual(budget.status()['committed_usd'],.0402)

    def test_usage_above_reservation_blocks_models_without_blocking_listing_reads(self):
        with tempfile.TemporaryDirectory() as root:
            budget=TrialBudget(root,{'model':10,'ebay':1},max_usd=.05)
            identity=budget.take('model','planner',.01)
            self.receipt(budget,identity,{'status':'SUCCEEDED','usage':{'prompt_tokens':200000,'completion_tokens':1000}})
            self.assertAlmostEqual(budget.status()['committed_usd'],.0612)
            self.assertEqual(budget.status()['remaining_usd'],0)
            with self.assertRaises(ModelError):
                budget.take('model','reviewer',.001)
            budget.take('ebay','/detail')

    def test_durable_money_limit_and_request_limit_both_stop_dispatch(self):
        with tempfile.TemporaryDirectory() as root:
            budget=TrialBudget(root,{'model':20,'ebay':1},max_usd=.05)
            budget.take('model','planner',.02);budget.take('model','reviewer',.02)
            with self.assertRaises(ModelError):
                budget.take('model','planner',.02)
            self.assertEqual(budget.status()['used'],2)
            again=TrialBudget(root,{'model':2,'ebay':1},max_usd=.50)
            with self.assertRaises(ModelError):
                again.take('model','planner',.001)
            self.assertEqual(again.status()['used'],2)
