"""Multipage navigation checks against an explicitly isolated API."""
import argparse
import os
import time
from pathlib import Path
from unittest.mock import patch
import httpx
from streamlit.testing.v1 import AppTest

ROOT=Path(__file__).resolve().parents[1]
MAIN=ROOT/'services/app/src/inspectbeforebuy_app/main.py'


def widget(items,label=None,key=None):
    found=[i for i in items if (label is None or i.label==label) and (key is None or i.key==key)]
    if len(found)>1 and key is None: found=[i for i in found if not str(i.key).startswith('nav_')]
    assert len(found)==1, (label,key,[(getattr(i,'label',None),i.key) for i in items])
    return found[0]


def clean(at):
    for _ in range(8):
        assert not at.exception, [e.message for e in at.exception]
        try: destination=at.session_state['_navigation']
        except KeyError: return at
        del at.session_state['_navigation']
        if at.session_state['current_page']==destination['page']:
            at.switch_page('views/'+destination['page']+'.py')
            return at
        at.query_params.clear();at.query_params.update(destination['ids'])
        at.switch_page('views/'+destination['page']+'.py').run()
    raise AssertionError('Navigation loop')


def page(at, name, **params):
    # Explicit page switching keeps the same application session; query IDs emulate a deep link.
    if '_navigation' in at.session_state: del at.session_state['_navigation']
    at.query_params.clear();at.query_params.update(params)
    return clean(at.switch_page('views/'+name+'.py').run())


def wait_run(client,rid):
    for _ in range(300):
        r=client.get('/inspections/'+rid).json()
        if r['status'] not in ('queued','running'): return r
        time.sleep(.1)
    raise AssertionError('Inspection did not finish')


