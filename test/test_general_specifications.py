import copy
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from contracts.conditions import matches,compatible
from inspectbeforebuy_api.goal_conditions import parse_explicit,product_conditions,review_conditions,canonical_request,remaining_context
from inspectbeforebuy_api.goal_input import analyze,observations
from inspectbeforebuy_api.goal_listing_assessment import listing_claims
from inspectbeforebuy_api.goal_scope import scope,storage_values,search_key
from inspectbeforebuy_api.numeric_evidence import validate_numeric_anchor
from inspectbeforebuy_api.spec_evidence import suggestions
from inspectbeforebuy_api.spec_values import capacity_tokens
from inspectbeforebuy_api.investigation_questions import seller_question_message
from test import test_goal_shopping_controls as fixtures


class GeneralSpecificationTests(unittest.TestCase):
    def rows(self,text,category=None):
        return {r['attribute']:r for r in parse_explicit(text,category=category)}

    def test_capacity_units_and_input_paths_agree(self):
        for raw,expected in [('512G',512),('512GB',512),('1T',1000),('1TB',1000),('1,024 GB',1024),
                ('512MB',.512),('1GiB',1.073741824),('1TiB',1099.511627776),('５１２ＧＢ',512)]:
            text='MacBook storage '+raw
            with self.subTest(raw=raw):
                self.assertEqual(self.rows(text,'computer')['storage_gb']['target'],expected)
                self.assertEqual(storage_values({'title':text}),[expected])
                found,warnings=suggestions('Storage: '+raw,{'storage_gb'})
                self.assertFalse(warnings)
                self.assertEqual(found,[{'attribute':'storage_gb','value':expected}])

    def test_ram_vram_remaining_space_and_weight_stay_separate(self):
        for text in ('MacBook 16G RAM 1T SSD','MacBook RAM 16GB SSD 1TB'):
            rows=self.rows(text,'computer')
            self.assertEqual(rows['memory_gb']['target'],16)
            self.assertEqual(rows['storage_gb']['target'],1000)
        rows=self.rows('MacBook Pro 16GB RAM 512GB SSD 8GB VRAM','computer')
        self.assertEqual(rows['memory_gb']['target'],16)
        self.assertEqual(rows['storage_gb']['target'],512)
        self.assertEqual(rows['video_memory_gb']['target'],8)
        self.assertEqual(self.rows('MacBook SSD 1TB, free space 128GB')['storage_gb']['target'],1000)
        for text in ('Sony A7C II 500g','camera weighing 512g','Galaxy S25 5G','GPU 8GB VRAM'):
            self.assertNotIn('storage_gb',self.rows(text),text)

    def test_memory_labels_bind_to_one_capacity_in_each_input_path(self):
        expected={'memory_gb':16,'storage_gb':512,'video_memory_gb':8}
        for text in ('Laptop RAM 16GB SSD 512GB VRAM 8GB','Laptop 16GB RAM 512GB SSD 8GB VRAM',
                'Computer 8GB video memory 16GB RAM 512GB SSD','Computer graphics memory 8GB RAM 16GB SSD 512GB'):
            with self.subTest(text=text):
                draft=analyze({'request':text,'search_query':text,'category':'computer','conditions':[]})
                self.assertTrue(draft['ready'],draft['clarifications'])
                self.assertEqual({r['attribute']:r['target'] for r in draft['requirements']},expected)
                self.assertEqual({a:c['value'] for a,c in listing_claims({'title':text}).items()},expected)
        rows,warnings=suggestions('Video memory: 8GB; RAM: 16GB; Storage: 512GB',set(expected))
        self.assertFalse(warnings)
        self.assertEqual({r['attribute']:r['value'] for r in rows},expected)
        validate_numeric_anchor(1.073741824,'Video memory 1GiB',attribute='video_memory_gb')
        goal={'category':'computer','search_query':'laptop VRAM 8GB','requirements':[{'attribute':'video_memory_gb','operator':'eq','target':8}]}
        self.assertEqual(scope(goal,{'title':'Laptop VRAM 4GB'})['status'],'MISMATCH')
        self.assertEqual(scope(goal,{'title':'Laptop VRAM 8GB'})['status'],'MATCH')

    def test_resolved_metadata_does_not_break_questions_for_remaining_conditions(self):
        from inspectbeforebuy_api.goal_listing_assessment import METADATA
        checks=[{'check_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':'observation'}]
        record={'purchase_goal_id':'audit','product':{'model':'Device'}}
        for attribute in METADATA:
            with self.subTest(attribute=attribute):
                findings={'resolved':{'attribute':attribute,'requirement_status':'MET','evidence_status':'SUPPORTED'}}
                message,_=seller_question_message(record,checks,'Could you confirm the current battery health?',findings)
                self.assertLessEqual(len(message),300)
                self.assertIn('battery health',message.lower())

    def test_counts_percent_words_and_money_scales_preserve_boundaries(self):
        for text,op,target in [('Nikon Z6 II shutter count under 20k','lt',20000),
                ('相机快门不超过2万次','lte',20000),('camera shutter count at least 12,000','gte',12000)]:
            row=self.rows(text,'camera')['shutter_count']
            self.assertEqual((row['operator'],row['target']),(op,target))
        self.assertEqual(self.rows('phone battery health at least 90 percent')['battery_health_pct']['target'],90)
        for raw,target in [('1k',1000),('1,000',1000),('2千',2000)]:
            draft=analyze({'request':'A camera budget USD '+raw,'category':'camera'})
            self.assertTrue(draft['ready'],draft['clarifications'])
            self.assertEqual(draft['requirements'][0]['target'],target)

    def test_foreign_currency_and_malformed_numbers_are_never_assumed_usd(self):
        for raw in ('C$500','A$500','CAD 500','EUR 500','￥500'):
            draft=analyze({'request':'A camera budget '+raw,'category':'camera'})
            self.assertFalse(draft['ready'])
            self.assertFalse(any(r['attribute']=='total_price_usd' for r in draft['requirements']))
        for text in ('MacBook storage 1,5GB','camera budget USD 1,5'):
            self.assertFalse(analyze({'request':text})['ready'],text)

    def test_ranges_support_mixed_units_and_shared_unit(self):
        for text,attr,target in [('storage between 512GB and 1TB','storage_gb',[512,1000]),
                ('storage 128 to 512GB','storage_gb',[128,512]),('storage 128-512GB','storage_gb',[128,512]),('RAM between 16 and 32GB','memory_gb',[16,32]),
                ('battery health between 90 and 95%','battery_health_pct',[90,95])]:
            row=self.rows(text)[attr]
            self.assertEqual((row['operator'],row['target']),('between',target),text)
        for text in ('iPhone 128GB or 512GB','iPhone 128/256/512GB','phone battery health 90% or battery health 95%'):
            self.assertFalse(analyze({'request':text,'category':'phone'})['ready'],text)

    def test_invalid_bounds_and_soft_preferences_need_confirmation(self):
        for text in ('phone battery health 190%','camera shutter count -20','storage between 512GB and 128GB',
                'phone preferably 512GB','camera ideally shutter count 20k'):
            self.assertFalse(analyze({'request':text})['ready'],text)

    def test_boolean_and_text_conditions_are_not_silently_lost(self):
        for text,category,wanted in [
                ('iPhone 15 Pro factory unlocked','phone',{'carrier_unlocked':True}),
                ('phone not unlocked','phone',{'carrier_unlocked':False}),
                ('Sony A7C II Sony E mount lens included','camera',{'lens_included':True,'lens_mount':'Sony E mount'}),
                ('Sony A7C II body only','camera',{'lens_included':False}),
                ('MacBook with Apple M2 Pro processor','computer',{'cpu_model':'Apple M2 Pro'})]:
            draft=analyze({'request':text,'search_query':text,'category':category,'conditions':[]})
            self.assertTrue(draft['ready'],draft['clarifications'])
            rows={r['attribute']:r['target'] for r in draft['requirements']}
            for attribute,target in wanted.items():self.assertEqual(rows[attribute],target)

    def test_evidence_rejects_wrong_units_ranges_guarantees_and_other_units(self):
        attributes={'battery_health_pct','storage_gb','shutter_count'}
        for text in ('Battery health: 90 mAh','Battery health: 90% or 85%','Storage: 256GB or 512GB',
                'Other unit battery health: 93%','Guaranteed minimum battery health: 90%','Shutter count: 1.5'):
            found,warnings=suggestions(text,attributes)
            self.assertEqual(found,[],text)
            self.assertTrue(warnings,text)
        found,warnings=suggestions('Storage: 1TB; Storage: 1000GB',attributes)
        self.assertFalse(warnings)
        self.assertEqual(found,[{'attribute':'storage_gb','value':1000}])

    def test_numeric_anchors_keep_original_quotes_when_units_are_converted(self):
        for value,text,attribute in [(1000,'Storage 1TB','storage_gb'),(.512,'Storage 512MB','storage_gb'),
                (1.073741824,'RAM 1GiB','memory_gb'),(.1073741824,'RAM 0.1GiB','memory_gb')]:
            validate_numeric_anchor(value,text,attribute=attribute)
            self.assertEqual(capacity_tokens(text,attribute=attribute)[0]['value'],value)
        validate_numeric_anchor(20000,'Shutter count 20k','20k',attribute='shutter_count')
        for value,text in [(1000,'Storage 1GB'),(512,'Storage 512MB')]:
            with self.assertRaises(ValueError):validate_numeric_anchor(value,text,attribute='storage_gb')

    def test_model_family_generation_accessories_and_bundle_are_independent(self):
        for query,title,status in [
                ('MacBook Air M2 16GB RAM 512GB SSD','MacBook Pro M2 16GB RAM 512GB SSD','MISMATCH'),
                ('Nikon Z6 Mark II','Nikon Z6 II','MATCH'),
                ('Canon EOS R6 Mark II','Canon EOS R6 II','MATCH'),
                ('iPhone 15 Pro 512GB battery health 90%','iPhone 14 Pro 512GB','MISMATCH'),
                ('iPhone 15 Pro','iPhone 15 Pro Max','MISMATCH'),
                ('Sony A7C II','Sony A7C II BOX ONLY','MISMATCH'),
                ('Nikon Z6 II with lens','Lens for Nikon Z6 II','MISMATCH'),
                ('Pixel 8 case','Case for Pixel 8','MATCH'),
                ('MacBook Pro 14 inch M2','MacBook Pro 16 inch M2','MISMATCH')]:
            self.assertEqual(scope({'search_query':query,'requirements':[]},{'title':title})['status'],status,(query,title))

    def test_equivalent_partial_item_specifics_do_not_create_model_conflicts(self):
        candidate={'title':'MacBook Air M2 512GB','snapshot':{'item':{'aspects':[{'name':'Model','value':'MacBook Air'}]}}}
        self.assertEqual(scope({'search_query':'MacBook Air M2 512GB','requirements':[]},candidate)['status'],'MATCH')
        candidate['snapshot']['item']['aspects'][0]['value']='MacBook Pro'
        self.assertEqual(scope({'search_query':'MacBook Air M2 512GB','requirements':[]},candidate)['status'],'UNCERTAIN')

    def test_aliases_do_not_collapse_real_hardware_differences(self):
        for attr,value,target in [('lens_mount','E-mount','Sony E'),('lens_mount','sony e','Sony E'),('cpu_model','M2','Apple M2')]:
            self.assertTrue(matches(value,{'attribute':attr,'operator':'eq','target':target}))
        for attr,value,target in [('lens_mount','Canon EF-S','Canon EF'),('cpu_model','M2 Pro','M2')]:
            self.assertFalse(matches(value,{'attribute':attr,'operator':'eq','target':target}))
        self.assertTrue(compatible({'operator':'gte','target':256},{'operator':'eq','target':512}))
        self.assertFalse(compatible({'operator':'gt','target':512},{'operator':'lte','target':512}))

    def test_equivalent_search_formats_reuse_scope_but_color_and_year_changes_do_not(self):
        for first,second in [('iPhone 15 Pro 512g','IPHONE 15 PRO 512GB'),('Nikon Z6 Mark II','Nikon Z6II')]:
            self.assertEqual(search_key(first),search_key(second))
            self.assertEqual(scope({'search_query':second,'requirements':[]},{'title':second,'search_query':first})['status'],'MATCH')
        for first,second in [('iPhone 15 Pro blue','iPhone 15 Pro red'),('iPhone 15 Pro 2022','iPhone 15 Pro 2023')]:
            self.assertNotEqual(search_key(first),search_key(second))

    def test_legacy_goals_with_missing_physical_conditions_need_review_without_mutation(self):
        goal={'category':'phone','search_query':'iPhone 15 Pro factory unlocked','requirements':[]}
        original=copy.deepcopy(goal)
        self.assertTrue(review_conditions(goal))
        self.assertEqual(goal,original)
        goal['requirements']=[{'attribute':'carrier_unlocked','operator':'eq','target':True,'evidence_kind':'observation'}]
        self.assertFalse(review_conditions(goal))
        old={'category':'computer','search_query':'MacBook 1TB','requirements':[{'attribute':'storage_gb','operator':'eq','target':1024,'evidence_kind':'seller_statement'}]}
        self.assertTrue(review_conditions(old))

    def test_canonical_roundtrip_keeps_false_boolean_conditions_and_text_aliases(self):
        for query,text in [('phone','phone not unlocked'),('Nikon Z6 II','Nikon Z6 II body only')]:
            rows=parse_explicit(text)
            rebuilt=parse_explicit(canonical_request(query,rows))
            self.assertEqual([(r['attribute'],r['target']) for r in rebuilt],[(r['attribute'],r['target']) for r in rows])

    def test_budget_in_product_phrase_is_confirmed_and_invalid_ranges_do_not_activate(self):
        draft=analyze({'request':'A camera for travel','search_query':'Nikon Z6 II budget USD 1k','category':'camera','conditions':[]})
        self.assertTrue(draft['ready'],draft['clarifications'])
        self.assertEqual(next(r['target'] for r in draft['requirements'] if r['attribute']=='total_price_usd'),1000)
        for text in ('camera budget USD -10','camera budget USD 0','camera budget between USD 800 and USD 500'):
            self.assertFalse(analyze({'request':text,'category':'camera'})['ready'],text)

    def test_broadening_condition_compatible_with_product_phrase_is_allowed(self):
        draft=analyze({'request':'phone','search_query':'iPhone 15 Pro 512GB','category':'phone',
            'conditions':[{'requirement_id':'storage','attribute':'storage_gb','operator':'gte','target':256}]})
        self.assertTrue(draft['ready'],draft['clarifications'])
        self.assertEqual(draft['requirements'][0]['target'],256)
        self.assertEqual(scope(draft,{'title':'iPhone 15 Pro 128GB'})['status'],'MISMATCH')

    def test_preexisting_product_constraint_cannot_be_contradicted_by_an_incremental_edit(self):
        current={'request':'phone battery health at least 90%','category':'phone','search_query':'iPhone 15 Pro battery health 90%',
            'requirements':[{'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':'observation'}]}
        draft=analyze({'request':'Battery health at most 80%','category':'phone'},current)
        self.assertFalse(draft['ready'])

    def test_unrecognized_product_category_does_not_silently_drop_detected_requirements(self):
        draft=analyze({'request':'A device with at least 512GB','category':'unknown','conditions':[]})
        self.assertFalse(draft['ready'])

    def test_negated_carrier_status_does_not_negate_an_unrelated_battery_condition(self):
        for text,value in [('phone not unlocked, battery health 90%',False),('phone not carrier locked, battery health 90%',True)]:
            draft=analyze({'request':text,'category':'phone'})
            self.assertTrue(draft['ready'],draft['clarifications'])
            rows={r['attribute']:r['target'] for r in draft['requirements']}
            self.assertEqual(rows['carrier_unlocked'],value)
            self.assertEqual(rows['battery_health_pct'],90)
        self.assertFalse(analyze({'request':'phone not 128GB','category':'phone'})['ready'])

    def test_uncertain_seller_statements_never_become_asserted_facts(self):
        for text in ('Maybe battery health: 90%','Battery health: 90% probably','Not sure carrier unlocked: yes'):
            rows,warnings=suggestions(text,{'battery_health_pct','carrier_unlocked'})
            self.assertEqual(rows,[],text)
            self.assertTrue(warnings,text)
        self.assertFalse('shutter_count' in listing_claims({'title':'Nikon Z6 II under 20k shutter count'}))
        self.assertEqual(self.rows('Nikon Z6 II under 20k shutter count')['shutter_count']['target'],20000)

    def test_product_and_units_do_not_reappear_as_spurious_purchase_notes(self):
        text='MacBook Air M2 16G RAM 1T SSD'
        self.assertEqual(remaining_context(text,text),'')
        self.assertEqual(remaining_context('iPhone 15 Pro 512GB, prefer blue','iPhone 15 Pro'),'prefer blue')

    def test_compact_typing_does_not_require_spaces_between_model_and_specs(self):
        self.assertEqual(self.rows('iphone15pro512g')['storage_gb']['target'],512)
        rows=self.rows('MacBook16GBRAM512GBSSD')
        self.assertEqual(rows['memory_gb']['target'],16)
        self.assertEqual(rows['storage_gb']['target'],512)
        self.assertEqual(scope({'search_query':'iphone15pro512g','requirements':[]},{'title':'iPhone 15 Pro 512GB'})['status'],'MATCH')

    def test_common_limit_abbreviations_do_not_match_inside_model_names(self):
        self.assertEqual(self.rows('iPhone BH min 90%')['battery_health_pct']['operator'],'gte')
        self.assertEqual(self.rows('camera shutter count max 20k')['shutter_count']['operator'],'lte')
        self.assertEqual(self.rows('iPhone 15 Pro Max 512GB')['storage_gb']['operator'],'eq')


