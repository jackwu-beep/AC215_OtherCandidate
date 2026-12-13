import copy
import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from inspectbeforebuy_api.ebay import normalize_item
from inspectbeforebuy_api.goal_conditions import parse_explicit, validate_conditions
from inspectbeforebuy_api.goal_listing_assessment import assess_listing, listing_claims, seed_evidence
from inspectbeforebuy_api.goal_scope import scope
from inspectbeforebuy_api.investigator import assess
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_app.goal_board import evidence_rows
from test import test_goal_shopping_controls as fixtures


def candidate(title='Apple iPhone 15 Pro 256GB Silver', aspects=None, description='', variant='0'):
    raw = {'itemId': 'v1|123456789012|' + variant, 'title': title, 'seller': {'username':'fixture'}, 'localizedAspects': aspects or [], 'description': description}
    return {'candidate_id': 'gc_test', 'item_id': raw['itemId'], 'title': title,
        'snapshot': {'sha256': title, 'item': normalize_item(raw), 'raw': raw, 'fetched_at': '2026-11-03T00:00:00Z'}}


def goal():
    return {'goal_id': 'pg_test', 'requirements_revision': 1, 'search_query': 'iPhone 15 Pro', 'recommendations': [],
        'requirements': parse_explicit('iPhone 15 Pro 256GB; battery health at least 90%')}


