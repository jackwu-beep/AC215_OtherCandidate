import argparse
import json
import os
from pathlib import Path

import httpx


def check(api, app, redirect, token, identity='', *, require_cloud=False, transport=None):
    headers={'X-IBB-User-Token':token}
    headers['Authorization']='Bearer '+(identity or token)
    checks=[]
    with httpx.Client(timeout=30,trust_env=False,follow_redirects=False,transport=transport) as client:
        def get(url, **values):
            response=client.get(url,**values)
            checks.append({'check':'http','status':response.status_code,'passed':response.status_code==200})
            response.raise_for_status()
            return response
        get(app.rstrip('/')+'/_stcore/health')
        get(redirect.rstrip('/')+'/health')
        landing=get(redirect.rstrip('/')+'/outbound')
        if 'location.hash' not in landing.text or 'no-store' not in landing.headers.get('cache-control',''):
            raise ValueError('redirect_landing_contract_missing')
        for path in ('/v1/goals','/internal/tick','/openapi.json'):
            response=client.get(redirect.rstrip('/')+path)
            if response.status_code!=404:
                raise ValueError('redirect_exposes_private_routes')
        ready=get(api.rstrip('/')+'/ready',headers=headers).json()
        account=get(api.rstrip('/')+'/v1/me',headers=headers).json()
        get(api.rstrip('/')+'/v1/goals',headers=headers)
        invalid=client.get(api.rstrip('/')+'/v1/goals',headers={**headers,'X-IBB-User-Token':'invalid-deployment-check-token','Authorization':'Bearer '+(identity or 'invalid-deployment-check-token')})
        if invalid.status_code!=401:
            raise ValueError('invalid_user_token_not_rejected')
        if require_cloud:
            if ready.get('database')!='postgres' or ready.get('artifacts')!='gcs':
                raise ValueError('durable_cloud_storage_not_configured')
            roles=account.get('model_roles',{})
            if set(roles)!={'goal','planner','reviewer'} or any(not v.get('configured') or v.get('mode')!='live' for v in roles.values()):
                raise ValueError('live_models_not_configured')
            if not account.get('marketplace_configured') or not account.get('investigation_enabled'):
                raise ValueError('investigation_not_enabled')
    return {'readiness_checks_passed':True,'cloud_storage_required':require_cloud,'checks':checks,
        'storage':ready,'models':account.get('model_roles'),'vision':account.get('vision'),
        'model_requests':0,'marketplace_requests':0,'seller_messages_sent':0,'cloud_resources_created':0,
        'hosted_journey_accepted':False,'manual_checks_remaining':['browser keeps purchase tab while opening eBay',
            'create and investigate a real goal with two separate users','closed-browser background progress',
            'worker replacement and persisted evidence','Cloud Logging and TF access','configured Vision endpoint prediction']}


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for key in ('api','app','redirect'):
        parser.add_argument('--'+key,required=True)
    parser.add_argument('--token-env',default='IBB_CHECK_USER_TOKEN')
    parser.add_argument('--id-token-env',default='IBB_CHECK_API_ID_TOKEN')
    parser.add_argument('--require-cloud',action='store_true')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists():
        parser.error('existing evidence is preserved; choose a new output path')
    token=os.getenv(args.token_env,'')
    if not token:
        parser.error('set the selected user token environment variable')
    try:
        report=check(args.api,args.app,args.redirect,token,os.getenv(args.id_token_env,''),require_cloud=args.require_cloud)
    except (httpx.HTTPError,ValueError) as error:
        report={'readiness_checks_passed':False,'error_type':type(error).__name__,'model_requests':0,'cloud_resources_created':0}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report))
    raise SystemExit(0 if report['readiness_checks_passed'] else 1)
