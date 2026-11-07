import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from inspectbeforebuy_api.ebay import EbayError
from inspectbeforebuy_api.goal_input import analyze
from inspectbeforebuy_api.goals_app import create_goal_app
from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from scripts.run_live_purchase_goals import TrialBudget, BudgetModel
from test import test_purchase_goal_worker as fixtures


class CriteriaFixture(fixtures.GoalFixture):
    def complete(self,messages):
        result = super().complete(messages)
        state = json.loads(messages[-1]['content'])
        from inspectbeforebuy_api.llm import Completion
        return Completion({**result.data,'category':state['category']},'fixture','criteria-fixture')


class Market(fixtures.MarketFixture):
    source_mode = 'live_marketplace'

    def __init__(self):
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.block = False
        self.fail = False
        for i,row in enumerate(self.items.values()):
            row['raw'].update(itemWebUrl='https://www.ebay.com/itm/' + row['raw']['itemId'].split('|')[1],
                image={'imageUrl':'https://i.ebayimg.com/images/g/fixture' + str(i) + '/s-l1600.jpg'})
            from inspectbeforebuy_api.ebay import normalize_item
            row['item'] = normalize_item(row['raw'])

    def search(self, query, **kwargs):
        self.searches.append(query)
        if self.fail:
            raise EbayError(504,'ebay_timeout','timeout')
        from inspectbeforebuy_api.agent.tools import digest
        from inspectbeforebuy_api.tracking_store import now
        return {'query':query,'items':[copy.deepcopy(r['raw']) for r in self.items.values()],
            'sha256':digest(query),'fetched_at':now()}

    def detail(self, identity):
        if self.block:
            self.entered.set()
            if not self.release.wait(10):
                raise RuntimeError('test_detail_timeout')
        return super().detail(identity)


class DiscoveryFirstTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.market = Market()
        self.store = Store(self.temp.name)
        self.worker = GoalWorker(self.store,goal_model=CriteriaFixture(),planner_model=StagingModel(),
            reviewer_model=StagingModel(),market=self.market,sources=FixtureSources([]))
        self.service = GoalService(self.worker)
        self.app = create_goal_app(self.store,authenticate=lambda _: 'alice',worker_factory=lambda:self.worker)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.market.release.set()
        self.client.close()
        self.temp.cleanup()

    def create(self, **changes):
        body = {'event_id':'one','request':'A mirrorless camera at most USD 200 before tax',
            'search_query':'mirrorless camera','budget_scope':'before_tax','category':'camera',
            'requirements':[{'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':200,'evidence_kind':'seller_statement'}],**changes}
        response = self.client.post('/v1/goals',json=body)
        self.assertEqual(response.status_code,201,response.text)
        return response.json()['goal_id']

    def view(self, identity):
        return self.client.get('/v1/goals/' + identity).json()

    def drain(self):
        for _ in range(100):
            if not self.worker.run_once():
                return
        self.fail('worker_did_not_become_idle')

    def test_candidates_images_prices_and_links_visible_before_slow_detail_or_models(self):
        identity = self.create()
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.worker.repo.requests('alice',identity),[])
        self.assertTrue(self.worker.run_once())
        view = self.view(identity)
        self.assertEqual(self.market.searches,['mirrorless camera'])
        self.assertEqual(len(view['candidates']),2)
        first = view['candidates'][0]
        self.assertFalse(first.get('snapshot'))
        self.assertTrue(first['display_item']['gallery'])
        self.assertEqual(first['display_item']['listing_facts']['item_price']['amount_minor'],16000)
        self.assertTrue(first['marketplace_url'].startswith('https://www.ebay.com/itm/'))
        self.assertEqual(view['recommendations'],[])
        self.assertEqual(view['progress']['stage'],'QUEUED')
        self.market.block = True
        thread = threading.Thread(target=self.worker.run_once)
        thread.start()
        try:
            self.assertTrue(self.market.entered.wait(3))
            during = self.view(identity)
            self.assertEqual(during['progress']['stage'],'READING_LISTINGS')
            self.assertEqual(len(during['candidates']),2)
            self.assertEqual(during['candidates'][0]['active_step'],'DETAIL')
        finally:
            self.market.release.set()
            thread.join(10)
        self.drain()
        after = self.view(identity)
        self.assertEqual(len(after['recommendations']),2)
        self.assertTrue(all(c.get('updated_at') for c in after['candidates']))
        self.assertTrue(all(c.get('case_id') for c in after['candidates']))
        self.assertEqual(len(self.worker.repo.requests('alice',identity)),5)
        reopened = GoalService(GoalWorker(Store(self.temp.name),goal_model=JsonModel(ModelSettings()),
            planner_model=StagingModel(),reviewer_model=StagingModel(),market=self.market,sources=FixtureSources([]))).view('alice',identity)
        self.assertEqual(reopened['recommendations'],after['recommendations'])

    def test_offline_analysis_preserves_real_candidates_and_never_claims_investigating(self):
        self.worker.planner_model = self.worker.reviewer_model = JsonModel(ModelSettings())
        self.worker.goal_model = JsonModel(ModelSettings())
        identity = self.create()
        self.drain()
        view = self.view(identity)
        self.assertEqual(len(view['candidates']),2)
        self.assertTrue(all(c['status']=='ANALYSIS_PAUSED' for c in view['candidates']))
        self.assertEqual(view['progress']['stage'],'PAUSED')
        self.assertFalse(view['progress']['busy'])
        self.assertEqual(view['recommendations'],[])
        self.assertEqual(self.worker.repo.requests('alice',identity),[])

    def test_search_failure_is_not_empty_success_and_retry_is_explicit(self):
        self.market.fail = True
        identity = self.create()
        self.drain()
        view = self.view(identity)
        self.assertEqual(view['progress']['stage'],'PAUSED')
        self.assertEqual(view['progress']['error_code'],'ebay_timeout')
        self.assertEqual(len(self.market.searches),1)
        self.assertFalse(self.worker.run_once())

    def test_empty_search_and_different_categories_keep_their_own_query(self):
        self.market.items.clear()
        for query,category in [('wireless headphones','audio'),('used sewing machine','home')]:
            identity = self.create(event_id=category,search_query=query,category=category,request=query,requirements=[])
            self.drain()
            view = self.view(identity)
            self.assertEqual(view['progress']['stage'],'NO_RESULTS')
            self.assertFalse(view['candidates'])
            self.assertEqual(view['plan']['queries'],[query])
        self.assertEqual(self.market.searches,['wireless headphones','used sewing machine'])

    def test_query_input_validation_and_preview_preservation(self):
        for query in [' ', 'x', 'a'*301]:
            with self.assertRaises(ValueError):
                analyze({'request':'A camera','search_query':query,'decision_days':3})
        draft = self.client.post('/v1/input/preview',json={'request':'A camera','search_query':'  mirrorless   camera  ','decision_days':3}).json()
        self.assertEqual(draft['search_query'],'mirrorless camera')
        response = self.client.post('/v1/input/commit',json={'draft_id':draft['draft_id'],'event_id':'commit'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.view(response.json()['goal_id'])['search_query'],'mirrorless camera')

    def test_changed_query_hides_old_scope_then_reuses_listing_without_duplicate(self):
        identity = self.create()
        self.drain()
        original = self.view(identity)
        current = self.worker.repo.get('alice',identity)
        self.worker.repo.change('alice',identity,'change-query',current['revision'],'A different purchase',current['requirements'],
            changes={'search_query':'sewing machine'})
        self.worker.run_once()
        before = self.view(identity)
        self.assertFalse(before['recommendations'])
        self.assertTrue(all(c['scope_match']['basis']=='search_scope' for c in before['candidates']))
        self.worker.run_once()
        after = self.view(identity)
        self.assertEqual(len(after['candidates']),2)
        self.assertEqual({c['candidate_id'] for c in after['candidates']},{c['candidate_id'] for c in original['candidates']})
        self.assertTrue(all(c['search_query']=='sewing machine' and c['result_invalidated'] for c in after['candidates']))

    def test_live_worker_never_executes_simulated_goals(self):
        self.market.live_only = True
        self.create(event_id='demo',is_simulated=True)
        live = self.create(event_id='live',search_query='wireless headphones')
        self.drain()
        self.assertEqual(self.market.searches,['wireless headphones'])
        self.assertTrue(self.view(live)['candidates'])

    def test_criteria_failure_retains_candidates_without_admitting_investigations(self):
        identity = self.create()
        from inspectbeforebuy_api.llm import ModelError
        with patch.object(self.worker.goal_model,'complete',side_effect=ModelError('model_timeout')):
            self.drain()
        view = self.view(identity)
        self.assertEqual(len(view['candidates']),2)
        self.assertFalse(view['recommendations'])
        self.assertTrue(all(not c.get('case_id') for c in view['candidates']))
        self.assertFalse(view['criteria_reviewed'])

    def test_one_detail_failure_keeps_photos_and_other_listing_details(self):
        identity = self.create()
        original = self.market.detail
        first = next(iter(self.market.items))
        def detail(item):
            if item == first:
                raise EbayError(404,'ebay_item_unavailable','unavailable')
            return original(item)
        with patch.object(self.market,'detail',side_effect=detail):
            self.drain()
        view = self.view(identity)
        failed = next(c for c in view['candidates'] if c['item_id']==first)
        self.assertEqual(failed['status'],'UNAVAILABLE')
        self.assertNotIn(failed['candidate_id'],view['recommendations'])
        self.assertTrue(failed['display_item']['gallery'])
        self.assertTrue(any(c.get('snapshot') for c in view['candidates']))

    def test_actual_workspace_renders_candidates_before_details_and_legacy_fast_plan(self):
        from streamlit.testing.v1 import AppTest
        identity = self.create()
        self.worker.run_once()
        self.worker.run_once()
        goal=self.worker.repo.get('alice',identity)
        self.worker.repo.mutate('alice',identity,'legacy-plan',goal['revision'],{},lambda db,g:g['plan'].pop('rationale',None))
        def call(method,path,body=None):
            response = self.client.request(method,path,json=body)
            self.assertLess(response.status_code,300,response.text)
            value=response.json()
            if path=='/v1/me':
                value.update(discovery_first=True,marketplace_configured=True)
            return value
        page=Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=call):
            app=AppTest.from_file(str(page))
            app.session_state['goal_access_token']='1'
            app.query_params['goal_id']=identity
            app.run(timeout=15)
        self.assertFalse(app.exception)
        self.assertTrue(any('Found on eBay' in str(w.value) for w in app.markdown))
        self.assertFalse(self.worker.repo.requests('alice',identity))

    def test_background_criteria_update_invalidates_an_older_edit_preview(self):
        identity=self.create()
        self.worker.run_once()
        draft=self.client.post('/v1/input/preview',json={'request':'Maximum budget USD 180','budget_usd':180.0,
            'selected_goal_id':identity}).json()
        current=self.worker.repo.get('alice',identity)
        def refine(db,g):
            g['intent']['requirements'].append({'requirement_id':'sensor','attribute':'sensor_clean','operator':'eq','target':True,'evidence_kind':'observation'})
        self.worker.repo.mutate('alice',identity,'background-criteria',current['revision'],{},refine)
        result=self.client.post('/v1/input/commit',json={'draft_id':draft['draft_id'],'event_id':'older-budget-edit'})
        self.assertEqual(result.status_code,409,result.text)
        self.assertEqual(result.json()['detail'],'goal_requirements_changed_since_preview')

    def test_frozen_candidate_scope_never_admits_or_calls_other_candidates(self):
        identity=self.create()
        self.worker.run_once()
        self.worker.run_once()
        target=self.view(identity)['candidates'][0]['candidate_id']
        budget=TrialBudget(self.temp.name,{'ebay':0,'model':4},{'planner':3,'reviewer':1})
        self.worker.planner_model=BudgetModel(StagingModel(),budget,'planner',identity,target)
        self.worker.reviewer_model=BudgetModel(StagingModel(),budget,'reviewer',identity,target)
        self.drain()
        view=self.view(identity)
        self.assertEqual(view['recommendations'],[target])
        self.assertTrue(all(not c.get('case_id') for c in view['candidates'] if c['candidate_id']!=target))


