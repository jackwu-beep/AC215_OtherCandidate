import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

import httpx
from inspectbeforebuy_api.config_env import runtime_env
from inspectbeforebuy_api.object_storage import GoogleToken

SERVICES = ('run.googleapis.com', 'sqladmin.googleapis.com', 'storage.googleapis.com', 'cloudtasks.googleapis.com',
    'cloudscheduler.googleapis.com', 'secretmanager.googleapis.com', 'cloudbuild.googleapis.com', 'aiplatform.googleapis.com',
    'artifactregistry.googleapis.com', 'logging.googleapis.com', 'iam.googleapis.com', 'iamcredentials.googleapis.com')


def error_detail(response):
    if response.status_code == 200:
        return {}
    try:
        error = response.json().get('error', {})
        details = [d for d in error.get('details', []) if d.get('@type') == 'type.googleapis.com/google.rpc.ErrorInfo']
        value = {'status':error.get('status'),'reasons':[d['reason'] for d in details if d.get('reason')]}
        value['services'] = sorted({d.get('metadata',{}).get('service') for d in details if d.get('metadata',{}).get('service')})
        permissions = {d.get('metadata',{}).get('permission') for d in details if d.get('metadata',{}).get('permission')}
        permissions.update(re.findall(r"Permission '([a-zA-Z0-9_.]+)' denied",error.get('message','')))
        value['missing_permissions'] = sorted(permissions)
        return value
    except (ValueError,AttributeError,TypeError):
        return {'status':'unreadable_error_response'}


def check(project=None, region='us-central1', *, auth_mode=None, account=None, show_identity=False):
    env = runtime_env()
    project = project or env.get('LLM_GOOGLE_PROJECT') or env.get('GOOGLE_CLOUD_PROJECT')
    report = {'checked_at':datetime.now(timezone.utc).isoformat(),'region':region,'read_only': True, 'model_requests': 0, 'resources_created': 0, 'project_configured': bool(project),
        'inventory_checked':False,'enabled_services': [], 'missing_services': [], 'resource_access': {},'ready_for_resource_review':False}
    if not project:
        return {**report, 'error': 'project_not_configured'}
    try:
        from inspectbeforebuy_api.llm import ModelSettings
        settings = ModelSettings.from_env('goal')
        mode = auth_mode or ('gcloud_user' if settings.auth_mode == 'gcloud' else settings.auth_mode if settings.auth_mode in ('adc', 'metadata') else 'adc')
        selected_account = account or settings.google_account
        report['project_id'] = project
        report['authentication'] = {'mode':mode,'source':'cloud_sdk_account' if mode=='gcloud_user' else 'workload_identity' if mode=='metadata' else 'application_default_credentials'}
        if mode == 'adc' and show_identity:
            path = Path(env.get('GOOGLE_APPLICATION_CREDENTIALS') or Path.home()/'.config/gcloud/application_default_credentials.json')
            if path.is_file():
                credential = json.loads(path.read_text())
                report['authentication']['credential_type'] = credential.get('type')
                report['authentication']['credential_project'] = credential.get('project_id')
                if show_identity:
                    report['authentication']['principal'] = credential.get('client_email')
        elif mode == 'gcloud_user' and show_identity:
            report['authentication']['principal'] = selected_account or 'active Cloud SDK account'
        token = GoogleToken(mode, account=selected_account, command=settings.gcloud_command,
            credential_file=env.get('GOOGLE_APPLICATION_CREDENTIALS', ''), quota_project=project)()
        with httpx.Client(timeout=20, trust_env=False, headers={'Authorization': 'Bearer ' + token}) as client:
            enabled, page = set(), ''
            while True:
                response = client.get('https://serviceusage.googleapis.com/v1/projects/' + project + '/services', params={'filter': 'state:ENABLED', 'pageSize': 200,'pageToken':page})
                if response.status_code != 200:
                    return {**report, 'error': 'service_inventory_http_' + str(response.status_code),'inventory_error':error_detail(response)}
                enabled.update(s['config']['name'] for s in response.json().get('services', []))
                page = response.json().get('nextPageToken','')
                if not page:
                    break
            report['inventory_checked'] = True
            report['enabled_services'] = [s for s in SERVICES if s in enabled]
            report['missing_services'] = [s for s in SERVICES if s not in enabled]
            for name, url in [('cloud_run', 'https://run.googleapis.com/v2/projects/' + project + '/locations/' + region + '/services'),
                    ('cloud_sql', 'https://sqladmin.googleapis.com/sql/v1beta4/projects/' + project + '/instances'),
                    ('buckets', 'https://storage.googleapis.com/storage/v1/b?project=' + project),
                    ('tasks', 'https://cloudtasks.googleapis.com/v2/projects/' + project + '/locations/' + region + '/queues')]:
                response = client.get(url)
                key = 'services' if name == 'cloud_run' else 'queues' if name == 'tasks' else 'items'
                report['resource_access'][name] = {'http_status': response.status_code,
                    'count': len(response.json().get(key, [])) if response.status_code == 200 else None,**error_detail(response)}
        del token
    except Exception as error:
        report['error'] = type(error).__name__
    report['ready_for_resource_review'] = report['inventory_checked'] and not report.get('error') and not report['missing_services'] and len(report['resource_access']) == 4 and all(v['http_status'] == 200 for v in report['resource_access'].values())
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--project')
    parser.add_argument('--region',default='us-central1')
    parser.add_argument('--auth-mode',choices=('adc','gcloud_user','metadata'))
    parser.add_argument('--account')
    parser.add_argument('--show-identity',action='store_true')
    args = parser.parse_args()
    report = check(args.project,args.region,auth_mode=args.auth_mode,account=args.account,show_identity=args.show_identity)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2))
    print(json.dumps(report))
