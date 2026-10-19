"""All bundled demos and reply branches through the guided multipage UI."""
import argparse
import json
import os
from pathlib import Path
from unittest.mock import patch
import httpx
from streamlit.testing.v1 import AppTest
from test.guided_ui_smoke import MAIN, clean, page, widget, wait_run
ROOT=Path(__file__).resolve().parents[1]


def settle(at, client):
    clean(at)
    if 'run_id' in at.query_params:
        rid=at.query_params['run_id'];rid=rid[0] if isinstance(rid,list) else rid
        wait_run(client,rid);at.run();clean(at)


def run(api,output):
    checks={}
    catalog=json.loads((ROOT/'services/app/src/inspectbeforebuy_app/demo_assets/listings.json').read_text())
    replies=json.loads((ROOT/'services/app/src/inspectbeforebuy_app/demo_assets/replies.json').read_text())
    with httpx.Client(base_url=api,timeout=60,trust_env=False) as client, patch.dict(os.environ,{'API_URL':api}):
        assert client.get('/trackers').json()==[], 'Use an empty isolated API.'
        at=AppTest.from_file(str(MAIN),default_timeout=60).run();clean(at)
        def add(sid):
            page(at,'add')
            widget(at.selectbox,label='Listing source').set_value('Demo').run()
            widget(at.selectbox,label='Demo listing').set_value(sid).run()
            widget(at.button,label='Add demo listing').click().run();settle(at,client)
            return client.get('/trackers').json()[0]
        def remove(record):
            page(at,'workspace',tracker_id=record['tracker_id'])
            assert widget(at.button,label='Permanently remove listing').disabled
            widget(at.checkbox,label='Remove this listing and its history').check().run()
            widget(at.button,label='Permanently remove listing').click().run();clean(at)
            assert client.get('/trackers/'+record['tracker_id']).status_code==404
        for sample in catalog:
            r=add(sample['id'])
            assert r['is_simulated'] and not r['use_llm']
            assert r['title']==sample['listing']['title']
            if sample.get('buyer_requirements'): assert r.get('buyer_profile')
            if sample['id'] in ('battery-pass','battery-fail','battery-unreadable'):
                expected={'battery-pass':'MET','battery-fail':'UNMET','battery-unreadable':'UNKNOWN'}[sample['id']]
                assert r['analysis']['findings'][0]['requirement_status']==expected
            checks[sample['id']+'_guided_add_assessment_remove']=True
            remove(r)
        for example in replies:
            # Battery-only conversation supports battery examples; combined demo supports screen branches.
            sample=next(s for s in catalog if s['id']=='battery-workflow')
            if 'visible_crack' in example['fields']:
                sample=next(s for s in catalog if s['id']=='missing')
            r=add(sample['id']);tid=r['tracker_id']
            page(at,'workspace',tracker_id=tid,section='Conversation')
            if not [b for b in at.button if b.label=='Record sent']:
                remove(r);continue
            widget(at.checkbox,label='Record a simulated send for this demo').check().run()
            widget(at.button,label='Record sent').click().run();clean(at)
            page(at,'workspace',tracker_id=tid,section='Conversation')
            options=widget(at.selectbox,label='Example seller reply')
            options.set_value(example['id']).run()
            widget(at.button,label='Record sample reply and reassess').click().run();clean(at)
            updated=client.get('/trackers/'+tid).json()
            assert len(updated['replies'])==1 and updated['last_change']['reply_id']
            assert updated['snapshot_sha256']==r['snapshot_sha256']
            assert any('Assessment updated' in s.value for s in at.success)
            checks[example['id']+'_reply_overview_comparison']=True
            remove(updated)
        assert client.get('/trackers').json()==[]
        checks['all_removals_leave_empty_board']=True
    report={'status':'passed','checks':checks};output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(report,indent=2)+'\n');return report

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--api',required=True);p.add_argument('--output',type=Path,default=ROOT/'test/output/demo-ui-report.json');a=p.parse_args()
    print(json.dumps(run(a.api,a.output),indent=2))
