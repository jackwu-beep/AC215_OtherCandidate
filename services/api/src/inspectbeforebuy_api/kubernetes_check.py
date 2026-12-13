"""Read-only deployment smoke check, executed inside the private API Pod."""
import json
import os

import httpx

from .kubernetes_entry import configure


def check():
    configure('api')
    tokens = json.loads(os.environ['IBB_GOAL_USER_TOKENS'])
    if len(tokens) < 2:
        raise ValueError('deployment_check_requires_two_distinct_user_credentials')
    owners = []
    with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:
        api = 'http://127.0.0.1:8000'
        ready = client.get(api + '/ready')
        ready.raise_for_status()
        if ready.json().get('database') != 'postgres' or ready.json().get('artifacts') != 'gcs':
            raise ValueError('cloud_storage_not_configured')
        for token in list(tokens.values())[:2]:
            response = client.get(api + '/v1/me', headers={'X-IBB-User-Token': token})
            response.raise_for_status()
            value = response.json()
            if value.get('local_demo') or any(not role.get('configured') or role.get('mode') != 'live'
                    for role in value.get('model_roles', {}).values()) or len(value.get('model_roles', {})) != 3:
                raise ValueError('live_model_roles_not_configured')
            if not value.get('marketplace_configured') or not value.get('investigation_enabled'):
                raise ValueError('live_investigation_not_configured')
            owners.append(value['owner_id'])
        if len(set(owners)) != 2:
            raise ValueError('user_credentials_do_not_resolve_to_distinct_owners')
        invalid = client.get(api + '/v1/goals', headers={'X-IBB-User-Token': 'invalid-kubernetes-check-token'})
        if invalid.status_code != 401:
            raise ValueError('invalid_user_credential_accepted')
        worker_paused = None
        for service, url in [('worker', 'http://worker:8000/ready'), ('vision', os.environ['VISION_URL'] + '/ready'),
                             ('rag', os.environ['RAG_URL'] + '/ready')]:
            response = client.get(url)
            response.raise_for_status()
            if service == 'vision':
                expected = json.loads(os.environ['IBB_GOAL_VISION_MANIFEST_JSON'])['model_version']
                if response.json().get('model_version') != expected:
                    raise ValueError('deployed_vision_model_mismatch')
            if service == 'worker':
                worker_paused = response.json().get('paused')
    return {'passed': True, 'storage': 'postgres+gcs', 'distinct_users_checked': 2, 'vision_model': expected,
            'model_requests': 0, 'marketplace_requests': 0, 'seller_messages_sent': 0,
            'hosted_journey_accepted': False, 'worker_paused': worker_paused}


if __name__ == '__main__':
    try:
        report = check()
    except Exception as error:
        report = {'passed': False, 'error_type': type(error).__name__, 'model_requests': 0,
                  'marketplace_requests': 0, 'seller_messages_sent': 0}
    print(json.dumps(report))
    raise SystemExit(0 if report['passed'] else 1)