def run(api):
    checks={}
    with httpx.Client(base_url=api,timeout=60,trust_env=False) as client, patch.dict(os.environ,{'API_URL':api}):
        assert client.get('/trackers').json()==[], 'Use an empty isolated API.'
        at=clean(AppTest.from_file(str(MAIN),default_timeout=60).run())
        assert any('No tracked listings' in i.value for i in at.info)
        widget(at.button,label='Add listing').click().run();clean(at)
        widget(at.text_input,label='eBay listing URL').set_value('https://www.ebay.com/itm/123456789012').run()
        # Draft survives leaving a page, independent of widget cleanup.
        page(at,'listings');page(at,'add')
        assert widget(at.text_input,label='eBay listing URL').value.endswith('123456789012')
        widget(at.button,label='Fetch listing preview').click().run();clean(at)
        # Fast fixture OCR may have completed during the navigation; both states are legal.
        rid=at.query_params.get('run_id',at.session_state['last_inspection_run'])
        if isinstance(rid,list): rid=rid[0]
        assert rid
        run=wait_run(client,rid)
        assert run['status']=='completed',run
        if any(h.value=='Inspection progress' for h in at.header): at.run();clean(at)
        assert any(h.value=='Review listing' for h in at.header), ([h.value for h in at.header], dict(at.query_params),at.session_state['current_page'])
        pid=run['preview_id']
        widget(at.button,label='Back').click().run();clean(at)
        assert widget(at.text_input,label='eBay listing URL').value.endswith('123456789012')
        page(at,'progress',run_id=rid)
        assert any(h.value=='Inspection progress' for h in at.header)
        widget(at.button,label='Back').click().run();clean(at)
        assert any(h.value=='Review listing' for h in at.header)
        assert client.get('/trackers').json()==[]
        widget(at.button,label='Confirm import to tracking board').click().run();clean(at)
        assert at.error and client.get('/trackers').json()==[], ([e.value for e in at.error],[h.value for h in at.header],dict(at.query_params),[(c.label,c.value) for c in at.checkbox],at.session_state['current_page'])
        widget(at.checkbox,label='I reviewed this listing and want to track this exact item or variant').check().run()
        widget(at.button,label='Confirm import to tracking board').click().run();clean(at)
        record=client.get('/trackers').json()[0];tid=record['tracker_id']
        assert record['observations'][0]['value']==92
        assert record['analysis']['findings'][0]['requirement_status']=='UNKNOWN'
        table=next(d.value for d in at.dataframe if 'Extracted reading' in d.value.columns)
        battery=table.loc[table['Field']=='Battery capacity'].iloc[0]
        assert battery['Extracted reading']=='92%' and battery['Requirement']=='UNKNOWN'
        assert 'Awaiting offered-unit association' in battery['Evidence qualification']
        checks['board_add_preview_progress_review_confirm_workspace']=True
        checks['first_inspection_fills_table_before_manual_correction']=True
        # Fresh app session reconstructs the workspace from API IDs.
        fresh=AppTest.from_file(str(MAIN),default_timeout=60).run()
        page(fresh,'workspace',tracker_id=tid,section='Evidence')
        assert any('Extracted reading' in str(m.value) for m in fresh.markdown)
        # Photo correction invokes an inspection without adding a seller reply.
        widget(fresh.selectbox,key='_draft_'+tid+'_'+record['images'][0]['image_id']+'association').set_value('seller_asserted_unit').run()
        widget(fresh.text_input,key='_draft_'+tid+'_'+record['images'][0]['image_id']+'reason').set_value('Fixture seller explicitly identifies the offered unit').run()
        widget(fresh.button,key='metadata_'+record['images'][0]['image_id']).click().run();clean(fresh)
        rid2=fresh.query_params.get('run_id',fresh.session_state['last_inspection_run']);rid2=rid2[0] if isinstance(rid2,list) else rid2
        corrected=wait_run(client,rid2)
        assert corrected['status']=='completed',corrected
        fresh.run();clean(fresh)
        updated=client.get('/trackers/'+tid).json()
        assert updated['analysis']['findings'][0]['requirement_status']=='MET'
        table=next(d.value for d in fresh.dataframe if 'Extracted reading' in d.value.columns)
        battery=table.loc[table['Field']=='Battery capacity'].iloc[0]
        assert battery['Extracted reading']=='92%' and battery['Qualified reading']=='92%' and battery['Requirement']=='MET'
        assert updated['replies']==[] and updated['snapshot_sha256']==record['snapshot_sha256']
        checks['refresh_photo_correction_and_evidence_return']=True
        # Visiting another page while a run completes never jumps away.
        delayed=client.post('/inspections',json={'event_id':'background','tracker_id':tid,'expected_revision':updated['revision']}).json()
        page(at,'add');wait_run(client,delayed['run_id']);at.run();clean(at)
        assert any(h.value=='Add listing' for h in at.header)
        checks['background_completion_does_not_interrupt_edits']=True
        page(at,'review',preview_id=pid,run_id=run['run_id'])
        widget(at.button,label='Confirm import to tracking board').click().run();clean(at)
        assert len(client.get('/trackers').json())==1
        checks['duplicate_import_opens_existing']=True
        page(at,'workspace',tracker_id=tid,section='History')
        widget(at.button,label='Show original eBay response').click().run();clean(at)
        assert at.json
        checks['raw_response_is_in_history']=True
        widget(at.checkbox,label='Remove this listing and its history').check().run()
        widget(at.button,label='Permanently remove listing').click().run();clean(at)
        assert client.get('/trackers').json()==[]
        assert any(h.value=='Tracked listings' for h in at.header)
        page(at,'workspace',tracker_id=tid)
        assert any(h.value=='Tracked listings' for h in at.header)
        assert any('removed' in s.value for s in at.success)
        checks['permanent_removal_empty_board_and_deleted_deep_link']=True
        # Clean reimport retains source cache but creates a fresh identity.
        page(at,'review',preview_id=pid,run_id=run['run_id'])
        widget(at.button,label='Confirm import to tracking board').click().run();clean(at)
        new=client.get('/trackers').json()[0]
        assert new['tracker_id']!=tid and new['revision']==1
        client.request('DELETE','/trackers/'+new['tracker_id'],json={'expected_revision':1,'confirmation':True}).raise_for_status()
        checks['reimport_after_removal_is_fresh']=True
        # Manual drafts/errors and demos use the same navigation shell.
        page(at,'add');widget(at.selectbox,label='Listing source').set_value('Manual entry').run()
        widget(at.text_input,label='Title').set_value('Preserved manual title').run()
        widget(at.button,label='Analyze and track').click().run();clean(at)
        assert at.error
        page(at,'listings');page(at,'add')
        assert widget(at.text_input,label='Title').value=='Preserved manual title'
        widget(at.selectbox,label='Listing source').set_value('Demo').run()
        widget(at.button,label='Add demo listing').click().run();clean(at)
        demo=client.get('/trackers').json()[0];dtid=demo['tracker_id']
        assert demo['is_simulated']
        page(at,'workspace',tracker_id=dtid,section='Conversation')
        widget(at.checkbox,label='Record a simulated send for this demo').check().run()
        widget(at.button,label='Record sent').click().run();clean(at)
        page(at,'workspace',tracker_id=dtid,section='Conversation')
        widget(at.button,label='Record sample reply and reassess').click().run();clean(at)
        demo=client.get('/trackers/'+dtid).json()
        assert len(demo['replies'])==1 and demo.get('last_change')
        assert any('Assessment updated' in s.value for s in at.success)
        checks['manual_drafts_validation_demo_send_reply_overview']=True
        page(at,'preferences')
        widget(at.text_input,label='Profile name').set_value('UI test preferences').run()
        widget(at.selectbox,label='Minimum battery (%) importance').set_value('required').run()
        widget(at.button,label='Save buyer profile').click().run();clean(at)
        assert any(p['name']=='UI test preferences' for p in client.get('/buyer-profiles').json())
        profile=next(p for p in client.get('/buyer-profiles').json() if p['name']=='UI test preferences')
        widget(at.selectbox,label='Profile to edit').set_value(profile['profile_id']).run()
        widget(at.number_input,label='Minimum battery (%)').set_value(95).run()
        widget(at.button,label='Save buyer profile').click().run();clean(at)
        page(at,'preferences',tracker_id=dtid)
        widget(at.button,label='Apply this revision to listing and reassess').click().run();clean(at)
        assert client.get('/trackers/'+dtid).json()['buyer_profile']['profile']['revision']==2
        checks['buyer_preferences_create_revise_apply_profile']=True
        for record in client.get('/trackers').json(): client.request('DELETE','/trackers/'+record['tracker_id'],json={'expected_revision':record['revision'],'confirmation':True}).raise_for_status()
    return checks

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--api',required=True);args=p.parse_args()
    assert args.api in ('http://api:8000','http://127.0.0.1:18001'), 'isolated API only'
    result=run(args.api)
    import json
    print(json.dumps(result,indent=2))