class ListingAssessmentTests(unittest.TestCase):
    def test_screen_claims_keep_source_quote_and_boolean_without_becoming_observations(self):
        for text, value in (
                ('The current offered phone has no visible screen cracks.', True),
                ('No cracks on the screen.', True), ('Screen is crack-free.', True),
                ('Screen is not cracked.', True), ('屏幕无裂痕。', True), ('屏幕没有可见裂纹。', True),
                ('The screen is cracked.', False), ('Cracks on the screen.', False), ('屏幕有裂痕。', False)):
            with self.subTest(text=text):
                c = candidate(description=text)
                claim = listing_claims(c)['screen_no_visible_cracks']
                self.assertIs(claim['value'], value)
                evidence = next(e for e in seed_evidence(c) if e['attribute'] == 'screen_no_visible_cracks')
                self.assertEqual(evidence['kind'], 'seller_statement')
                self.assertEqual(evidence['subject'], c['item_id'])
                self.assertIn(evidence['text'], text)
                g = goal()
                g['requirements'] = [{'requirement_id': 'screen', 'attribute': 'screen_no_visible_cracks',
                    'operator': 'eq', 'target': True, 'evidence_kind': 'observation'}]
                row = assess_listing(g, c)['requirements'][0]
                self.assertEqual(row['state'], 'NEEDS_UNIT_EVIDENCE' if value else 'LISTED_MISMATCH')

    def test_screen_questions_other_units_and_protectors_do_not_establish_current_screen_condition(self):
        for text in ('Does the screen have no cracks?', 'Screen may be crack-free.',
                'If the screen is crack-free, we will buy it.', 'Example phone has no visible screen cracks.',
                'The other phone has no visible screen cracks.', 'Screen was crack-free.',
                'Crack-free screen protector.', 'No cracks on back glass.', 'No visible scratches on screen.',
                'Photo shows a crack-free screen.', 'We guarantee a crack-free screen.',
                'This is not a crack-free screen.', 'I cannot confirm no visible screen cracks.',
                "I don't claim the screen is crack-free.", 'I do not claim the screen is crack-free.',
                'Every phone has no visible screen cracks.', '不能确认屏幕无裂痕。',
                '另一台手机屏幕无裂痕。', '请确认屏幕无裂痕。'):
            with self.subTest(text=text):
                self.assertNotIn('screen_no_visible_cracks', listing_claims(candidate(description=text)))

    def test_conflicting_screen_disclosures_do_not_seed_a_passing_claim(self):
        c = candidate('Crack-free screen', description='The screen is cracked.')
        self.assertEqual(listing_claims(c)['screen_no_visible_cracks']['state'], 'CONFLICT')
        self.assertNotIn('screen_no_visible_cracks', {e['attribute'] for e in seed_evidence(c)})
        c = candidate(description='Screen is crack-free but there are cracks on the screen.')
        self.assertEqual(listing_claims(c)['screen_no_visible_cracks']['state'], 'CONFLICT')

    def test_natural_battery_disclosures_are_read_without_confusing_ranges_or_guarantees(self):
        from inspectbeforebuy_api.goal_review import explicit_battery,exclusion
        for title,description,value in (
            ('iPhone 15 Pro 256GB 89% Battery Health','',89),
            ('iPhone 15 Pro 256GB','Battery health is 89%. Charger is not included.',89),
            ('iPhone 15 Pro 256GB','99% Battery health. A few minor nicks.',99),
            ('iPhone 15 Pro 256GB','Battery Health Level: 79%',79)):
            c=candidate(title,description=description)
            self.assertEqual(explicit_battery(c)[0],value)
            self.assertEqual(listing_claims(c)['battery_health_pct']['value'],value)
            self.assertEqual(bool(exclusion(goal(),c)),value<90)
        for title in ('iPhone 15 Pro 256GB 80% to 89% Battery Health','iPhone 15 Pro 256GB 80%+ Battery Health'):
            self.assertIsNone(explicit_battery(candidate(title))[0])

    def test_capacity_from_title_is_usable_but_battery_proof_is_not_invented(self):
        c = candidate()
        assessment = assess_listing(goal(), c)
        rows = {r['attribute']: r for r in assessment['requirements']}
        self.assertEqual((rows['storage_gb']['value'], rows['storage_gb']['state']), (256, 'LISTED_MATCH'))
        self.assertEqual(rows['battery_health_pct']['state'], 'NOT_DISCLOSED')
        self.assertEqual(seed_evidence(c)[0]['kind'], 'seller_statement')
        c['listing_assessment'] = assessment
        displayed = {r['Check'].split(' ')[0]: r for r in evidence_rows(goal(), c, {})}
        self.assertEqual(displayed['Storage']['Found'], '256 GB')
        self.assertEqual(displayed['Storage']['Status'], 'Matches listing')
        self.assertIn('eBay title', displayed['Storage']['Source'])
        self.assertEqual(displayed['Battery']['Status'], 'Not disclosed')

    def test_conflicting_or_unselected_variants_do_not_become_known_capacity(self):
        aspects = [{'name': 'Storage Capacity', 'value': '256 GB'}]
        for title in ('iPhone 15 Pro 128GB', 'iPhone 15 Pro 128/256/512GB'):
            c = candidate(title, aspects)
            self.assertEqual(listing_claims(c)['storage_gb']['state'], 'CONFLICT')
            self.assertNotIn('storage_gb', {e['attribute'] for e in seed_evidence(c)})
            self.assertEqual(scope(goal(), c)['status'], 'UNCERTAIN')
        c = candidate('iPhone 15 Pro 128/256/512GB', aspects, variant='558053118091')
        self.assertEqual(listing_claims(c)['storage_gb']['value'], 256)
        self.assertEqual(scope(goal(), c)['status'], 'MATCH')
        c = candidate('iPhone 15 Pro 128GB 256GB 512GB', [{'name':'STORAGE','value':'512GB'},
            {'name':'Storage Capacity','value':'128GB / 256GB / 512GB / 1TB'}], variant='526086758910')
        self.assertEqual(listing_claims(c)['storage_gb']['value'], 512)
        self.assertEqual(scope(goal(), c)['status'], 'MISMATCH')

    def test_physical_claims_and_store_floors_do_not_become_observations(self):
        for text in ('Battery is excellent', 'We guarantee battery health at least 85%', 'Battery health: 85-100%',
                'Example battery health: 93%', 'Other unit battery health: 93%', 'Battery health: 93% or 87%'):
            with self.subTest(text=text):
                self.assertNotIn('battery_health_pct', listing_claims(candidate(description=text)))
        c = candidate(description='Battery health: 93%\nMinor scratches on frame\nScreen replaced')
        claims = listing_claims(c)
        self.assertEqual(claims['battery_health_pct']['value'], 93)
        self.assertIn('cosmetic_condition', claims)
        self.assertIn('repair_disclosure', claims)
        self.assertEqual(next(r for r in assess_listing(goal(), c)['requirements'] if r['attribute']=='battery_health_pct')['state'], 'NEEDS_UNIT_EVIDENCE')
        self.assertEqual(next(e for e in seed_evidence(c) if e['attribute']=='battery_health_pct')['kind'], 'seller_statement')

    def test_ram_and_ssd_are_separate_and_operator_boundaries_are_preserved(self):
        c = candidate('ThinkPad T14 16GB RAM 512GB SSD')
        claims = listing_claims(c)
        self.assertEqual(claims['memory_gb']['value'], 16)
        self.assertEqual(claims['storage_gb']['value'], 512)
        g = goal()
        g['requirements'] = parse_explicit('RAM > 16GB; storage at least 512GB')
        rows = {r['attribute']: r for r in assess_listing(g, c)['requirements']}
        self.assertEqual(rows['memory_gb']['state'], 'LISTED_MISMATCH')
        self.assertEqual(rows['storage_gb']['state'], 'LISTED_MATCH')

    def test_explicit_stronger_proof_is_preserved(self):
        default = parse_explicit('iPhone 256GB; battery health 90%')
        explicit = parse_explicit('iPhone 256GB storage screenshot required; battery health 90%')
        self.assertEqual(next(r for r in default if r['attribute']=='storage_gb')['evidence_kind'], 'seller_statement')
        self.assertEqual(next(r for r in explicit if r['attribute']=='storage_gb')['evidence_kind'], 'observation')
        self.assertEqual(next(r for r in default if r['attribute']=='battery_health_pct')['evidence_kind'], 'observation')


