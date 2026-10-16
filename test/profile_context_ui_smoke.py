"""Buyer-reference visibility and profile removal against disposable fixture API."""
import argparse
import json
import os
from unittest.mock import patch
import httpx
from streamlit.testing.v1 import AppTest
from test.guided_ui_smoke import MAIN, ROOT, clean, page, widget, wait_run


def text_of(at):
    return '\n'.join(str(i.value) for kind in (at.markdown,at.caption,at.info,at.subheader) for i in kind)


def run(api):
    checks={}
    with httpx.Client(base_url=api,timeout=60,trust_env=False) as client, patch.dict(os.environ,{'API_URL':api}):
        assert client.get('/trackers').json()==[], 'Use an empty dedicated fixture API.'
        profile=client.post('/buyer-profiles',json={'name':'Phone buyer: battery 90','requirements':{'battery':{'importance':'required','target':90}}}).json()
        pid=profile['profile_id']
        client.put('/buyer-profiles/'+pid,json={'event_id':'revision2','expected_revision':1,'name':'Phone buyer: battery 95',
            'requirements':{'battery':{'importance':'required','target':95}}}).raise_for_status()
        at=AppTest.from_file(str(MAIN),default_timeout=60).run();page(at,'add')
        widget(at.text_input,label='eBay listing URL').set_value('https://www.ebay.com/itm/123456789012').run()
        widget(at.selectbox,label='Buyer profile').set_value(pid).run()
        widget(at.selectbox,label='Buyer profile revision').set_value(1).run()
        widget(at.button,label='Fetch listing preview').click().run();clean(at)
        rid=at.session_state['last_inspection_run'];run=wait_run(client,rid)
        at.run();clean(at)
        assert run['buyer_requirements']['profile']['revision']==1
        assert widget(at.selectbox,label='Buyer profile').value==pid
        assert widget(at.selectbox,label='Buyer profile revision').value==1
        assert 'Phone buyer: battery 90' in text_of(at)
        checks['select_profile_before_inspection_and_review_pinned_revision']=True
        page(at,'progress',run_id=rid)
        assert 'Phone buyer: battery 90' in text_of(at) and 'Inspection reference' in text_of(at)
        # Fresh app session refreshes the saved reference from the API.
        fresh=AppTest.from_file(str(MAIN),default_timeout=60).run()
        fresh.session_state['completed_redirects']=[rid]
        page(fresh,'progress',run_id=rid)
        assert 'Phone buyer: battery 90' in text_of(fresh)
        checks['progress_reference_visible_and_refresh_safe']=True
        widget(at.button,label='Back').click().run();clean(at)
        widget(at.checkbox,label='I reviewed this listing and want to track this exact item or variant').check().run()
        widget(at.button,label='Confirm import to tracking board').click().run();clean(at)
        record=client.get('/trackers').json()[0];tid=record['tracker_id']
        assert 'Phone buyer: battery 90' in text_of(at)
        page(at,'workspace',tracker_id=tid,section='Evidence')
        assert 'Profile used for this photo inspection' in [x.label for x in at.expander]
        assert 'Phone buyer: battery 90' in text_of(at)
        page(at,'workspace',tracker_id=tid,section='History')
        assert 'Phone buyer: battery 90' in text_of(at)
        checks['workspace_current_and_historical_inspection_references']=True
        # Keep a draft selecting this profile; deletion must not break this selector later.
        page(at,'add');widget(at.selectbox,label='Listing source').set_value('Manual entry').run()
        widget(at.selectbox,label='Buyer profile').set_value(pid).run()
        page(at,'preferences',tracker_id=tid)
        widget(at.selectbox,label='Profile to edit').set_value(pid).run()
        assert widget(at.button,label='Permanently remove buyer profile').disabled
        widget(at.checkbox,label='Remove this buyer profile and its revisions').check().run()
        widget(at.button,label='Permanently remove buyer profile').click().run();clean(at)
        assert not at.error and widget(at.selectbox,label='Profile to edit').value is None
        assert client.get('/buyer-profiles/'+pid).status_code==404
        assert any('Buyer profile removed' in n.value for n in at.success)
        assert client.get('/trackers/'+tid).json()==record
        checks['confirmed_profile_removal_preserves_pinned_tracker']=True
        page(at,'add')
        assert widget(at.selectbox,label='Buyer profile').value is None
        clean(at);assert not at.error
        page(at,'workspace',tracker_id=tid,section='Evidence')
        assert 'Phone buyer: battery 90' in text_of(at)
        widget(at.button,label='Inspect / retry listing photos').click().run();clean(at)
        retry=wait_run(client,at.session_state['last_inspection_run'])
        assert retry['buyer_requirements']['profile']['profile_id']==pid
        assert retry['buyer_requirements']['profile']['revision']==1
        at.run();clean(at)
        checks['removed_profile_clears_drafts_and_saved_listing_can_reinspect']=True
        record=client.get('/trackers/'+tid).json()
        client.request('DELETE','/trackers/'+tid,json={'expected_revision':record['revision'],'confirmation':True}).raise_for_status()
    report={'status':'passed','checks':checks}
    (ROOT/'test/output/profile-context-ui.json').write_text(json.dumps(report,indent=2)+'\n')
    return report

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--api',required=True);a=p.parse_args();print(json.dumps(run(a.api),indent=2))
