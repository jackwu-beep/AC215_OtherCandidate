import copy
import itertools
import json
from pathlib import Path
import unittest

from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.ebay import normalize_item
from inspectbeforebuy_api.goal_conditions import condition_coverage
from inspectbeforebuy_api.goal_input import analyze
from inspectbeforebuy_api.goal_listing_assessment import listing_claims
from inspectbeforebuy_api.goal_scope import scope,search_key
from inspectbeforebuy_api.spec_conditions import scan
from inspectbeforebuy_api.spec_evidence import suggestions
from inspectbeforebuy_api.spec_context import fact_issue
from inspectbeforebuy_app.goal_refresh import signature
from test import test_goal_shopping_controls as fixtures


class SpecificationEdgeCases(unittest.TestCase):
    def test_frozen_adversarial_cases(self):
        cases=json.loads((Path(__file__).parent/'fixtures/specification_edge_cases.json').read_text())
        attributes={'storage_gb','memory_gb','video_memory_gb','battery_health_pct','shutter_count','carrier_unlocked','lens_included'}
        for case in cases:
            with self.subTest(group=case['group'],name=case['name']):
                group,value,expected=case['group'],case['input'],case['expected']
                if group=='buyer':
                    category='computer' if 'MacBook' in value or 'laptop' in value else 'camera' if 'Nikon' in value or '相机' in value else 'phone'
                    actual=analyze({'request':value,'search_query':value,'category':category,'conditions':[]})
                    if isinstance(expected,dict):
                        self.assertTrue(actual['ready'],actual['clarifications'])
                        row=next(r for r in actual['requirements'] if r['attribute']==expected['attribute'])
                        self.assertEqual((row['operator'],row['target']),(expected['operator'],expected['target']))
                    elif 'lens cap' in value:
                        self.assertFalse(any(r['attribute']=='lens_included' for r in actual['requirements']))
                    else:
                        self.assertFalse(actual['ready'])
                        self.assertTrue(actual['clarifications'])
                elif group=='scope':
                    self.assertEqual(scope({'search_query':value['query'],'requirements':[]},{'title':value['title']})['status'],expected)
                elif group=='evidence':
                    self.assertEqual({r['attribute']:r['value'] for r in suggestions(value,attributes)[0]},expected)
                elif group=='listing_fact':
                    self.assertEqual(listing_claims({'title':value}).get(expected['attribute'],{}).get('value'),expected['value'])
                elif group=='query_reuse':
                    self.assertEqual(search_key(value[0])==search_key(value[1]),expected)
                elif group=='ui_refresh':
                    goal={'goal_id':'g','candidates':[{'candidate_id':'a','status':'WAITING','investigation_summary':{'revision':1,'evidence':[]},'snapshot':{'item':{'title':'Phone 512GB'},'sha256':'a'}}]}
                    changed=copy.deepcopy(goal)
                    if value=='evidence':changed['candidates'][0]['investigation_summary']['evidence'].append({'value':90})
                    elif value=='receipt_only':changed['candidates'][0]['investigation_summary']['revision']=2
                    else:changed['candidates'][0]['snapshot']['item']['title']='Phone 128GB'
                    self.assertEqual(signature(goal)!=signature(changed),expected)

    def test_all_capacity_label_orders_and_orientations(self):
        fields=[('memory_gb',16,'RAM'),('storage_gb',512,'SSD'),('video_memory_gb',8,'VRAM')]
        expected={a:n for a,n,_ in fields}
        for order in itertools.permutations(fields):
            for styles in itertools.product(('prefix','suffix'),repeat=3):
                for separator in (' ', ', '):
                    text='Laptop '+separator.join(label+' '+str(n)+'GB' if style=='prefix' else str(n)+'GB '+label for (a,n,label),style in zip(order,styles))
                    with self.subTest(text=text):
                        rows,_,issues=scan(text,'computer')
                        self.assertEqual(issues,[])
                        self.assertEqual({r['attribute']:r['target'] for r in rows},expected)
                        self.assertEqual({a:c['value'] for a,c in listing_claims({'title':text}).items()},expected)

    def test_capability_and_installed_value_stay_separate(self):
        claims=listing_claims({'title':'Laptop RAM 16GB; supports RAM up to 32GB'})
        self.assertEqual(claims['memory_gb']['value'],16)
        candidate={'title':'Laptop supports RAM up to 32GB','snapshot':{'item':{'aspects':[{'name':'RAM Size','value':'16GB'}]}}}
        self.assertEqual(listing_claims(candidate)['memory_gb']['value'],16)
        self.assertEqual(scope({'search_query':'Laptop RAM 32GB','requirements':[]},candidate)['status'],'MISMATCH')

    def test_selected_model_requires_one_explicit_variant(self):
        goal={'search_query':'iPhone 15 Pro','requirements':[]}
        candidate={'item_id':'v1|123|0','title':'iPhone 15 Pro / iPhone 14 Pro','snapshot':{'item':{'aspects':[{'name':'Model','value':'iPhone 15 Pro'}]}}}
        self.assertEqual(scope(goal,candidate)['status'],'UNCERTAIN')
        candidate['item_id']='v1|123|456'
        self.assertEqual(scope(goal,candidate)['status'],'MATCH')
        candidate['snapshot']['item']['aspects'][0]['value']='iPhone 14 Pro'
        self.assertEqual(scope(goal,candidate)['status'],'MISMATCH')
        candidate['snapshot']['item']['aspects'][0]['value']='iPhone 15 Pro / iPhone 14 Pro'
        self.assertEqual(scope(goal,candidate)['status'],'UNCERTAIN')

    def test_snapshot_identity_and_bundles_are_respected(self):
        goal={'search_query':'iPhone 15 Pro','requirements':[]}
        candidate={'title':'iPhone 15 Pro','snapshot':{'item':{'title':'iPhone 14 Pro'}}}
        self.assertEqual(scope(goal,candidate)['status'],'MISMATCH')
        for title in ('iPhone 15 Pro with case','iPhone 15 Pro with new battery'):
            self.assertEqual(scope(goal,{'title':title})['status'],'MATCH')
        self.assertEqual(search_key('Galaxy S24+'),search_key('Galaxy S24 Plus'))

    def test_required_coverage_preserves_supported_predicates(self):
        for text in ('iPhone 15 Pro must have storage 512GB','phone must have battery health at least 90%',
                'MacBook must have 16GB RAM','Nikon Z6 II must have lens included'):
            with self.subTest(text=text):
                result=analyze({'request':text,'search_query':text,'conditions':[]})
                self.assertTrue(result['ready'],result['clarifications'])
        self.assertTrue(condition_coverage('touchscreen required',[]))

    def test_current_inspections_and_source_urls_are_not_historical_or_questions(self):
        self.assertIsNone(fact_issue('The offered unit was erased, activated and set up without the previous owner account.'))
        self.assertIsNone(fact_issue('Battery Health 90% from https://example.com/photo?unit=one'))
        self.assertEqual(listing_claims({'title':'Phone','snapshot':{'item':{'description':'Battery is at 79% maximum capacity'}}})['battery_health_pct']['value'],79)
        self.assertEqual(condition_coverage('I need a reliable everyday phone for calls, maps and photos.',[]),[])
        self.assertTrue(condition_coverage('I need a phone with eSIM',[]))
        self.assertTrue(condition_coverage('I need a phone that must support eSIM',[]))


