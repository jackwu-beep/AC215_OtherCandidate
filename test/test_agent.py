import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/api/src'))
from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.planner import extract, validate_claim


from test.agent_helpers import payload, picture


class PlannerTests(unittest.TestCase):
    def test_vision_capability_tracks_real_readiness(self):
        with patch('inspectbeforebuy_api.main.httpx.AsyncClient') as factory:
            upstream = factory.return_value.__aenter__.return_value
            for code, ready in ((503, False), (200, True)):
                upstream.get = AsyncMock(return_value=httpx.Response(code, json={'model_ready': ready}))
                self.assertEqual(self.client.get('/capabilities').json()['vision_model'], ready)

    def test_vision_proxy_preserves_failure_and_image_scope(self):
        with patch('inspectbeforebuy_api.main.httpx.AsyncClient') as factory:
            upstream = factory.return_value.__aenter__.return_value
            upstream.post = AsyncMock(return_value=httpx.Response(503, json={'detail': 'checkpoint unavailable'}))
            self.assertEqual(self.client.post('/vision/predict', json={'data_base64': 'YQ=='}).status_code, 503)
            upstream.post = AsyncMock(return_value=httpx.Response(200, json={'finding': 'no_crack', 'scope': 'image',
                'independent_device_verification': False}))
            result = self.client.post('/vision/predict', json={'data_base64': 'YQ=='}).json()
            self.assertEqual(result['scope'], 'image')
            self.assertFalse(result['independent_device_verification'])

    def test_configured_paths_do_not_evaluate_repo_parents_in_container_layout(self):
        import inspectbeforebuy_api.main as api
        with tempfile.TemporaryDirectory(dir=ROOT/'test/output') as directory:
            with patch.dict(os.environ,{'TRACKING_ROOT':directory}), patch.object(api,'__file__','/app/src/inspectbeforebuy_api/main.py'):
                self.assertEqual(api.create_app().state.store.root,Path(directory))
        namespace={'__file__':'/app/src/inspectbeforebuy_api/planner.py',
                   '__name__':'inspectbeforebuy_api.planner', '__package__':'inspectbeforebuy_api'}
        with patch.dict(os.environ,{'FIELD_REGISTRY_PATH':str(ROOT/'config/field_registry_v1.json')}):
            source=(ROOT/'services/api/src/inspectbeforebuy_api/planner.py').read_text()
            exec(compile(source,namespace['__file__'],'exec'),namespace)
        self.assertEqual(namespace['REGISTRY']['version'],'field_registry_v1')

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir=ROOT / 'test/output')
        self.app = create_app(Path(self.directory.name), 'http://127.0.0.1:9')
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close();self.directory.cleanup()

    def create(self, body):
        response = self.client.post('/trackers', json=body)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def send(self, record, event='sent1'):
        req = record['requests'][-1]
        body = {'event_id': event, 'expected_revision': record['revision'], 'request_id': req['request_id'], 'mode': 'simulation', 'confirmation': True}
        response = self.client.post(f"/trackers/{record['tracker_id']}/sent", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json(), body

    def reply(self, record, message='', images=None, event='reply1', **extras):
        req = next(r for r in reversed(record['requests']) if r['status'] in ('AWAITING_REPLY','NO_REPLY'))
        body = {'event_id': event, 'expected_revision': record['revision'], 'request_id': req['request_id'], 'message': message, 'images': images or [], **extras}
        response = self.client.post(f"/trackers/{record['tracker_id']}/reply", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json(), body

    def test_zero_minimum_cannot_change_eligibility_and_is_not_asked(self):
        record=self.create(payload(goals={'minimum_battery':0.0}))
        self.assertFalse(record['analysis']['selected'])

    def test_quoted_percentage_must_match_normalized_claim_value(self):
        with self.assertRaises(ValueError):
            validate_claim({'field':'battery_capacity_pct','value':92,'quote':'Battery health 87%','start':0,'end':18},'Battery health 87%')

    def test_92_is_not_conflict_and_buyer_evidence_policy_controls_question(self):
        declared = self.create(payload('Battery health 92%', goals={'minimum_battery':90.0,'evidence':'seller_statement'}))
        self.assertEqual(declared['status'], 'REVIEW_READY')
        self.assertEqual(declared['analysis']['findings'][0]['requirement_status'], 'MET')
        self.assertFalse(declared['analysis']['selected'])
        support = self.create(payload('Battery health 92%'))
        self.assertEqual(support['analysis']['gaps'][0]['gap_type'],'MISSING_SUPPORT')
        self.assertNotEqual(support['analysis']['findings'][0]['evidence_status'],'CONFLICTING')

    def test_capacity_disagreement_on_same_side_of_threshold_does_not_trigger_an_ask(self):
        record=self.create(payload('Battery health 92%; Battery health 93%',goals={'minimum_battery':90.0,'evidence':'seller_statement'}))
        finding=record['analysis']['findings'][0]
        self.assertEqual(finding['requirement_status'],'MET')
        self.assertEqual(finding['evidence_status'],'CONFLICTING')
        self.assertFalse(finding['material_conflict'])
        self.assertFalse(record['analysis']['selected'])

    def test_all_disclosed_capacities_below_threshold_stop_despite_numeric_disagreement(self):
        record=self.create(payload('Battery health 82%; Battery health 83%'))
        self.assertEqual(record['status'],'DECLARED_UNSUITABLE')
        self.assertFalse(record['analysis']['selected'])

    def test_image_below_threshold_stops_other_outreach_at_image_scope(self):
        record=self.create(payload(goals={'minimum_battery':90.0,'carrier_unlocked':True},images=[picture('Maximum Capacity 87%')]))
        self.assertEqual(record['status'],'REQUIREMENT_UNMET')
        self.assertFalse(record['analysis']['selected'])
        self.assertFalse(record['analysis']['all_device_facts_independently_verified'])

    def test_known_sample_is_not_repeatedly_asked_whether_it_is_a_sample(self):
        record=self.create(payload(images=[picture('Maximum Capacity 92%',association='sample')]))
        self.assertEqual(record['analysis']['gaps'][0]['gap_type'],'MISSING_VALUE')
        self.assertEqual(record['analysis']['selected'][0]['requested_artifact'],'battery_settings')

    def test_llm_semantic_validator_rejects_negation_and_charge_percentage(self):
        for text,field,value in [('not fully working','fully_working',True),
                                 ('Battery health 87%; current charge 92%','battery_capacity_pct',92)]:
            with self.assertRaises(ValueError):
                validate_claim({'field':field,'value':value,'quote':text,'start':0,'end':len(text)},text)

    def test_missing_value_generates_relevant_feasible_request(self):
        record=self.create(payload())
        self.assertEqual([q['field'] for q in record['analysis']['selected']],['battery_capacity_pct'])
        self.assertEqual(record['analysis']['selected'][0]['capability'],'available')
        self.assertEqual(record['analysis']['selected'][0]['requested_artifact'],'battery_settings')

    def test_declared_hard_failure_stops_outreach_without_false_verification(self):
        record=self.create(payload('Battery health 82%'))
        self.assertEqual(record['status'],'DECLARED_UNSUITABLE')
        self.assertFalse(record['analysis']['selected'])
        self.assertEqual(record['analysis']['findings'][0]['requirement_status'],'UNKNOWN')

    def test_no_goal_means_no_generic_checklist(self):
        record=self.create(payload(goals={}))
        self.assertFalse(record['analysis']['selected'])
        self.assertEqual(record['status'],'REVIEW_READY')

    def test_batch_request_is_guarantee_not_unselected_device_photo(self):
        record=self.create(payload(context={'inventory':'batch','access':'unavailable'}))
        q=record['analysis']['selected'][0]
        self.assertEqual(q['scope'],'dispatch_guarantee')
        self.assertIsNone(q['requested_artifact'])
        self.assertIn('guarantee',q['question'])

    def test_known_unavailable_and_sealed_paths_not_requested(self):
        for context in ({'access':'unavailable'},{'sealed':True},{'power':'unavailable'}):
            record=self.create(payload(context=context))
            self.assertFalse(record['analysis']['selected'])
            self.assertEqual(record['status'],'UNRESOLVED')

    def test_cannot_power_on_from_description_disables_settings_request(self):
        record=self.create(payload('Does not power on'))
        self.assertFalse(record['analysis']['selected'])
        self.assertEqual(record['context']['power'],'unavailable')

    def test_question_and_photo_budget_preserves_backlog(self):
        record=self.create(payload(goals={'minimum_battery':90.0,'carrier_unlocked':True,'account_unlocked':True,'fully_working':True,'no_cracks':True,'parts':'OEM'}))
        self.assertLessEqual(len(record['analysis']['selected']),3)
        self.assertLessEqual(sum(bool(q['requested_artifact']) for q in record['analysis']['selected']),2)
        self.assertTrue(any(q['suppression_reason']=='message budget; unresolved backlog' for q in record['analysis']['suppressed']))

    def test_negated_oem_and_partial_component_claim_cannot_verify_all_parts(self):
        rows,_,_=extract('aftermarket battery; non-OEM screen','source')
        self.assertTrue(all(c['value']=='aftermarket' for c in rows if c['field']=='parts_origin'))
        record=self.create(payload('Genuine battery',goals={'parts':'OEM','evidence':'seller_statement'}))
        self.assertEqual(record['analysis']['findings'][0]['requirement_status'],'UNKNOWN')

    def test_invalid_claim_and_spans_rejected(self):
        rows,_,errors=extract('Battery health 150%','source')
        self.assertFalse(rows);self.assertTrue(errors)
        with self.assertRaises(ValueError):
            validate_claim({'field':'battery_capacity_pct','value':92,'quote':'92','start':0,'end':2},'87')

    def test_missing_llm_key_is_explicit_not_fabricated_llm_execution(self):
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':''}):
            record=self.create(payload('Battery health 92%',use_llm=True))
        self.assertEqual(record['extraction_mode'],'rules')
        self.assertTrue(any('key missing' in e for e in record['errors']))

    def test_sent_idempotence_and_event_reuse_guard(self):
        record=self.create(payload());sent,body=self.send(record)
        response=self.client.post(f"/trackers/{record['tracker_id']}/sent",json=body)
        self.assertEqual(response.json()['revision'],sent['revision'])
        body['confirmation']=False
        self.assertEqual(self.client.post(f"/trackers/{record['tracker_id']}/sent",json=body).status_code,409)

    def test_manual_send_requires_confirmation_and_cannot_simulate_real_listing(self):
        record=self.create(payload(is_simulated=False));q=record['requests'][-1]
        body={'event_id':'event','expected_revision':1,'request_id':q['request_id'],'mode':'simulation','confirmation':True}
        self.assertEqual(self.client.post(f"/trackers/{record['tracker_id']}/sent",json=body).status_code,422)
        body.update(mode='manual',confirmation=False)
        self.assertEqual(self.client.post(f"/trackers/{record['tracker_id']}/sent",json=body).status_code,422)

    def test_reply_cannot_cross_tracker_request(self):
        a,_=self.send(self.create(payload()));b,_=self.send(self.create(payload(listing_id='other',seller='other')))
        body={'event_id':'cross','expected_revision':b['revision'],'request_id':a['requests'][-1]['request_id'],'message':'Battery health 92%'}
        self.assertEqual(self.client.post(f"/trackers/{b['tracker_id']}/reply",json=body).status_code,422)

    def test_ocr_reply_updates_requirement_with_bbox_and_scope(self):
        record,_=self.send(self.create(payload()))
        result,body=self.reply(record,images=[picture('Battery Health\nMaximum Capacity 92%')])
        self.assertEqual(result['status'],'REVIEW_READY')
        finding=result['analysis']['findings'][0]
        self.assertEqual(finding['observed_value'],92)
        self.assertEqual(finding['requirement_status'],'MET')
        self.assertEqual(finding['device_verification'],'not_independently_verified')
        self.assertIn('bbox',result['observations'][0])
        self.assertEqual(result['observations'][0]['scope'],'image')
        again=self.client.post(f"/trackers/{record['tracker_id']}/reply",json=body).json()
        self.assertEqual(again['revision'],result['revision'])
        self.assertEqual(len(again['observations']),1)
        self.assertEqual(result['snapshot']['description'],'')

    def test_charging_percentage_is_not_health(self):
        record,_=self.send(self.create(payload()))
        result,_=self.reply(record,images=[picture('Battery 92%\nCharging')])
        self.assertFalse(result['observations'])
        self.assertEqual(result['analysis']['findings'][0]['requirement_status'],'UNKNOWN')

    def test_unknown_and_sample_images_do_not_meet_requirement(self):
        for relation in ('unknown','sample'):
            record,_=self.send(self.create(payload()))
            result,_=self.reply(record,images=[picture('Maximum Capacity 92%',relation)])
            self.assertEqual(result['analysis']['findings'][0]['requirement_status'],'UNKNOWN')
            self.assertEqual(result['analysis']['gaps'][0]['gap_type'],'AMBIGUOUS_UNIT' if relation == 'unknown' else 'MISSING_VALUE')

    def test_conflict_is_preserved_instead_of_overwriting_92_with_87(self):
        record,_=self.send(self.create(payload('Battery health 92%')))
        result,_=self.reply(record,images=[picture('Maximum Capacity 87%')])
        self.assertEqual(result['analysis']['findings'][0]['evidence_status'],'CONFLICTING')
        self.assertEqual(result['claims'][0]['value'],92)
        self.assertEqual(result['observations'][0]['value'],87)
        self.assertTrue(result['last_change'])

    def test_existing_image_used_before_requesting_duplicate_photo(self):
        record=self.create(payload(images=[picture('Maximum Capacity 92%')]))
        self.assertEqual(record['status'],'REVIEW_READY')
        self.assertFalse(record['analysis']['selected'])

    def test_seller_can_confirm_existing_unlinked_image_without_duplicate_evidence(self):
        record=self.create(payload(images=[picture('Maximum Capacity 92%','unknown')]))
        record,_=self.send(record)
        result,_=self.reply(record,'This is the offered phone.',associated_image_ids=[record['images'][0]['image_id']])
        self.assertEqual(result['status'],'REVIEW_READY')
        self.assertEqual(len(result['observations']),1)

    def test_decline_and_vague_reply_do_not_create_truth(self):
        record,_=self.send(self.create(payload()))
        result,_=self.reply(record,'Works perfectly, cannot provide a battery photo.',declined_fields=['battery_capacity_pct'])
        self.assertEqual(result['status'],'UNRESOLVED')
        self.assertEqual(result['analysis']['findings'][0]['requirement_status'],'UNKNOWN')
        self.assertFalse(result['analysis']['selected'])

    def test_variant_change_invalidates_evidence_and_stale_draft(self):
        record=self.create(payload('Battery health 92%',images=[picture('Maximum Capacity 92%')]))
        original=record['snapshot']
        result=self.client.post(f"/trackers/{record['tracker_id']}/update",json={'event_id':'variant','expected_revision':1,'variant':'different unit'}).json()
        self.assertFalse(result['claims']);self.assertFalse(result['observations'])
        self.assertEqual(result['snapshot'],original)
        self.assertEqual(self.client.get(f"/trackers/{record['tracker_id']}/history").json()[0]['observations'][0]['value'],92)

    def test_sold_and_revision_race_reject_stale_actions(self):
        record=self.create(payload())
        body={'event_id':'sold','expected_revision':1,'status':'sold'}
        result=self.client.post(f"/trackers/{record['tracker_id']}/update",json=body).json()
        self.assertEqual(result['status'],'LISTING_UNAVAILABLE')
        stale={'event_id':'old','expected_revision':1,'request_id':record['requests'][-1]['request_id'],'mode':'simulation','confirmation':True}
        self.assertEqual(self.client.post(f"/trackers/{record['tracker_id']}/sent",json=stale).status_code,409)
        stale['expected_revision']=result['revision']
        self.assertEqual(self.client.post(f"/trackers/{record['tracker_id']}/sent",json=stale).status_code,422)

    def test_no_reply_deadline_and_only_one_followup(self):
        class OldClock(datetime):
            @classmethod
            def now(cls, tz=None):return datetime.now(timezone.utc)-timedelta(days=3)
        record=self.create(payload())
        with patch('inspectbeforebuy_api.tracking.datetime',OldClock):record,_=self.send(record)
        record=self.client.get('/trackers').json()[0]
        self.assertEqual(record['status'],'NO_REPLY')
        result=self.client.post(f"/trackers/{record['tracker_id']}/follow-up",json={'event_id':'follow','expected_revision':record['revision']}).json()
        with patch('inspectbeforebuy_api.tracking.datetime',OldClock):result,_=self.send(result,'sent2')
        result=self.client.get('/trackers').json()[0]
        result=self.client.post(f"/trackers/{record['tracker_id']}/follow-up",json={'event_id':'follow2','expected_revision':result['revision']}).json()
        self.assertEqual(result['status'],'UNRESOLVED')
        self.assertEqual(sum(bool(q['sent_at']) for q in result['requests']),2)

    def test_persistence_restart_and_multiple_sellers(self):
        a,_=self.send(self.create(payload()))
        b=self.create(payload(listing_id='two',seller='other'))
        with TestClient(create_app(Path(self.directory.name),'http://127.0.0.1:9')) as restarted:
            rows=restarted.get('/trackers').json()
            self.assertEqual(len(rows),2)
            self.assertEqual(restarted.get(f"/trackers/{a['tracker_id']}").json()['status'],'AWAITING_REPLY')
            self.assertEqual(restarted.get(f"/trackers/{b['tracker_id']}").json()['status'],'DRAFT_READY')

    def test_human_review_does_not_pretend_trained_vision(self):
        record=self.create(payload(goals={'no_cracks':True},images=[picture('A phone exterior',view='exterior')]))
        self.assertEqual(record['analysis']['screen_vision']['status'], 'NO_PREDICTIONS')
        self.assertEqual(record['analysis']['screen_vision']['observations'], [])
        body={'event_id':'review','expected_revision':1,'image_id':record['images'][0]['image_id'],'visible_crack':True}
        result=self.client.post(f"/trackers/{record['tracker_id']}/review-image",json=body).json()
        self.assertEqual(result['analysis']['findings'][0]['requirement_status'],'UNMET')
        self.assertEqual(result['observations'][0]['method'],'buyer_image_review')

    def test_invalid_image_and_blank_reply_rejected(self):
        record,_=self.send(self.create(payload()))
        body={'event_id':'bad','expected_revision':record['revision'],'request_id':record['requests'][-1]['request_id'],'message':''}
        self.assertEqual(self.client.post(f"/trackers/{record['tracker_id']}/reply",json=body).status_code,422)
        body['images']=[{'data_base64':'not-an-image','view':'battery_settings'}]
        self.assertEqual(self.client.post(f"/trackers/{record['tracker_id']}/reply",json=body).status_code,422)


if __name__=='__main__':unittest.main()