class GeneralSpecificationWorkspaceTests(unittest.TestCase):
    setUp=fixtures.ShoppingApiTests.setUp
    tearDown=fixtures.ShoppingApiTests.tearDown

    def call(self,method,path,body=None):
        response=self.client.request(method,path,json=body)
        response.raise_for_status()
        result=response.json()
        if path=='/v1/me':result.update(discovery_first=True,marketplace_configured=True)
        return result

    def test_one_click_model_selection_starts_search_and_shows_limit(self):
        file=Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=self.call), patch.dict('os.environ',{'IBB_GOAL_MAX_ACTIVE':'1'}):
            app=AppTest.from_file(str(file),default_timeout=10)
            app.session_state['goal_access_token']='test-only'
            app.run()
            next(w for w in app.text_area if w.label=='What do you want to buy, and what matters?').set_value('sony a7c2').run()
            next(w for w in app.checkbox if w.label=='Help me choose a model').check().run()
            next(w for w in app.button if w.label=='Start search').click().run()
            self.assertFalse(app.exception)
            self.assertIn('goal_id',app.query_params)
            self.assertEqual(len(self.call('GET','/v1/goals')),1)
            next(w for w in app.text_area if w.label=='What do you want to buy, and what matters?').set_value('Nikon Z6 II').run()
            next(w for w in app.button if w.label=='Start search').click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any('active search limit' in w.value for w in app.warning))
            self.assertEqual(len(self.call('GET','/v1/goals')),1)

    def test_real_create_form_supports_each_category_and_all_confirmed_fields(self):
        file=Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=self.call):
            for text,attributes in [('MacBook Air M2 16G RAM 1T SSD',{'memory_gb','storage_gb','cpu_model'}),
                    ('Laptop 16GB RAM 512GB SSD 8GB VRAM',{'memory_gb','storage_gb','video_memory_gb'}),
                    ('Sony A7C II shutter count under 20k Sony E mount lens included',{'shutter_count','lens_mount','lens_included'}),
                    ('iPhone 15 Pro 512G battery health 90 percent factory unlocked',{'storage_gb','battery_health_pct','carrier_unlocked'})]:
                app=AppTest.from_file(str(file),default_timeout=10)
                app.session_state['goal_access_token']='test-only'
                app.run()
                next(w for w in app.text_area if w.label=='What do you want to buy, and what matters?').set_value(text).run()
                self.assertFalse(app.exception)
                next(w for w in app.button if w.label=='Start search').click().run()
                self.assertFalse(app.exception)
                self.assertIn('goal_id',app.query_params,(text,[e.value for e in app.error]))
                identity=app.query_params['goal_id']
                saved=self.call('GET','/v1/goals/'+(identity[0] if isinstance(identity,list) else identity))
                self.assertTrue(attributes<={r['attribute'] for r in saved['requirements']})
                self.call('POST','/v1/goals/'+saved['goal_id']+'/actions',
                    {'event_id':'finish-'+saved['goal_id'],'expected_revision':saved['revision'],'action':'cancel'})

    def test_disabling_a_request_condition_does_not_reappear_after_commit_or_edit(self):
        draft=self.call('POST','/v1/input/preview',{'request':'A phone with battery health at least 90%','search_query':'used phone',
            'category':'phone','conditions':[]})
        self.assertTrue(draft['ready'],draft['clarifications'])
        result=self.call('POST','/v1/input/commit',{'draft_id':draft['draft_id'],'event_id':'removed-battery'})
        saved=self.call('GET','/v1/goals/'+result['goal_id'])
        self.assertFalse(any(r['attribute']=='battery_health_pct' for r in saved['requirements']))
        self.assertFalse(any(r['attribute']=='battery_health_pct' for r in parse_explicit(saved['request'])))

    def test_equivalent_specification_does_not_cancel_work_or_reset_requirements(self):
        created=self.call('POST','/v1/goals',{'event_id':'same','request':'iPhone 15 Pro 512GB','search_query':'iPhone 15 Pro 512GB',
            'category':'phone','conditions_confirmed':True,'requirements':[{'requirement_id':'storage','attribute':'storage_gb','operator':'eq','target':512,'evidence_kind':'seller_statement'}]})
        with self.worker.repo.store.connect() as db:
            jobs=[tuple(r) for r in db.execute('SELECT id,status FROM purchase_goal_jobs WHERE goal_id=?',(created['goal_id'],))]
        result=self.call('PUT','/v1/goals/'+created['goal_id']+'/specification',{'event_id':'format','expected_revision':created['revision'],
            'search_query':'IPHONE 15 PRO 512g','category':'phone','conditions':created['requirements']})
        self.assertEqual(result['requirements_revision'],created['requirements_revision'])
        with self.worker.repo.store.connect() as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT id,status FROM purchase_goal_jobs WHERE goal_id=?',(created['goal_id'],))],jobs)

    def test_ambiguous_product_edit_is_rejected_before_saved_work_changes(self):
        created=fixtures.ShoppingApiTests.create(self)
        old=self.call('GET','/v1/goals/'+created)
        response=self.client.put('/v1/goals/'+created+'/specification',json={'event_id':'uncertain','expected_revision':old['revision'],
            'search_query':'phone 128GB or 512GB','category':'phone','conditions':[]})
        self.assertEqual(response.status_code,422)
        self.assertEqual(self.call('GET','/v1/goals/'+created)['requirements_revision'],old['requirements_revision'])

    def test_poll_does_not_interrupt_open_condition_editor(self):
        source="""import streamlit as st
from inspectbeforebuy_app import goal_refresh
st.session_state['goal_editing_conditions']=True
goal_refresh.poll('editing-goal')
"""
        with patch('inspectbeforebuy_app.goal_client.call') as request:
            app=AppTest.from_string(source).run()
            self.assertFalse(app.exception)
            request.assert_not_called()

    def test_saved_conditions_replace_the_workspace_cache_immediately(self):
        created=self.call('POST','/v1/goals',{'event_id':'cache','request':'iPhone 15 Pro 512GB','search_query':'iPhone 15 Pro 512GB',
            'category':'phone','conditions_confirmed':True,'requirements':[{'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':'observation'},
                {'requirement_id':'storage','attribute':'storage_gb','operator':'eq','target':512,'evidence_kind':'seller_statement'}]})
        file=Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
        source=file.read_text().rsplit('\npage()',1)[0]+'\ngoal=call("GET","/v1/goals/'+created['goal_id']+'")\ngoal_refresh.remember(goal)\nedit_conditions(goal)'
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=self.call):
            app=AppTest.from_string(source,default_timeout=10)
            app.session_state['goal_condition_schema']=self.call('GET','/v1/me')['condition_schema']
            app.run()
            next(w for w in app.number_input if w.label=='Battery health value (%)').set_value(95).run()
            next(w for w in app.button if w.label=='Save conditions').click().run()
            self.assertFalse(app.exception)
            cached=app.session_state['goal_workspace_cache']['goal']
            self.assertEqual(next(r['target'] for r in cached['requirements'] if r['attribute']=='battery_health_pct'),95)

    def test_switching_accounts_remounts_drafts_and_personal_form_fields(self):
        import streamlit as st
        file=Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
        def account_call(method,path,body=None):
            value=self.call(method,path,body)
            if path=='/v1/me':value['owner_id']=st.session_state['goal_access_token']
            return value
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=account_call):
            app=AppTest.from_file(str(file),default_timeout=10)
            app.session_state['goal_access_token']='owner-a'
            app.run()
            next(w for w in app.text_area if w.label=='What do you want to buy, and what matters?').set_value('Private request for a 512GB phone').run()
            next(w for w in app.text_input if w.label=='Person this is for (optional)').set_value('private-person').run()
            next(w for w in app.text_input if w.label=='US delivery ZIP code (optional)').set_value('12345').run()
            app.button(key='desktop_logout').click().run()
            self.assertNotIn('goal_owner',app.session_state)
            next(w for w in app.text_input if w.label=='Private access token').set_value('owner-b')
            next(w for w in app.button if w.label=='Continue').click().run()
            self.assertFalse(app.exception)
            self.assertEqual(next(w for w in app.text_area if w.label=='What do you want to buy, and what matters?').value,'')
            self.assertEqual(next(w for w in app.text_input if w.label=='Person this is for (optional)').value,'')
            self.assertEqual(next(w for w in app.text_input if w.label=='US delivery ZIP code (optional)').value,'')
            self.assertEqual(app.session_state['goal_owner'],'owner-b')
