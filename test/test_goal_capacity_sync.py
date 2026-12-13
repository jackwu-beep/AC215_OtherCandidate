import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from inspectbeforebuy_api.goal_conditions import product_conditions
from inspectbeforebuy_api.goal_input import analyze
from inspectbeforebuy_api.goal_scope import scope
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from test import test_goal_shopping_controls as fixtures


class ProductCapacityTests(unittest.TestCase):
    def test_product_field_alone_adds_capacity_even_with_explicit_other_conditions(self):
        for conditions in (None,[],[{'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90}]):
            draft=analyze({'request':'Battery health 90% plus','search_query':'iphone 15pro 512g','conditions':conditions})
            self.assertTrue(draft['ready'],draft['clarifications'])
            self.assertEqual(draft['category'],'phone')
            row=next(r for r in draft['requirements'] if r['attribute']=='storage_gb')
            self.assertEqual((row['operator'],row['target']),('eq',512))

    def test_conflicting_typed_capacity_requires_clarification(self):
        draft=analyze({'request':'iPhone 15 Pro','category':'phone','search_query':'iphone 15pro 512g',
            'conditions':[{'requirement_id':'storage','attribute':'storage_gb','operator':'eq','target':128}]})
        self.assertFalse(draft['ready'])
        self.assertTrue(any('product name' in q and '512' in q for q in draft['clarifications']))

    def test_alternatives_do_not_silently_become_the_last_capacity(self):
        for query in ('iPhone 15 Pro 128GB 256GB 512GB','iPhone 15 Pro 128/256/512GB',
                'iPhone 15 Pro 128GB or 512GB','Galaxy S25 5G','phone weight 512g'):
            self.assertEqual(product_conditions(query),[],query)
        self.assertEqual(product_conditions('iPhone 512GB 512GB')[0]['target'],512)

    def test_legacy_query_filters_wrong_and_ambiguous_variants_without_saved_storage(self):
        goal={'search_query':'iphone 15pro 512g','requirements':[{'attribute':'battery_health_pct','operator':'gte','target':90}]}
        before=copy.deepcopy(goal)
        for title,status in [('iPhone 15 Pro 128GB','MISMATCH'),('iPhone 15 Pro 512GB','MATCH'),
                ('iPhone 15 Pro 128GB 256GB 512GB','UNCERTAIN'),('iPhone 15 Pro','UNCERTAIN')]:
            candidate={'title':title}
            self.assertEqual(scope(goal,candidate)['status'],status,title)
            if status!='MATCH':
                self.assertFalse(GoalWorker.eligible(goal,candidate))
        self.assertEqual(goal,before)

    def test_conflicting_listing_aspects_do_not_override_a_single_capacity_title(self):
        goal={'search_query':'iphone 15pro 512g','requirements':[]}
        candidate={'title':'iPhone 15 Pro 128GB','snapshot':{'item':{'aspects':[{'name':'Storage Capacity','value':'512 GB'}]}}}
        self.assertEqual(scope(goal,candidate)['status'],'UNCERTAIN')

    def test_ram_and_storage_are_not_treated_as_model_identifiers(self):
        goal={'search_query':'MacBook 16GB RAM 512GB SSD','requirements':[]}
        for title,status in [('MacBook 16GB RAM 512GB SSD','MATCH'),('MacBook 8GB RAM 512GB SSD','MISMATCH'),
                ('MacBook 16GB RAM 128GB SSD','MISMATCH')]:
            self.assertEqual(scope(goal,{'title':title})['status'],status,title)

    def test_multivariant_capacity_requires_an_exact_selected_variant(self):
        goal={'search_query':'iphone 15pro 512g','requirements':[]}
        candidate={'title':'iPhone 15 Pro 128GB 256GB 512GB','item_id':'v1|123456789012|0',
            'snapshot':{'item':{'aspects':[{'name':'Storage Capacity','value':'512 GB'}]}}}
        self.assertEqual(scope(goal,candidate)['status'],'UNCERTAIN')
        candidate['item_id']='v1|123456789012|123456789013'
        self.assertEqual(scope(goal,candidate)['status'],'MATCH')
        candidate['snapshot']['item']['aspects'][0]['value']='128 GB'
        self.assertEqual(scope(goal,candidate)['status'],'MISMATCH')


class CapacityWorkspaceTests(unittest.TestCase):
    setUp=fixtures.ShoppingApiTests.setUp
    tearDown=fixtures.ShoppingApiTests.tearDown

    def call(self,method,path,body=None):
        response=self.client.request(method,path,json=body)
        response.raise_for_status()
        result=response.json()
        if path=='/v1/me':
            result.update(discovery_first=True,marketplace_configured=True)
        return result

    def page(self,identity=None):
        file=Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
        app=AppTest.from_file(str(file),default_timeout=10)
        app.session_state['goal_access_token']='test-only'
        if identity:app.query_params['goal_id']=identity
        return app.run()

    def legacy(self):
        return self.call('POST','/v1/goals',{'event_id':'legacy','request':'iphone 15pro 512g, battery health 90% plus',
            'search_query':'iphone 15pro 512g','category':'phone',
            'requirements':[{'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':'observation'}]})

    def test_old_goal_edit_seeds_missing_storage_and_keeps_unsaved_battery_edit(self):
        old=self.legacy()
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=self.call):
            file=Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
            source=file.read_text().rsplit('\npage()',1)[0]+'\nedit_conditions(call("GET","/v1/goals/'+old['goal_id']+'"))'
            app=AppTest.from_string(source,default_timeout=10)
            app.session_state['goal_condition_schema']=self.call('GET','/v1/me')['condition_schema']
            app.run()
            self.assertFalse(app.exception)
            self.assertTrue(next(w for w in app.checkbox if w.label=='Storage').value)
            self.assertEqual(next(w for w in app.number_input if w.label=='Storage value (GB)').value,512)
            next(w for w in app.number_input if w.label=='Battery health value (%)').set_value(95).run()
            next(w for w in app.text_input if w.label=='Product or model').set_value('iphone 15pro 256g').run()
            self.assertFalse(app.exception)
            self.assertEqual(next(w for w in app.number_input if w.label=='Storage value (GB)').value,256)
            self.assertEqual(next(w for w in app.number_input if w.label=='Battery health value (%)').value,95)
            next(w for w in app.button if w.label=='Save conditions').click().run()
            self.assertFalse(app.exception)
        current=self.call('GET','/v1/goals/'+old['goal_id'])
        rows={r['attribute']:r for r in (current.get('intent') or {}).get('requirements',current['requirements'])}
        self.assertEqual(rows['storage_gb']['target'],256)
        self.assertEqual(rows['battery_health_pct']['target'],95)
        self.assertEqual(current['requirements_revision'],old['requirements_revision']+1)

    def test_editing_product_to_multiple_capacities_does_not_choose_the_last_one(self):
        old=self.legacy()
        file=Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
        source=file.read_text().rsplit('\npage()',1)[0]+'\nedit_conditions(call("GET","/v1/goals/'+old['goal_id']+'"))'
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=self.call):
            app=AppTest.from_string(source,default_timeout=10)
            app.session_state['goal_condition_schema']=self.call('GET','/v1/me')['condition_schema']
            app.run()
            next(w for w in app.text_input if w.label=='Product or model').set_value('iphone 15pro 128GB 256GB 512GB').run()
            self.assertFalse(app.exception)
            self.assertFalse(next(w for w in app.checkbox if w.label=='Storage').value)

    def test_search_phrase_alone_seeds_new_purchase_in_one_click(self):
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=self.call):
            app=self.page()
            next(w for w in app.text_area if w.label=='What do you want to buy, and what matters?').set_value('A phone with battery health 90% plus').run()
            next(w for w in app.text_input if w.label=='eBay search phrase').set_value('iphone 15pro 512g').run()
            self.assertFalse(app.exception)
            self.assertEqual(next(w for w in app.number_input if w.label=='Storage value (GB)').value,512)
            next(w for w in app.button if w.label=='Start search').click().run()
            self.assertFalse(app.exception)
            goals=self.call('GET','/v1/goals')
            self.assertEqual(len(goals),1)
            saved=self.call('GET','/v1/goals/'+goals[0]['goal_id'])
            row=next(r for r in saved['requirements'] if r['attribute']=='storage_gb')
            self.assertEqual(row['target'],512)

    def test_saving_old_goal_adds_capacity_without_a_new_goal_or_budget_reset(self):
        old=self.legacy()
        result=self.call('PUT','/v1/goals/'+old['goal_id']+'/specification',{'event_id':'recover','expected_revision':old['revision'],
            'search_query':old['search_query'],'category':'phone','conditions':old['requirements']})
        self.assertEqual(result['goal_id'],old['goal_id'])
        self.assertEqual(len(self.call('GET','/v1/goals')),1)
        self.assertEqual(result['limits'],old['limits'])
        self.assertIn(512,[r['target'] for r in (result.get('intent') or {}).get('requirements',result['requirements']) if r['attribute']=='storage_gb'])

    def test_conflicting_specification_is_rejected_without_changing_saved_goal(self):
        old=self.legacy()
        response=self.client.put('/v1/goals/'+old['goal_id']+'/specification',json={'event_id':'conflict','expected_revision':old['revision'],
            'search_query':old['search_query'],'category':'phone','conditions':[{'requirement_id':'storage','attribute':'storage_gb','operator':'eq','target':128}]})
        self.assertEqual(response.status_code,422,response.text)
        current=self.call('GET','/v1/goals/'+old['goal_id'])
        self.assertEqual(current['requirements_revision'],old['requirements_revision'])
        self.assertEqual(current['requirements'],old['requirements'])

    def test_existing_wrong_capacity_result_is_hidden_and_cannot_remain_recommended(self):
        from inspectbeforebuy_api.ebay import normalize_item
        from inspectbeforebuy_api.agent.tools import digest
        for snapshot,capacity in zip(self.market.items.values(),(128,512)):
            raw={**snapshot['raw'],'title':'iPhone 15 Pro '+str(capacity)+'GB'}
            snapshot.update(raw=raw,item=normalize_item(raw),sha256=digest(raw))
        goal=self.call('POST','/v1/goals',{'event_id':'pre-fix','request':'iPhone 15 Pro','search_query':'iphone 15pro',
            'category':'phone','budget_scope':'before_tax','requirements':[{'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':200,'evidence_kind':'seller_statement'}]})
        fixtures.ShoppingApiTests.drain(self)
        old=self.call('GET','/v1/goals/'+goal['goal_id'])
        self.assertEqual(len(old['recommendations']),2)
        stored=self.worker.repo.get('alice',goal['goal_id'])
        stored['search_query']='iphone 15pro 512g'
        with self.worker.repo.store.connect() as db:
            self.worker.repo.write(db,stored)
            for candidate in self.worker.repo.candidates('alice',goal['goal_id']):
                candidate['search_query']=stored['search_query']
                db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),candidate['candidate_id']))
        result=self.call('GET','/v1/goals/'+goal['goal_id'])
        wrong=next(c for c in result['candidates'] if '128GB' in c['title'])
        right=next(c for c in result['candidates'] if '512GB' in c['title'])
        self.assertEqual(wrong['display_group'],'hidden')
        self.assertEqual(result['recommendations'],[right['candidate_id']])
        self.assertEqual(result['model_requests_used'],old['model_requests_used'])
        self.assertEqual(result['requirements_revision'],old['requirements_revision'])
        self.assertEqual(result['requirements'],old['requirements'])
        self.assertEqual(result['search_conditions'][0]['target'],512)
