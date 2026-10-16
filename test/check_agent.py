import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'services/api/src'))
from test.agent_helpers import payload, picture
from test.guided_ui_smoke import page, clean


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--external', action='store_true')
    parser.add_argument('--api', default='http://127.0.0.1:18100')
    parser.add_argument('--rag', default='http://127.0.0.1:18101')
    parser.add_argument('--app-file', default=str(ROOT/'services/app/src/inspectbeforebuy_app/main.py'))
    parser.add_argument('--output', default='test/output/agent-e2e/report.json')
    parser.add_argument('--resume', action='store_true')
    args=parser.parse_args()
    out=ROOT/'test/output/agent-e2e';out.mkdir(parents=True,exist_ok=True)
    env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT/'services/api/src'),str(ROOT/'services/rag/src'),str(ROOT)]),
             TRACKING_ROOT=str(out/'runtime'), QDRANT_LOCAL_PATH=str(ROOT/'test/output/qdrant_rag'),
             RAG_ROOT=str(ROOT), RAG_URL=args.rag,API_URL=args.api)
    report={'checked_at':datetime.now(timezone.utc).isoformat(),'data_origin':'explicitly simulated seller/listing fixtures; real HTTP, models, SQLite, UI and Tesseract',
            'execution_mode':'external_services' if args.external else 'native_processes',
            'llm_executed':False,'ebay_message_api_executed':False,'checks':{}}
    destination=ROOT/args.output
    processes=[]
    def start(app,port,python,name):
        with (out/(name+'.log')).open('a') as log:
            p=subprocess.Popen([str(python),'-m','uvicorn',app,'--host','127.0.0.1','--port',str(port)],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
        processes.append(p);return p
    def wait(url):
        until=time.monotonic()+25
        while True:
            try:
                if httpx.get(url,timeout=1,trust_env=False).status_code==200:return
            except httpx.HTTPError:pass
            if time.monotonic()>until:raise RuntimeError('server readiness timed out')
            time.sleep(.1)
    with httpx.Client(base_url=env['API_URL'],timeout=50,trust_env=False) as c:
        def verify_saved(expected):
            saved=c.get(f"/trackers/{expected['a_id']}").json()
            assert saved['revision']==expected['a_revision'] and saved['observations'][0]['value']==92
            assert saved['snapshot_sha256']==expected['snapshot_sha256']
            assert len(c.get(f"/trackers/{expected['a_id']}/history").json())==expected['a_revision']
            assert c.get(f"/trackers/{expected['b_id']}").json()['status']=='DRAFT_READY'
            assert c.get(f"/trackers/{expected['ui_id']}").json()['status']=='DECLARED_UNSUITABLE'
            image=c.get(f"/trackers/{expected['a_id']}/images/{expected['image_id']}")
            image.raise_for_status()
            assert hashlib.sha256(image.content).hexdigest()==expected['image_sha256']
        def post(path,body):
            r=c.post(path,json=body);r.raise_for_status();return r.json()
        try:
            if args.resume:
                if not args.external:raise ValueError('--resume requires --external')
                report=json.loads(destination.read_text())
                verify_saved(report['restart_expected'])
                report['checks']['external_restart_records_history_and_images_preserved']=True
                report['status']='passed'
                report.pop('error',None)
                return 0
            if not args.external and not (ROOT/'test/output/qdrant_rag').exists():
                subprocess.run([str(ROOT/'services/rag/.venv/bin/python'),str(ROOT/'scripts/rag.py'),'index'],
                               cwd=ROOT,env=env,check=True,capture_output=True,text=True)
            if not args.external:
                rag=start('inspectbeforebuy_rag.main:app',18101,ROOT/'services/rag/.venv/bin/python','rag')
                api=start('inspectbeforebuy_api.main:app',18100,ROOT/'services/api/.venv/bin/python','api')
            wait(env['RAG_URL']+'/ready');wait(env['API_URL']+'/health')
            suffix=str(time.time_ns())
            a=post('/trackers',payload(listing_id='e2e-a-'+suffix,seller='demo-seller-a'))
            b=post('/trackers',payload('Battery health 92%',listing_id='e2e-b-'+suffix,seller='demo-seller-b'))
            assert a['guidance_status']=='retrieved' and a['guidelines'][0]['passages']
            assert a['status']=='DRAFT_READY' and b['analysis']['gaps'][0]['gap_type']=='MISSING_SUPPORT'
            report['checks']['real_api_to_rag_and_planner']=True
            req=a['requests'][-1]
            a=post(f"/trackers/{a['tracker_id']}/sent",{'event_id':'send','expected_revision':a['revision'],'request_id':req['request_id'],'mode':'simulation','confirmation':True})
            body={'event_id':'reply','expected_revision':a['revision'],'request_id':req['request_id'],'message':'Here is the requested screenshot.',
                  'images':[picture('Battery Health\nMaximum Capacity 92%')]}
            a=post(f"/trackers/{a['tracker_id']}/reply",body)
            assert a['status']=='REVIEW_READY' and a['analysis']['findings'][0]['observed_value']==92
            assert a['observations'][0]['bbox']['width']>0 and not a['analysis']['all_device_facts_independently_verified']
            replay=post(f"/trackers/{a['tracker_id']}/reply",body)
            assert replay['revision']==a['revision']
            report['checks']['request_reply_real_ocr_reassessment_and_replay']=True
            with patch.dict(os.environ,{'API_URL':env['API_URL']}):
                at=AppTest.from_file(args.app_file,default_timeout=60).run()
                assert not at.exception,[e.value for e in at.exception]
                def widget(items,label):
                    found=[x for x in items if x.label==label]
                    assert found, {'missing_widget':label, 'buttons':[x.label for x in at.button],
                                   'errors':[x.value for x in at.error], 'exceptions':[x.value for x in at.exception],
                                   'selected':[(x.label,x.value) for x in at.selectbox], 'captions':[x.value for x in at.caption]}
                    return found[0]
                page(at,'add')
                widget(at.selectbox,'Listing source').set_value('Manual entry').run()
                widget(at.text_input,'Listing ID').set_value('ui-'+suffix)
                widget(at.text_input,'Seller').set_value('demo-ui-seller')
                widget(at.text_input,'Title').set_value('UI full-flow demo')
                widget(at.checkbox,'This is simulated/demo data').check()
                widget(at.button,'Analyze and track').click().run()
                assert not at.exception,[e.value for e in at.exception]
                clean(at)
                ui_created=next(r for r in c.get('/trackers').json() if r['listing_id']=='ui-'+suffix)
                page(at,'workspace',tracker_id=ui_created['tracker_id'],section='Conversation')
                widget(at.checkbox,'Record a simulated send for this demo').check().run()
                assert not at.exception,[e.value for e in at.exception]
                widget(at.button,'Record sent').click().run()
                assert not at.exception,[e.value for e in at.exception]
                clean(at)
                page(at,'workspace',tracker_id=ui_created['tracker_id'],section='Conversation')
                widget(at.text_area,'Seller reply text').set_value('Battery health 82%')
                widget(at.button,'Record reply and reassess').click().run()
                assert not at.exception,[e.value for e in at.exception]
                clean(at)
                ui=next(r for r in c.get('/trackers').json() if r['listing_id']=='ui-'+suffix)
                assert ui['status']=='DECLARED_UNSUITABLE' and len(ui['replies'])==1
                assert len(at.dataframe)>=2
            report['checks']['streamlit_add_track_send_record_reply_and_decision']=True
            report['restart_expected']={'a_id':a['tracker_id'],'a_revision':a['revision'],'b_id':b['tracker_id'],'ui_id':ui['tracker_id'],
                'snapshot_sha256':a['snapshot_sha256'],'image_id':a['images'][0]['image_id'],'image_sha256':a['images'][0]['sha256']}
            if not args.external:
                api.terminate();api.wait(timeout=5)
                api=start('inspectbeforebuy_api.main:app',18100,ROOT/'services/api/.venv/bin/python','api')
                wait(env['API_URL']+'/health')
                verify_saved(report['restart_expected'])
                report['checks']['process_restart_records_history_and_images_preserved']=True
            report['status']='passed'
        except Exception as exc:
            report.update(status='failed',error=str(exc));raise
        finally:
            for p in processes:
                if p.poll() is None:p.terminate()
            for p in processes:
                try:p.wait(timeout=5)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            destination.parent.mkdir(parents=True,exist_ok=True)
            destination.write_text(json.dumps(report,indent=2)+'\n')
            print(json.dumps(report,indent=2))
    return 0


if __name__=='__main__':raise SystemExit(main())
