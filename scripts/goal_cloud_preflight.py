import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

import httpx
from inspectbeforebuy_api.config_env import runtime_env
from inspectbeforebuy_api.object_storage import GoogleToken

SERVICES = ('run.googleapis.com', 'sqladmin.googleapis.com', 'storage.googleapis.com', 'cloudtasks.googleapis.com',
    'cloudscheduler.googleapis.com', 'secretmanager.googleapis.com', 'cloudbuild.googleapis.com', 'aiplatform.googleapis.com')


def check():
    env = runtime_env()
    project = env.get('LLM_GOOGLE_PROJECT') or env.get('GOOGLE_CLOUD_PROJECT')
    report = {'read_only': True, 'model_requests': 0, 'resources_created': 0, 'project_configured': bool(project),
        'enabled_services': [], 'missing_services': list(SERVICES), 'resource_access': {}}
    if not project:
        return {**report, 'error': 'project_not_configured'}
    try:
        from inspectbeforebuy_api.llm import ModelSettings
        settings = ModelSettings.from_env('goal')
        mode = 'gcloud_user' if settings.auth_mode == 'gcloud' else settings.auth_mode if settings.auth_mode in ('adc', 'metadata') else 'adc'
        token = GoogleToken(mode, account=settings.google_account, command=settings.gcloud_command,
            credential_file=env.get('GOOGLE_APPLICATION_CREDENTIALS', ''), quota_project=project)()
        with httpx.Client(timeout=20, trust_env=False, headers={'Authorization': 'Bearer ' + token}) as client:
            response = client.get('https://serviceusage.googleapis.com/v1/projects/' + project + '/services', params={'filter': 'state:ENABLED', 'pageSize': 200})
            if response.status_code != 200:
                return {**report, 'error': 'service_inventory_http_' + str(response.status_code)}
            enabled = {s['config']['name'] for s in response.json().get('services', [])}
            report['enabled_services'] = [s for s in SERVICES if s in enabled]
            report['missing_services'] = [s for s in SERVICES if s not in enabled]
            for name, url in [('cloud_run', 'https://run.googleapis.com/v2/projects/' + project + '/locations/us-central1/services'),
                    ('cloud_sql', 'https://sqladmin.googleapis.com/sql/v1beta4/projects/' + project + '/instances'),
                    ('buckets', 'https://storage.googleapis.com/storage/v1/b?project=' + project),
                    ('tasks', 'https://cloudtasks.googleapis.com/v2/projects/' + project + '/locations/us-central1/queues')]:
                response = client.get(url)
                key = 'services' if name == 'cloud_run' else 'queues' if name == 'tasks' else 'items'
                report['resource_access'][name] = {'http_status': response.status_code,
                    'count': len(response.json().get(key, [])) if response.status_code == 200 else None}
        del token
    except Exception as error:
        report['error'] = type(error).__name__
    report['ready_for_resource_review'] = not report['missing_services'] and all(v['http_status'] == 200 for v in report['resource_access'].values())
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = check()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2))
    print(json.dumps(report))
