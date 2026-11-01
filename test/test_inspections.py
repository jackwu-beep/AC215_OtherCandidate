"""Inspection lifecycle, supersession, removal races and conservative OCR."""
import base64
import copy
import hashlib
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.inspections import InspectionInput
from inspectbeforebuy_api.ocr import inspect_attachment
from inspectbeforebuy_api.tracking_store import Store
from test.test_ebay import FakeBrowse, connector, URL, ROOT
from test.agent_helpers import payload
from test.original_fixtures import photo4_enabled, read_photo4

ASSETS=ROOT/'services/app/src/inspectbeforebuy_app/demo_assets'


def await_run(client, rid):
    for _ in range(300):
        run=client.get('/inspections/'+rid).json()
        if run['status'] not in ('queued','running'): return run
        time.sleep(.01)
    raise AssertionError('inspection did not terminate')


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.fake=FakeBrowse()
        self.app=create_app(Path(self.directory.name),'http://127.0.0.1:9','http://127.0.0.1:9',connector(self.fake))
        self.client=TestClient(self.app)
        self.service=self.app.state.inspections
        self.store=self.app.state.store

    def tearDown(self):
        self.service.close()
        # A cancelled inspection may still be finishing a cache/SQLite write.
        # Drain its threads before deleting the temporary database directory.
        self.service.coordinator.shutdown(wait=True, cancel_futures=True)
        self.service.workers.shutdown(wait=True, cancel_futures=True)
        self.client.close()
        self.directory.cleanup()

    def preview(self):
        r=self.client.post('/ebay/previews',json={'url':URL});self.assertEqual(r.status_code,201,r.text);return r.json()

    def start(self, **kw):
        r=self.client.post('/inspections',json={'event_id':'test',**kw});self.assertEqual(r.status_code,202,r.text);return r.json()

    def imported(self):
        p=self.preview();run=await_run(self.client,self.start(preview_id=p['preview_id'])['run_id'])
        r=self.client.post('/ebay/imports',json={'preview_id':p['preview_id'],'inspection_id':run['run_id'],'confirmation':True,'goals':{'minimum_battery':90.0}})
        self.assertEqual(r.status_code,201,r.text)
        return p,run,r.json()['tracker']

    def test_saved_preview_refresh_and_auto_settings_reading(self):
        p=self.preview();self.assertEqual(self.client.get('/ebay/previews/'+p['preview_id']).json(),p)
        self.assertNotIn('raw',p)
        run=await_run(self.client,self.start(preview_id=p['preview_id'])['run_id'])
        self.assertEqual(run['status'],'completed',run)
        image=next(i for i in run['images'] if i['view']=='battery_settings')
        self.assertEqual(image['association'],'unknown')
        self.assertEqual(image['findings'][0]['extracted_reading'],92)
        self.assertEqual(image['findings'][0]['evidence_qualification'],'awaiting_association')
        raw=self.client.get(f"/inspections/{run['run_id']}/images/{image['image_id']}").content
        self.assertEqual(hashlib.sha256(raw).hexdigest(),image['sha256'])
        self.assertTrue(image['ocr_attempts'][0]['words'])
        self.assertEqual(Store(self.directory.name).inspection(run['run_id']),run)

    def test_idempotent_submission_and_event_content_conflict(self):
        p=self.preview();a=self.start(preview_id=p['preview_id']);b=self.start(preview_id=p['preview_id'])
        self.assertEqual(a['run_id'],b['run_id'])
        self.assertEqual(self.client.post('/inspections',json={'event_id':'test','preview_id':p['preview_id'],'gallery_start':1}).status_code,409)
        await_run(self.client,a['run_id'])

    def test_photo_metadata_correction_supersedes_without_reply_legacy(self):
        _,_,r=self.imported();old=[o['evidence_id'] for o in r['observations']];digest=r['snapshot_sha256']
        img=r['images'][0]
        metadata={'event_id':'qualify','expected_revision':r['revision'],'image_id':img['image_id'],'view':'battery_settings',
            'association':'seller_asserted_unit','reason':'Seller identifies this exact unit'}
        response=self.client.post(f"/trackers/{r['tracker_id']}/image-metadata",json=metadata)
        self.assertEqual(response.status_code,200,response.text)
        run=await_run(self.client,response.json()['inspection']['run_id']);self.assertEqual(run['status'],'completed',run)
        updated=self.store.get(r['tracker_id'])
        self.assertEqual(updated['analysis']['findings'][0]['requirement_status'],'MET')
        self.assertFalse(updated['replies']);self.assertEqual(updated['snapshot_sha256'],digest)
        self.assertTrue(set(old).issubset({i for row in updated['evidence_retractions'] for i in row['evidence_ids']}))
        self.assertTrue(set(old).isdisjoint({o['evidence_id'] for i in updated['images'] for o in i['observations']}))
        replay=self.client.post(f"/trackers/{r['tracker_id']}/image-metadata",json=metadata)
        self.assertEqual(replay.json()['inspection']['run_id'],run['run_id'])
        metadata.update(event_id='downgrade',expected_revision=updated['revision'],association='sample',reason='This is a sample image')
        response=self.client.post(f"/trackers/{r['tracker_id']}/image-metadata",json=metadata)
        await_run(self.client,response.json()['inspection']['run_id'])
        self.assertEqual(self.store.get(r['tracker_id'])['analysis']['findings'][0]['requirement_status'],'UNKNOWN')

    def test_profile_retractions_match_legacy(self):
        p,run,r=self.imported()
        profile=self.store.create_buyer_profile('test',{'battery':{'importance':'required','target':90.0}})
        self.client.post('/trackers/'+r['tracker_id']+'/buyer-profile',json={'event_id':'profile','expected_revision':1,'profile_id':profile['profile_id'],'profile_revision':1}).raise_for_status()
        r=self.store.get(r['tracker_id'])
        meta={'event_id':'qualify','expected_revision':r['revision'],'image_id':r['images'][0]['image_id'],
              'view':'battery_settings','association':'seller_asserted_unit','reason':'Explicitly associated'}
        response=self.client.post(f"/trackers/{r['tracker_id']}/image-metadata",json=meta)
        await_run(self.client,response.json()['inspection']['run_id'])
        r=self.store.get(r['tracker_id']);self.assertEqual(r['analysis']['findings'][0]['requirement_status'],'MET')
        meta.update(event_id='sample',expected_revision=r['revision'],association='sample')
        response=self.client.post(f"/trackers/{r['tracker_id']}/image-metadata",json=meta)
        await_run(self.client,response.json()['inspection']['run_id'])
        self.assertEqual(self.store.get(r['tracker_id'])['analysis']['findings'][0]['requirement_status'],'UNKNOWN')

    def test_metadata_stale_revision_and_missing_photo_are_rejected(self):
        _,_,r=self.imported()
        body={'event_id':'bad','expected_revision':2,'image_id':r['images'][0]['image_id'],'view':'other','association':'unknown','reason':'test'}
        self.assertEqual(self.client.post('/trackers/'+r['tracker_id']+'/image-metadata',json=body).status_code,409)
        body.update(expected_revision=1,image_id='missing')
        self.assertEqual(self.client.post('/trackers/'+r['tracker_id']+'/image-metadata',json=body).status_code,404)
        self.assertEqual(self.store.get(r['tracker_id'])['revision'],1)

    def test_import_rejects_unrelated_or_unfinished_run(self):
        p=self.preview();other=self.preview();run=self.start(preview_id=p['preview_id'])
        await_run(self.client,run['run_id'])
        response=self.client.post('/ebay/imports',json={'preview_id':other['preview_id'],'inspection_id':run['run_id'],'confirmation':True})
        self.assertEqual(response.status_code,422)
        self.assertFalse(self.store.list())

    def test_removal_cancels_late_worker_and_clean_reimport(self):
        p,first,r=self.imported()
        entered,release=threading.Event(),threading.Event()
        original=self.service.photo
        def blocked(*args):
            entered.set();release.wait(2);return original(*args)
        self.service.photo=blocked
        run=self.start(tracker_id=r['tracker_id'],expected_revision=1)
        self.assertTrue(entered.wait(1))
        self.client.request('DELETE','/trackers/'+r['tracker_id'],json={'expected_revision':1,'confirmation':True}).raise_for_status()
        release.set()
        terminal=await_run(self.client,run['run_id']);self.assertEqual(terminal['status'],'cancelled')
        time.sleep(.1)
        self.assertFalse(self.store.list())
        for suffix in ('','/history'): self.assertEqual(self.client.get('/trackers/'+r['tracker_id']+suffix).status_code,404)
        fresh=self.client.post('/ebay/imports',json={'preview_id':p['preview_id'],'inspection_id':first['run_id'],'confirmation':True}).json()['tracker']
        self.assertNotEqual(fresh['tracker_id'],r['tracker_id'])

    def test_stale_run_never_overwrites_new_revision(self):
        _,_,r=self.imported();run=self.start(tracker_id=r['tracker_id'],expected_revision=99)
        terminal=await_run(self.client,run['run_id']);self.assertEqual(terminal['status'],'stale')
        self.assertEqual(self.store.get(r['tracker_id'])['revision'],1)

    def test_restart_marks_interrupted_and_allows_explicit_retry(self):
        p=self.preview()
        with patch.object(self.service.coordinator,'submit'):
            run=self.start(preview_id=p['preview_id'])
        self.store.interrupt_inspections()
        self.assertEqual(self.store.inspection(run['run_id'])['status'],'interrupted')
        retry=self.start(preview_id=p['preview_id'],event_id='retry')
        self.assertEqual(await_run(self.client,retry['run_id'])['status'],'completed')

    def test_deadline_drops_late_results_and_keeps_partial_results(self):
        self.service.deadline=.1
        original=self.service.photo
        def slow(task,*args):
            if not task[0].endswith('.png'): time.sleep(.2)
            return original(task,*args)
        # Use a completed cached PNG to ensure one partial result before deadline.
        p=self.preview();self.service.deadline=120
        await_run(self.client,self.start(preview_id=p['preview_id'])['run_id'])
        self.service.photo=slow;self.service.deadline=.1
        run=self.start(preview_id=p['preview_id'],event_id='deadline')
        terminal=await_run(self.client,run['run_id'])
        self.assertEqual(terminal['status'],'partial')
        self.assertTrue(any(f['reason_code']=='deadline_exceeded' for f in terminal['failures']))
        self.assertLessEqual(terminal['processed'],terminal['total'])

    def test_gallery_limit_and_remaining_batch(self):
        p=self.preview()
        preview=self.store.ebay_preview(p['preview_id'])
        # Save a second synthetic immutable preview with 15 gallery references.
        preview['items'][0]['gallery']=[f'https://i.ebayimg.com/images/g/test{i}/s-l1600.png' for i in range(15)]
        preview=self.store.save_ebay_preview(preview)
        run=await_run(self.client,self.start(preview_id=preview['preview_id'])['run_id'])
        self.assertEqual(run['total'],12)
        rest=await_run(self.client,self.start(preview_id=preview['preview_id'],event_id='rest',gallery_start=12)['run_id'])
        self.assertEqual(rest['total'],3)

    def test_manual_creation_replay_and_removal_allows_new_record(self):
        body=payload();body['creation_id']='manual-submit'
        first=self.client.post('/trackers',json=body);self.assertEqual(first.status_code,201)
        first=first.json()
        again=self.client.post('/trackers',json=body).json()
        self.assertEqual(first['tracker_id'],again['tracker_id'])
        self.assertEqual(len(self.store.list()),1)
        changed=dict(body,title='Changed content')
        self.assertEqual(self.client.post('/trackers',json=changed).status_code,409)
        self.client.request('DELETE','/trackers/'+first['tracker_id'],json={'confirmation':True,'expected_revision':1}).raise_for_status()
        fresh=self.client.post('/trackers',json=body).json()
        self.assertNotEqual(first['tracker_id'],fresh['tracker_id'])

    def test_two_workers_and_stale_concurrent_update(self):
        _,_,record=self.imported()
        original=self.service.photo
        entered,release=threading.Event(),threading.Event()
        lock=threading.Lock();active=0;maximum=0
        def blocked(*args):
            nonlocal active,maximum
            with lock:
                active+=1;maximum=max(maximum,active)
                if active==2: entered.set()
            release.wait(2)
            try: return original(*args)
            finally:
                with lock: active-=1
        self.service.photo=blocked
        run=self.start(tracker_id=record['tracker_id'],expected_revision=1)
        self.assertTrue(entered.wait(1))
        self.store.update(record['tracker_id'],'concurrent-edit',1,{'action':'test'},lambda r:r)
        release.set()
        terminal=await_run(self.client,run['run_id'])
        self.assertEqual(terminal['status'],'stale')
        self.assertEqual(self.store.get(record['tracker_id'])['revision'],2)
        self.assertEqual(maximum,2)

    def test_preview_inspection_records_exact_profile_revision(self):
        profile=self.client.post('/buyer-profiles',json={'name':'Battery 90 reference','requirements':{'battery':{'importance':'required','target':90}}}).json()
        preview=self.client.post('/ebay/previews',json={'url':URL,'buyer_profile_id':profile['profile_id'],
            'buyer_profile_revision':1,'goals':{'account_unlocked':True}}).json()
        self.client.put('/buyer-profiles/'+profile['profile_id'],json={'event_id':'new-version','expected_revision':1,
            'name':'Battery 95 reference','requirements':{'battery':{'importance':'required','target':95}}}).raise_for_status()
        run=await_run(self.client,self.start(preview_id=preview['preview_id'])['run_id'])
        reference=run['buyer_requirements']
        self.assertEqual(reference['mode'],'buyer_profile')
        self.assertEqual(reference['profile']['name'],'Battery 90 reference')
        self.assertEqual(reference['profile']['revision'],1)
        self.assertEqual(reference['profile']['requirements']['battery']['target'],90)
        self.assertTrue(reference['goals']['account_unlocked'])
        self.assertEqual(Store(self.directory.name).inspection(run['run_id'])['buyer_requirements'],reference)
        self.assertEqual(self.client.get('/ebay/previews/'+preview['preview_id']).json()['buyer_requirements'],reference)

    def test_tracker_runs_keep_profile_history_while_current_threshold_changes(self):
        _,_,tracker=self.imported();tid=tracker['tracker_id']
        profile=self.store.create_buyer_profile('Battery reference',{'battery':{'importance':'required','target':90.0}})
        tracker=self.client.post('/trackers/'+tid+'/buyer-profile',json={'event_id':'pin1','expected_revision':tracker['revision'],
            'profile_id':profile['profile_id'],'profile_revision':1}).json()
        metadata=self.client.post('/trackers/'+tid+'/image-metadata',json={'event_id':'qualify-reference','expected_revision':tracker['revision'],
            'image_id':tracker['images'][0]['image_id'],'view':'battery_settings','association':'seller_asserted_unit','reason':'Synthetic offered-unit association'}).json()
        old_run=await_run(self.client,metadata['inspection']['run_id'])
        self.assertEqual(old_run['buyer_requirements']['profile']['revision'],1)
        self.assertEqual(self.store.get(tid)['analysis']['findings'][0]['requirement_status'],'MET')
        self.client.put('/buyer-profiles/'+profile['profile_id'],json={'event_id':'change-target','expected_revision':1,
            'name':profile['name'],'requirements':{'battery':{'importance':'required','target':95}}}).raise_for_status()
        tracker=self.store.get(tid)
        tracker=self.client.post('/trackers/'+tid+'/buyer-profile',json={'event_id':'pin2','expected_revision':tracker['revision'],
            'profile_id':profile['profile_id'],'profile_revision':2}).json()
        run=await_run(self.client,self.start(tracker_id=tid,expected_revision=tracker['revision'],event_id='threshold95')['run_id'])
        self.assertEqual(run['buyer_requirements']['profile']['revision'],2)
        self.assertEqual(self.store.get(tid)['analysis']['findings'][0]['requirement_status'],'UNMET')
        self.assertEqual(self.store.inspection(old_run['run_id'])['buyer_requirements']['profile']['requirements']['battery']['target'],90)
        self.client.request('DELETE','/buyer-profiles/'+profile['profile_id'],json={'expected_revision':2,'confirmation':True}).raise_for_status()
        tracker=self.store.get(tid)
        rerun=await_run(self.client,self.start(tracker_id=tid,expected_revision=tracker['revision'],event_id='after-profile-removal')['run_id'])
        self.assertEqual(rerun['buyer_requirements']['profile']['revision'],2)
        self.assertEqual(self.store.get(tid)['analysis']['findings'][0]['requirement_status'],'UNMET')

    def test_manual_and_unassigned_requirements_are_explicit(self):
        preview=self.preview()
        run=await_run(self.client,self.start(preview_id=preview['preview_id'])['run_id'])
        self.assertEqual(run['buyer_requirements']['mode'],'unassigned')
        tracker=self.client.post('/trackers',json=payload()).json()
        run=await_run(self.client,self.start(tracker_id=tracker['tracker_id'],expected_revision=1,event_id='manual-reference')['run_id'])
        self.assertEqual(run['buyer_requirements']['mode'],'manual')
        self.assertEqual(run['buyer_requirements']['goals']['minimum_battery'],90)
        self.assertIsNone(run['buyer_requirements']['profile'])

    def test_preview_rejects_missing_profile_revision_before_network(self):
        for fields,status in [({'buyer_profile_id':'missing'},422),({'buyer_profile_revision':1},422),
                              ({'buyer_profile_id':'missing','buyer_profile_revision':1},404)]:
            self.assertEqual(self.client.post('/ebay/previews',json={'url':URL,**fields}).status_code,status)
        self.assertFalse(self.fake.requests)


