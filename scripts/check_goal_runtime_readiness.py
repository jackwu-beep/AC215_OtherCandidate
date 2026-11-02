import argparse
import json
import os
from pathlib import Path

import httpx


def check(url, tokens, *, transport=None):
    results = {'scope': 'Read-only runtime readiness; not hosted identity, soak, restore or actual send acceptance',
        'model_requests_dispatched': 0, 'seller_messages_sent': 0, 'resources_created': 0}
    owners, goals = [], []
    with httpx.Client(base_url=url, timeout=15, trust_env=False, transport=transport) as client:
        for path in ('/health', '/ready'):
            response = client.get(path)
            response.raise_for_status()
            results[path[1:]] = response.json()
        for token in tokens:
            headers = {'Authorization': 'Bearer ' + token}
            identity = client.get('/v1/me', headers=headers)
            identity.raise_for_status()
            owners.append(identity.json()['owner_id'])
            response = client.get('/v1/goals', headers=headers)
            response.raise_for_status()
            goals.append([g['goal_id'] for g in response.json()])
        isolation = []
        for n, token in enumerate(tokens):
            for other, identities in enumerate(goals):
                if n == other:
                    continue
                for identity in identities:
                    response = client.get('/v1/goals/' + identity, headers={'Authorization': 'Bearer ' + token})
                    isolation.append(response.status_code == 404)
        results.update(distinct_owners=len(set(owners)), cross_owner_checks=len(isolation),
            cross_owner_denied=all(isolation), authenticated_clients=len(tokens))
    results['readiness_passed'] = (len(tokens) >= 3 and len(set(owners)) == len(tokens)
        and bool(isolation) and all(isolation) and results['ready'].get('ready') is True)
    results['hosted_acceptance_completed'] = False
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--api', required=True)
    parser.add_argument('--tokens-env', default='IBB_QUALITY_TRIAL_TOKENS')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    tokens = json.loads(os.environ[args.tokens_env])
    if not isinstance(tokens, list) or any(not isinstance(t, str) or len(t) < 32 for t in tokens):
        parser.error('supply distinct trial tokens through the named environment variable')
    report = check(args.api, tokens)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2))
    print(json.dumps(report))
    raise SystemExit(not report['readiness_passed'])
