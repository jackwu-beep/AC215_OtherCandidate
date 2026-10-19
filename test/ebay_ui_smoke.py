"""Guided eBay import, variant selection and pinned profiles on an isolated API."""
import argparse
import json
import os
from unittest.mock import patch
import httpx
from streamlit.testing.v1 import AppTest
from test.guided_ui_smoke import MAIN, ROOT, run as guided, clean, page, widget, wait_run


def run(api):
    checks=guided(api)
    with httpx.Client(base_url=api,timeout=60,trust_env=False) as client, patch.dict(os.environ,{'API_URL':api}):
        profile=client.post('/buyer-profiles',json={'name':'Variant test profile','requirements':{'battery':{'importance':'required','target':90}}}).json()
        client.put('/buyer-profiles/'+profile['profile_id'],json={'event_id':'rev2','expected_revision':1,'name':profile['name'],'requirements':{'battery':{'importance':'required','target':95}}}).raise_for_status()
        at=AppTest.from_file(str(MAIN),default_timeout=60).run();page(at,'add')
        widget(at.text_input,label='eBay listing URL').set_value('https://www.ebay.com/itm/223456789012').run()
        widget(at.button,label='Fetch listing preview').click().run();clean(at)
        assert widget(at.button,label='Load selected variant').disabled
        assert not [b for b in at.button if b.label=='Confirm import to tracking board']
        widget(at.selectbox,label='Choose the exact listing variant').set_value('v1|223456789012|987654321002').run()
        widget(at.button,label='Load selected variant').click().run();clean(at)
        rid=at.query_params['run_id'];rid=rid[0] if isinstance(rid,list) else rid
        wait_run(client,rid);at.run();clean(at)
        widget(at.selectbox,label='Buyer profile').set_value(profile['profile_id']).run()
        widget(at.selectbox,label='Buyer profile revision').set_value(1).run()
        widget(at.checkbox,label='I reviewed this listing and want to track this exact item or variant').check().run()
        widget(at.button,label='Confirm import to tracking board').click().run();clean(at)
        r=client.get('/trackers').json()[0]
        assert r['ebay_source']['item_id'].endswith('|987654321002')
        assert r['buyer_profile']['profile']['revision']==1
        checks['variant_selection_before_inspection_and_pinned_revision']=True
        page(at,'add')
        widget(at.text_input,label='eBay listing URL').set_value('https://example.com/itm/123456789012').run()
        widget(at.button,label='Fetch listing preview').click().run();clean(at)
        assert at.error and len(client.get('/trackers').json())==1
        assert any(h.value=='Add listing' for h in at.header)
        checks['invalid_url_stays_on_add_and_preserves_input']=True
        client.request('DELETE','/trackers/'+r['tracker_id'],json={'confirmation':True,'expected_revision':r['revision']}).raise_for_status()
    (ROOT/'test/output/ebay-ui-report.json').write_text(json.dumps({'status':'passed','checks':checks},indent=2)+'\n')
    return checks

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--api',required=True);a=p.parse_args();print(json.dumps(run(a.api),indent=2))