class OCRFallbackTests(unittest.TestCase):
    def words(self,text, tops=None):
        words=text.split();return {'text':words,'left':[10+i*100 for i in range(len(words))],
                                  'top':tops or [10]*len(words),'width':[90]*len(words),'height':[20]*len(words)}

    def inspect(self,attempts):
        with tempfile.TemporaryDirectory() as root, patch('inspectbeforebuy_api.ocr.pytesseract.image_to_data',side_effect=attempts) as call:
            result=inspect_attachment({'data_base64':base64.b64encode((ASSETS/'battery_92.png').read_bytes()).decode(),'view':'other','association':'unknown'},Path(root),auto_detect=True)
            return result,call.call_args_list

    def test_mode12_recovers_label_and_percentage_without_modifying_bytes(self):
        image,calls=self.inspect([self.words('Battery Health'),self.words('Maximum Capacity 100%')])
        self.assertEqual(image['observations'][0]['value'],100)
        self.assertEqual(image['selected_ocr_mode'],12)
        self.assertEqual([c.kwargs['config'] for c in calls],['--psm 6','--psm 12'])
        self.assertEqual(image['sha256'],hashlib.sha256((ASSETS/'battery_92.png').read_bytes()).hexdigest())

    def test_charge_percentage_without_capacity_label_stays_unknown(self):
        image,_=self.inspect([self.words('Battery Health 100%')]*2)
        self.assertFalse(image['observations'])

    def test_distant_percentage_is_not_capacity(self):
        image,_=self.inspect([self.words('Maximum Capacity 100%',[10,10,900])]*2)
        self.assertFalse(image['observations'])

    def test_out_of_range_percentage_is_rejected(self):
        image,_=self.inspect([self.words('Maximum Capacity 150%')]*2)
        self.assertFalse(image['observations'])

    @unittest.skipUnless(photo4_enabled(),
                         'Historical original photo 4 not restored; run python scripts/original_photo4.py check')
    def test_original_photo4_local_regression(self):
        raw=read_photo4()
        with tempfile.TemporaryDirectory() as root:
            image=inspect_attachment({'data_base64':base64.b64encode(raw).decode(),'view':'other','association':'unknown'},Path(root),auto_detect=True)
        self.assertEqual(image['observations'][0]['value'],100)
        self.assertEqual(image['association'],'unknown')
        self.assertEqual(image['selected_ocr_mode'],12)

if __name__=='__main__': unittest.main()
