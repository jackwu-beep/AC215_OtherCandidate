"""Integration check for a running Vision prediction API (Cloud Run or local).

Usage:
  python3 scripts/check_vision_deployment.py --url https://ibb-vision-xxxx.run.app --gcloud-token
  python3 scripts/check_vision_deployment.py --url http://127.0.0.1:8002

Exits 0 only if every check passes. Uses the standard library only.
"""
import argparse
import base64
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / 'services/app/src/inspectbeforebuy_app/demo_assets'
RESPONSE_FIELDS = {'image_id', 'image_sha256', 'scope', 'finding', 'model_score', 'score_type', 'probabilities',
                   'reason', 'model_version', 'dataset_version', 'head_sha256', 'backbone_sha256',
                   'preprocessing_version', 'threshold', 'execution_mode', 'independent_device_verification'}


def call(url, path, token=None, body=None, request_id=None):
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if request_id:
        headers['X-Request-ID'] = request_id
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url.rstrip('/') + path, data, headers, method='POST' if body is not None else 'GET')
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            status, payload, response_headers = response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        status, payload, response_headers = error.code, error.read(), error.headers
    try:
        parsed = json.loads(payload or b'null')
    except ValueError:
        parsed = None
    return status, parsed, response_headers, round((time.perf_counter() - started) * 1000)


def image(name):
    return base64.b64encode((DEMO / name).read_bytes()).decode()


def run_checks(url, token=None, evidence_dir=None):
    checks = []

    def check(name, passed, detail=None):
        checks.append({'check': name, 'passed': bool(passed), **({'detail': detail} if detail is not None else {})})

    status, body, _, _ = call(url, '/health', token)
    check('health returns 200', status == 200, status)
    status, body, _, _ = call(url, '/ready', token)
    check('model is ready', status == 200 and body.get('model_ready') is True, body)
    model_version = (body or {}).get('model_version')

    request_id = 'check-' + uuid4().hex
    status, body, headers, ms = call(url, '/predict', token, {'data_base64': image('screen_cracked.jpg'),
                                                             'image_id': 'check-cracked', 'view_type': 'front_screen'}, request_id)
    check('front-screen prediction returns 200', status == 200, status)
    body = body or {}
    if evidence_dir is not None:
        evidence_dir = Path(evidence_dir)
        evidence_dir.mkdir(parents=True, exist_ok=True)
        # Never retain the bearer token or the base64 payload in submission evidence.
        record = {'recorded_at': datetime.now(timezone.utc).isoformat(), 'method': 'POST',
                  'url': url.rstrip('/') + '/predict', 'http_status': status,
                  'request_id': request_id, 'input': 'screen_cracked.jpg / front_screen',
                  'response': body}
        (evidence_dir / 'api-response.json').write_text(json.dumps(record, indent=2) + '\n')
    check('response has the documented fields', set(body) == RESPONSE_FIELDS, sorted(set(body) ^ RESPONSE_FIELDS))
    check('finding is crack, no_crack or abstain', body.get('finding') in ('crack', 'no_crack', 'abstain'), body.get('finding'))
    check('classification has an uncalibrated score',
          body.get('finding') == 'abstain' or (isinstance(body.get('model_score'), float) and 0 <= body['model_score'] <= 1
                                               and body.get('score_type') == 'softmax_uncalibrated'))
    check('never claims device verification', body.get('independent_device_verification') is False)
    check('model version matches /ready', body.get('model_version') == model_version, body.get('model_version'))
    check('request ID is echoed for log lookup', headers.get('X-Request-ID') == request_id, headers.get('X-Request-ID'))
    # Time a small front-screen photo so the check measures the service, not the caller's upload speed
    # (the cracked demo photo is a 2.4 MB request body).
    status, body, _, ms = call(url, '/predict', token, {'data_base64': image('screen_intact.jpeg'), 'view_type': 'front_screen'})
    check('small-photo prediction under 10 s', status == 200 and body.get('finding') in ('crack', 'no_crack') and ms < 10000, ms)

    status, body, _, _ = call(url, '/predict', token, {'data_base64': image('screen_intact.jpeg'), 'view_type': 'back'})
    check('non-front view abstains', status == 200 and body.get('finding') == 'abstain'
          and body.get('reason') == 'front_screen_view_required' and body.get('model_score') is None, body and body.get('reason'))
    status, _, _, _ = call(url, '/predict', token, {'data_base64': '%not-base64%'})
    check('invalid base64 is rejected with 422', status == 422, status)
    status, _, _, _ = call(url, '/predict', token, {'data_base64': 'YQ==', 'unexpected': 1})
    check('unknown fields are rejected with 422', status == 422, status)
    return checks


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--url', default=os.getenv('VISION_URL'), required=os.getenv('VISION_URL') is None)
    parser.add_argument('--identity-token', default=os.getenv('VISION_IDENTITY_TOKEN'),
                        help='bearer token for an IAM-protected service (or set VISION_IDENTITY_TOKEN)')
    parser.add_argument('--gcloud-token', action='store_true', help='get a token with gcloud auth print-identity-token')
    parser.add_argument('--evidence-dir', type=Path, help='Save a sanitized real prediction response for submission')
    args = parser.parse_args(argv)
    token = args.identity_token
    if args.gcloud_token:
        token = subprocess.check_output(['gcloud', 'auth', 'print-identity-token'], text=True).strip()
    checks = run_checks(args.url, token, args.evidence_dir)
    passed = all(c['passed'] for c in checks)
    print(json.dumps({'url': args.url, 'passed': passed, 'checks': checks}, indent=2))
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