class TrialBudgetTests(unittest.TestCase):
    def test_role_caps_are_shared_and_count_every_attempt(self):
        from inspectbeforebuy_api.llm import ModelError
        with tempfile.TemporaryDirectory() as root:
            budget=TrialBudget(root,{'model':5},{'goal':1,'planner':3,'reviewer':1})
            budget.take('model','goal')
            with self.assertRaises(ModelError):
                budget.take('model','goal')
            for _ in range(3):
                budget.take('model','planner')
            with self.assertRaises(ModelError):
                budget.take('model','planner')
            budget.take('model','reviewer')
            with self.assertRaises(ModelError):
                budget.take('model','reviewer')

    def test_model_budget_only_dispatches_the_approved_goal(self):
        from unittest.mock import Mock
        from inspectbeforebuy_api.llm import ModelError
        with tempfile.TemporaryDirectory() as root:
            native=Mock(settings=StagingModel.settings)
            budget=TrialBudget(root,{'ebay':0,'model':1})
            model=BudgetModel(native,budget,'planner','approved-goal')
            packet=lambda goal:[{'role':'user','content':json.dumps({'goal_working_memory':{'goal_id':goal}})}]
            with self.assertRaises(ModelError):
                model.complete(packet('another-goal'))
            native.complete.assert_not_called()
            model.complete(packet('approved-goal'))
            with self.assertRaises(ModelError):
                model.complete(packet('approved-goal'))
            self.assertEqual(native.complete.call_count,1)

    def test_counts_failures_persists_and_is_atomic_between_workers(self):
        with tempfile.TemporaryDirectory() as root:
            budget = TrialBudget(root,{'ebay':2,'model':0})
            budget.take('ebay','/search')
            TrialBudget(root,{'ebay':2,'model':0}).take('ebay','/detail')
            with self.assertRaises(EbayError):
                budget.take('ebay','/search')
            from inspectbeforebuy_api.llm import ModelError
            with self.assertRaises(ModelError):
                budget.take('model','planner')


