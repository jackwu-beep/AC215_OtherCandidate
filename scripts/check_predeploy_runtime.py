import argparse
import base64
import hashlib
from io import BytesIO
import json
from pathlib import Path
import subprocess
import time

import httpx
from PIL import Image, ImageDraw


def run(output, project):
    if output.exists():
        raise ValueError('existing_acceptance_evidence_preserved')
    if not project.startswith('ibb-predeploy-'):
        raise ValueError('isolated_predeployment_project_required')
    api,worker,vision='http://127.0.0.1:18110','http://127.0.0.1:18111','http://127.0.0.1:18113'
    count=0
    with httpx.Client(timeout=30,trust_env=False) as client:
        def call(method,path,body=None,user='alice',status=200):
            response=client.request(method,api+path,json=body,headers={'Authorization':'Bearer '+('a' if user=='alice' else 'b')*40})
            if response.status_code!=status:
                raise AssertionError((method,path,response.status_code))
            return response.json()
        def health(base,path):
            until=time.monotonic()+90
            while time.monotonic()<until:
                try:
                    r=client.get(base+path)
                    if r.status_code==200:return r.json()
                except httpx.HTTPError:pass
                time.sleep(.5)
            raise TimeoutError('local_service_not_ready')
        health(api,'/ready');health(worker,'/health');health(vision,'/ready')
        requirement=lambda target:[{'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':target,'evidence_kind':'seller_statement'}]
        alice=call('POST','/v1/goals',{'event_id':'alice-goal','request':'A phone at most USD 200 before tax','requirements':requirement(200),'budget_scope':'before_tax','is_simulated':True},status=201)
        bob=call('POST','/v1/goals',{'event_id':'bob-goal','request':'A phone at most USD 180 before tax','requirements':requirement(180),'budget_scope':'before_tax','is_simulated':True},user='bob',status=201)
        identity=alice['goal_id'];other=bob['goal_id']
        call('GET','/v1/goals/'+identity,user='bob',status=404)
        self_headers={'x-ibb-internal-secret':'predeployment-internal-fixture-secret-only'}
        if client.post(worker+'/internal/step',json={'job_id':'gj_'+'0'*32}).status_code!=401:
            raise AssertionError('private_worker_not_protected')
        traces=lambda:[call('GET','/v1/goals/'+identity+'/trace'),call('GET','/v1/goals/'+other+'/trace',user='bob')]
        initial=traces()
        if any(t['requests'] for t in initial):raise AssertionError('get_dispatched_a_model')
        first=initial[0]['jobs'][0]['job_id']
        response=client.post(worker+'/internal/step',json={'job_id':first},headers=self_headers)
        response.raise_for_status();count+=1
        repeated=client.post(worker+'/internal/step',json={'job_id':first},headers=self_headers)
        if repeated.json()['processed']:raise AssertionError('duplicate_step_executed_twice')
        subprocess.run(['docker','compose','-p',project,'-f','config/compose.predeploy.yaml','restart','worker'],check=True,capture_output=True)
        health(worker,'/health')
        for _ in range(100):
            jobs=[j for t in traces() for j in t['jobs'] if j['status']=='QUEUED']
            if not jobs:break
            for job in jobs:
                response=client.post(worker+'/internal/step',json={'job_id':job['job_id']},headers=self_headers)
                response.raise_for_status();count+=1
        else:raise AssertionError('worker_never_reached_idle')
        current=call('GET','/v1/goals/'+identity)
        second=call('GET','/v1/goals/'+other,user='bob')
        positives=0
        for state,ceiling,expected_count in ((current,20000,2),(second,18000,1)):
            expected=set()
            for candidate in state['candidates']:
                facts=candidate['snapshot']['item']['listing_facts'];price,shipping=facts['item_price'],facts['shipping_price']
                if price['currency']=='USD' and shipping['currency']=='USD' and price['amount_minor']+shipping['amount_minor']<=ceiling:
                    expected.add(candidate['candidate_id'])
            if len(expected)!=expected_count or set(state['recommendations'])!=expected:
                raise AssertionError('controlled_recall_or_precision_failed')
            positives+=len(expected)
        candidate=current['recommendations'][0]
        image=Image.new('RGB',(240,400),(40,80,100));draw=ImageDraw.Draw(image);draw.rectangle((15,15,225,385),outline='white',width=3);draw.line((25,80,180,300),fill='white',width=2)
        data=BytesIO();image.save(data,format='PNG');raw=data.getvalue()
        path='/v1/goals/'+identity+'/candidates/'+candidate
        prediction=call('POST',path+'/inspect-photo',{'data_base64':base64.b64encode(raw).decode(),'view_type':'front_screen'})
        if prediction['image_sha256']!=hashlib.sha256(raw).hexdigest() or prediction['execution_mode']!='live' or prediction['evidence_scope']!='provisional_image_signal':
            raise AssertionError('real_vision_contract_failed')
        if call('GET','/v1/goals/'+identity)['recommendations']!=current['recommendations']:
            raise AssertionError('vision_changed_purchase_evidence')
        call('GET',path+'/photos/'+prediction['artifact_sha256'],user='bob',status=404)
        before=len(call('GET','/v1/goals/'+identity+'/trace')['requests'])
        with client.stream('GET',api+path+'/photos/'+prediction['artifact_sha256'],headers={'Authorization':'Bearer '+'a'*40}) as photo:
            if b''.join(photo.iter_bytes())!=raw:raise AssertionError('original_not_preserved')
        subprocess.run(['docker','compose','-p',project,'-f','config/compose.predeploy.yaml','stop','vision'],check=True,capture_output=True)
        call('POST',path+'/inspect-photo',{'data_base64':base64.b64encode(raw).decode(),'view_type':'front_screen'},status=503)
        after=call('GET','/v1/goals/'+identity)
        if after['recommendations']!=current['recommendations'] or len(call('GET','/v1/goals/'+identity+'/trace')['requests'])!=before:
            raise AssertionError('unavailable_vision_changed_goal_or_called_model')
        report={'passed':True,'database':health(api,'/ready')['database'],'two_owner_isolation':True,
            'private_worker_rejects_public_calls':True,'duplicate_step_no_second_execution':True,'worker_replaced_between_steps':True,
            'http_steps_delivered':count,'positive_recommendations':[len(current['recommendations']),len(second['recommendations'])],
            'controlled_quality':{'positive_denominator':positives,'recall':1.0,'precision':1.0,'missed_candidates':[],
                'false_recommendations':[],'scope':'Synthetic fixed-price fixtures only; not real-market recommendation quality'},
            'real_vision_prediction':{'finding':prediction['finding'],'model_version':prediction['model_version'],'image_hash_matches':True,'purchase_evidence_unchanged':True},
            'original_preserved':True,'other_owner_photo_rejected':True,'vision_failure_503_text_workflow_retained':True,
            'paid_llm_requests':0,'real_marketplace_requests':0,'seller_messages_sent':0,'cloud_resources_created':0,
            'scope':'Local Docker/PostgreSQL HTTP integration with synthetic goal/marketplace/LLM fixtures and actual frozen Vision inference; not real Cloud Tasks, IAM, GCS or market quality acceptance'}
    output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True);parser.add_argument('--project',required=True)
    args=parser.parse_args();run(args.output,args.project)
