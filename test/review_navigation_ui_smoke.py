"""Review must retain context and never silently redirect a bare URL to Add."""
import argparse
import json
import os
from unittest.mock import patch
import httpx
from streamlit.testing.v1 import AppTest
from test.guided_ui_smoke import MAIN, ROOT, clean, page, widget, wait_run


def run(api):
    checks={}
    with httpx.Client(base_url=api,timeout=60,trust_env=False) as client, patch.dict(os.environ,{'API_URL':api}):
        assert client.get('/trackers').json()==[], 'Use an empty disposable API'
        at=AppTest.from_file(str(MAIN),default_timeout=60).run()
        page(at,'review')
        assert any(h.value=='Review listing' for h in at.header)
        assert any('No listing selected' in i.value for i in at.info)
        assert not [h for h in at.header if h.value=='Add listing']
        checks['bare_review_empty_session_stays_on_review']=True
        widget(at.button,key='nav_add').click().run();clean(at)
        widget(at.text_input,label='eBay listing URL').set_value('https://www.ebay.com/itm/123456789012').run()
        widget(at.button,label='Fetch listing preview').click().run();clean(at)
        rid=at.session_state['last_inspection_run'];saved=wait_run(client,rid)
        at.run();clean(at)
        pid=saved['preview_id']
        assert any(h.value=='Review listing' for h in at.header)
        widget(at.number_input,label='Minimum capacity (%)').set_value(85.0).run()
        widget(at.button,key='nav_listings').click().run();clean(at)
        widget(at.button,key='nav_review').click().run();clean(at)
        assert any(h.value=='Review listing' for h in at.header)
        assert widget(at.number_input,label='Minimum capacity (%)').value==85.0
        assert at.query_params.get('preview_id') in (pid,[pid])
        assert at.query_params.get('run_id') in (rid,[rid])
        checks['review_sidebar_restores_preview_run_and_drafts']=True
        fresh=AppTest.from_file(str(MAIN),default_timeout=60).run()
        page(fresh,'review',run_id=rid)
        assert any(h.value=='Review listing' for h in fresh.header)
        assert fresh.query_params.get('preview_id') in (pid,[pid])
        fresh.run();clean(fresh)
        assert any(h.value=='Review listing' for h in fresh.header)
        checks['run_only_deep_link_and_refresh_reconstruct_preview']=True
        widget(at.checkbox,label='I reviewed this listing and want to track this exact item or variant').check().run()
        widget(at.button,label='Confirm import to tracking board').click().run();clean(at)
        record=client.get('/trackers').json()[0];tid=record['tracker_id']
        widget(at.button,key='nav_review').click().run();clean(at)
        assert any(t.label=='Evidence' for t in at.tabs)
        assert not [h for h in at.header if h.value=='Add listing']
        assert any('Extracted readings' in c.value for c in at.caption)
        checks['review_after_import_opens_active_tracker_evidence']=True
        other=AppTest.from_file(str(MAIN),default_timeout=60).run()
        page(other,'review')
        assert widget(other.selectbox,label='Listing to review').value==tid
        widget(other.button,label='Review selected listing').click().run();clean(other)
        assert any('Extracted readings' in c.value for c in other.caption)
        checks['fresh_review_session_offers_existing_listing_picker']=True
        page(fresh,'review',preview_id='missing-preview')
        assert any(h.value=='Review listing' for h in fresh.header) and fresh.error
        checks['invalid_explicit_preview_never_falls_back_to_other_listing']=True
        client.request('DELETE','/trackers/'+tid,json={'expected_revision':record['revision'],'confirmation':True}).raise_for_status()
        page(at,'review',tracker_id=tid)
        assert any(h.value=='Tracked listings' for h in at.header)
        checks['deleted_tracker_review_returns_to_board_with_explanation']=True
    report={'status':'passed','checks':checks}
    (ROOT/'test/output/review-navigation-ui.json').write_text(json.dumps(report,indent=2)+'\n')
    return report

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--api',required=True);a=p.parse_args();print(json.dumps(run(a.api),indent=2))