class ScopeTests(unittest.TestCase):
    def test_criteria_review_never_uses_model_queries_or_weakens_requirement_validation(self):
        from inspectbeforebuy_api.goal_planner import validate_criteria_review
        goal={'request':'A camera at most USD 200','requirements':[],'search_query':'mirrorless camera'}
        value={'title':'Camera','category':'camera','queries':['unused '+str(i) for i in range(6)],'model_options':[],
            'requirements':[{'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':200,
                'evidence_kind':'seller_statement','buyer_quote':'at most USD 200'}],'rationale':'Review explicit conditions.'}
        before=copy.deepcopy(value)
        plan,intent=validate_criteria_review(value,goal)
        self.assertEqual(plan['queries'],['mirrorless camera'])
        self.assertEqual(intent['requirements'][0]['target'],200)
        self.assertEqual(value,before)
        value['requirements'][0]['target']=100
        with self.assertRaises(ValueError):
            validate_criteria_review(value,goal)

    def check(self, query,title,category='Digital Cameras'):
        from inspectbeforebuy_api.goal_scope import scope
        return scope({'search_query':query},{'title':title,'summary':{'categories':[{'categoryId':'leaf','categoryName':category}],
            'leafCategoryIds':['leaf']}})['status']

    def test_generic_model_numbers_roman_versions_and_bundles(self):
        for title in ['Sony a7C II Body','SONY a7CII Body','Sony Alpha 7C II Mirrorless','Sony a7c2 with lens bundle']:
            self.assertEqual(self.check('Sony a7c2',title),'MATCH',title)
        self.assertEqual(self.check('Sony a7c2','Sony a7C Camera'),'MISMATCH')
        self.assertEqual(self.check('Sony a7c2','Sony Alpha 7C Camera'),'MISMATCH')
        self.assertEqual(self.check('Nikon Z6 II','Nikon Z6 Camera'),'MISMATCH')
        self.assertEqual(self.check('Nikon Z6 II','Nikon Z6II Camera'),'MATCH')
        self.assertEqual(self.check('Fujifilm X100 VI','Fujifilm X100VI with accessories'),'MATCH')
        self.assertEqual(self.check('Sony a7c2','Sony ILCE-7CM2'),'UNCERTAIN')

    def test_accessories_use_category_and_are_allowed_when_requested(self):
        self.assertEqual(self.check('Sony a7c2','Sony A7C II replacement part','Digital Camera Parts'),'MISMATCH')
        self.assertEqual(self.check('Pixel 8','Case for Pixel 8','Cases, Covers & Skins'),'MISMATCH')
        self.assertEqual(self.check('Pixel 8 case','Case for Pixel 8','Cases, Covers & Skins'),'MATCH')
        self.assertEqual(self.check('laptop battery','Replacement battery','Laptop Batteries'),'MATCH')
        self.assertEqual(self.check('laptop','Replacement battery','Laptop Batteries'),'MISMATCH')
        self.assertEqual(self.check('iPhone 13','Apple iPhone 14','Cell Phones'),'MISMATCH')
        self.assertEqual(self.check('Pixel 8','Google Pixel 8','Cell Phones'),'MATCH')
        self.assertEqual(self.check('Sony a7c2','Sony a7c2 body with accessories','Other Camera Accessories'),'UNCERTAIN')