class AutomaticInvestigationTests(unittest.TestCase):
    setUp = fixtures.ShoppingApiTests.setUp
    tearDown = fixtures.ShoppingApiTests.tearDown
    drain = fixtures.ShoppingApiTests.drain
    view = fixtures.ShoppingApiTests.view

    def test_all_matching_candidates_are_read_and_investigated_without_clicking(self):
        class OveraskingModel(StagingModel):
            def complete(self, messages):
                response = super().complete(messages)
                body = copy.deepcopy(response.data)
                if body['disposition']=='WAIT':
                    self.proposals=getattr(self,'proposals',0)+1
                    body['actions'] = [{'tool':'prepare_seller_question','params':{
                        'check_attributes':['storage_gb','battery_health_pct'] if self.proposals%2 else ['battery_health_pct'],
                        'question':'Please confirm 256GB storage and battery health at least 90% with a current screenshot'}}]
                return replace(response, data=body)
        self.worker.planner_model = OveraskingModel()
        sample = next(iter(self.market.items.values()))
        self.market.items = {}
        for i in range(5):
            identity = 'v1|' + str(123456789010+i) + '|0'
            snapshot = copy.deepcopy(sample)
            snapshot['raw'].update(itemId=identity, title='iPhone 15 Pro 256GB ' + str(i), localizedAspects=[{'name':'Storage Capacity','value':'256 GB'}])
            snapshot['item'] = normalize_item(snapshot['raw'])
            self.market.items[identity] = snapshot
        g = goal()
        response = self.client.post('/v1/goals', json={'event_id':'automatic', 'request':'iPhone 15 Pro 256GB battery health 90%',
            'search_query':g['search_query'], 'category':'phone', 'conditions_confirmed':True, 'requirements':g['requirements']})
        self.assertEqual(response.status_code, 201, response.text)
        identity = response.json()['goal_id']
        self.drain()
        view = self.view(identity)
        self.assertEqual(len(view['candidates']), 5)
        for c in view['candidates']:
            self.assertTrue(c.get('snapshot'))
            self.assertTrue(c.get('case_id'))
            record = self.service.detail('alice', identity, c['candidate_id'])['investigation']
            findings = {r['attribute']:r for r in assess(record)['findings']}
            self.assertEqual(findings['storage_gb']['requirement_status'], 'MET')
            self.assertEqual(findings['battery_health_pct']['requirement_status'], 'UNKNOWN')
            self.assertTrue(record['pending_tasks'])
            self.assertFalse(any(record['checks'][i]['attribute']=='storage_gb' for t in record['pending_tasks'] if t['status']=='PENDING' for i in t['check_ids']))
            self.assertFalse(any('storage' in t['text'].lower() for t in record['pending_tasks'] if t['status']=='PENDING'))
        self.assertEqual(view['recommendations'], [])
        before = len(self.worker.repo.requests('alice', identity))
        self.drain()
        self.assertEqual(len(self.worker.repo.requests('alice', identity)), before)
        c = view['candidates'][0]
        saved = self.client.post('/v1/goals/'+identity+'/candidates/'+c['candidate_id']+'/evidence', json={
            'event_id':'battery-proof','expected_revision':view['revision'], 'evidence':[{'evidence_id':'current-battery',
                'attribute':'battery_health_pct','value':93,'kind':'observation','text':'The exact offered unit Battery Health screen shows 93%.',
                'subject':c['item_id'],'time':'current','certainty':'asserted'}]})
        self.assertEqual(saved.status_code,200,saved.text)
        self.drain()
        self.assertEqual(self.view(identity)['recommendations'],[c['candidate_id']])

    def test_raw_api_explicit_observation_requirement_is_not_relaxed(self):
        g = goal()
        row = next(r for r in g['requirements'] if r['attribute']=='storage_gb')
        row['evidence_kind'] = 'observation'
        response = self.client.post('/v1/goals', json={'event_id':'explicit', 'request':'storage screenshot required',
            'category':'phone','requirements':[row]})
        identity = response.json()['goal_id']
        self.drain()
        self.assertEqual(self.view(identity)['requirements'][0]['evidence_kind'], 'observation')

    def test_actual_details_button_opens_fact_table_and_seller_draft(self):
        from streamlit.testing.v1 import AppTest
        for snapshot in self.market.items.values():
            snapshot['raw'].update(title='iPhone 15 Pro 256GB',localizedAspects=[{'name':'Storage Capacity','value':'256 GB'}])
            snapshot['item']=normalize_item(snapshot['raw'])
        identity=self.client.post('/v1/goals',json={'event_id':'ui','request':'iPhone 15 Pro 256GB battery 90%',
            'search_query':'iPhone 15 Pro','category':'phone','conditions_confirmed':True,'requirements':goal()['requirements']}).json()['goal_id']
        self.drain()
        def call(method,path,body=None):
            response=self.client.request(method,path,json=body)
            response.raise_for_status()
            return response.json()
        file=Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=call):
            app=AppTest.from_file(str(file),default_timeout=15)
            app.session_state['goal_access_token']='1'
            app.query_params['goal_id']=identity
            app.run()
            self.assertFalse(app.exception)
            next(b for b in app.button if b.label=='Review investigation').click().run()
            self.assertFalse(app.exception)
            tables=[d.value for d in app.dataframe]
            self.assertTrue(any('Found' in t.columns and '256 GB' in t['Found'].tolist() for t in tables))
            self.assertTrue(any('90' in c.value for c in app.code))

    def test_wait_without_model_action_still_provides_a_required_evidence_path(self):
        class NoQuestionModel(StagingModel):
            def complete(self,messages):
                response=super().complete(messages)
                return replace(response,data={**response.data,'actions':[]})
        self.worker.planner_model=NoQuestionModel()
        response=self.client.post('/v1/goals',json={'event_id':'missing-action','request':'A phone battery health at least 90%',
            'category':'phone','requirements':[r for r in goal()['requirements'] if r['attribute']=='battery_health_pct']})
        identity=response.json()['goal_id']
        self.drain()
        for c in self.view(identity)['candidates']:
            r=self.service.detail('alice',identity,c['candidate_id'])['investigation']
            self.assertTrue(r['pending_tasks'])
            self.assertTrue(any('90' in t['text'] for t in r['pending_tasks']))
            self.assertFalse(any('storage' in t['text'].lower() for t in r['pending_tasks']))
        before=len(self.worker.repo.requests('alice',identity))
        self.drain()
        self.assertEqual(len(self.worker.repo.requests('alice',identity)),before)