class SpecificationEdgeApiTests(unittest.TestCase):
    setUp=fixtures.ShoppingApiTests.setUp
    tearDown=fixtures.ShoppingApiTests.tearDown
    drain=fixtures.ShoppingApiTests.drain
    view=fixtures.ShoppingApiTests.view

    def create(self,query,title,category='phone',requirements=()):
        for snapshot in self.market.items.values():
            snapshot['raw']['title']=title
            snapshot.update(item=normalize_item(snapshot['raw']),sha256=digest(snapshot['raw']))
        rows=[{'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':200,'evidence_kind':'seller_statement'},*requirements]
        response=self.client.post('/v1/goals',json={'event_id':'edge','request':query,'search_query':query,'category':category,
            'budget_scope':'before_tax','conditions_confirmed':True,'requirements':rows})
        self.assertEqual(response.status_code,201,response.text)
        self.drain()
        return response.json()['goal_id']

    def test_unsafe_scope_cannot_be_recommended_even_if_reviewer_accepts(self):
        for query,title,category,rows in [
                ('iPhone 15 Pro','iPhone 15 Pro replacement screen','phone',[]),
                ('Samsung Galaxy S24+','Samsung Galaxy S24','phone',[]),
                ('iPhone 15 Pro','iPhone 15 Pro / iPhone 14 Pro','phone',[]),
                ('Laptop RAM 32GB','Laptop supports RAM up to 32GB','computer',[{'requirement_id':'ram','attribute':'memory_gb','operator':'eq','target':32,'evidence_kind':'seller_statement'}])]:
            with self.subTest(title=title):
                self.tearDown();self.setUp()
                identity=self.create(query,title,category,rows)
                self.assertEqual(self.view(identity)['recommendations'],[])

    def test_correct_device_still_reaches_recommendation(self):
        identity=self.create('Samsung Galaxy S24+','Samsung Galaxy S24 Plus')
        self.assertEqual(len(self.view(identity)['recommendations']),2)

    def test_questions_and_historical_readings_cannot_be_saved_as_observations(self):
        requirements=[{'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':'observation'}]
        identity=self.create('iPhone 15 Pro','iPhone 15 Pro',requirements=requirements)
        candidate=self.worker.repo.candidates('alice',identity)[0]
        path='/v1/goals/'+identity+'/candidates/'+candidate['candidate_id']
        for index,text in enumerate(('Battery health: 90%?','Battery health: 90% last year','Battery health: 90% on my old phone')):
            response=self.client.post(path+'/observations',json={'event_id':'question-'+str(index),'expected_revision':self.view(identity)['revision'],'text':text,'kind':'observation'})
            self.assertEqual(response.status_code,422,response.text)
        record=self.service.detail('alice',identity,candidate['candidate_id'])['investigation']
        self.assertFalse(any(e.get('value')==90 and e['kind']=='observation' for e in record['evidence']))
        self.assertEqual(self.view(identity)['recommendations'],[])
        response=self.client.post(path+'/observations',json={'event_id':'measured','expected_revision':self.view(identity)['revision'],'text':'Battery health: 90%','kind':'observation'})
        self.assertEqual(response.status_code,200,response.text)
        self.drain()
        self.assertEqual(len(self.view(identity)['recommendations']),1)

    def test_detailed_evidence_cannot_bypass_question_validation(self):
        identity=self.create('iPhone 15 Pro','iPhone 15 Pro')
        candidate=self.worker.repo.candidates('alice',identity)[0]
        response=self.client.post('/v1/goals/'+identity+'/candidates/'+candidate['candidate_id']+'/evidence',json={
            'event_id':'direct-question','expected_revision':self.view(identity)['revision'],'evidence':[{
                'evidence_id':'q','attribute':'battery_health_pct','value':90,'kind':'observation','text':'Battery health: 90%?',
                'subject':candidate['item_id'],'time':'current','certainty':'asserted'}]})
        self.assertEqual(response.status_code,422,response.text)

    def test_bad_ranges_and_uncovered_conditions_have_clear_previews(self):
        for text,category in [('phone storage 128GB to 256GB to 512GB','phone'),('MacBook storage 1,5GB RAM 16GB','computer'),
                ('iPhone 15 Pro must support eSIM','phone')]:
            with self.subTest(text=text):
                response=self.client.post('/v1/input/preview',json={'request':text,'search_query':text,'category':category,'conditions':[]})
                self.assertEqual(response.status_code,200,response.text)
                value=response.json()
                self.assertFalse(value['ready'])
                self.assertTrue(value['clarifications'])
                committed=self.client.post('/v1/input/commit',json={'draft_id':value['draft_id'],'event_id':'blocked-'+value['draft_id']})
                self.assertEqual(committed.status_code,422,committed.text)
        self.assertEqual(self.client.get('/v1/goals').json(),[])

    def test_uncovered_conditions_block_direct_goals_and_specification_updates(self):
        identity=self.create('iPhone 15 Pro must support eSIM','iPhone 15 Pro')
        value=self.view(identity)
        self.assertEqual(value['recommendations'],[])
        self.assertTrue(value['condition_warnings'])
        revision=value['requirements_revision']
        response=self.client.put('/v1/goals/'+identity+'/specification',json={'event_id':'unsupported','expected_revision':value['revision'],
            'search_query':'iPhone 15 Pro','category':'phone','conditions':[],'notes':'Must have touchscreen'})
        self.assertEqual(response.status_code,422,response.text)
        self.assertEqual(self.view(identity)['requirements_revision'],revision)
