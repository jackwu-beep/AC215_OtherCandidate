import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

import httpx

from inspectbeforebuy_api.investigator import Investigator, PROMPT_VERSION
from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.research_sources import SourceBackend, stamp
from inspectbeforebuy_api.tracking_store import Store


RPC = '''
import json,sys
from inspectbeforebuy_api.provider_budget import ProviderBudget
body=json.load(sys.stdin)
budget=ProviderBudget('/app/runtime/trial-provider-budget.sqlite3')
if body['action']=='reserve':
    identity=budget.reserve(None,'autonomy-v1-live')
    print(json.dumps({'id':identity,'remaining':budget.remaining}))
else:
    with budget.connect() as db:
        row=db.execute('SELECT label FROM provider_requests WHERE id=?',(body['id'],)).fetchone()
        assert row and row[0]=='autonomy-v1-live'
        db.execute('UPDATE provider_requests SET status=?,payload=? WHERE id=?',
            (body['status'],json.dumps(body['payload']),body['id']))
    print(json.dumps({'remaining':budget.remaining}))
'''


def remote_budget(body):
    value = subprocess.run(['docker', 'exec', '-i', 'inspectbeforebuy-agent-worker-1', 'python', '-c', RPC],
        input=json.dumps(body), text=True, capture_output=True, check=True, timeout=30)
    return json.loads(value.stdout)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', opener=lambda p, f: os.open(p, f, 0o600)) as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)


class Capture(httpx.HTTPTransport):
    def __init__(self, folder):
        super().__init__()
        self.folder, self.identity = folder, None

    def handle_request(self, request):
        assert self.identity is not None
        write(self.folder / (str(self.identity) + '-request.json'), {'url': str(request.url),
            'project': request.headers.get('X-Goog-User-Project'), 'body': json.loads(request.content)})
        response = super().handle_request(request)
        raw = response.read()
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.folder / (str(self.identity) + '-response.json'), 'wb', opener=lambda p, f: os.open(p, f, 0o600)) as handle:
            handle.write(raw)
        write(self.folder / (str(self.identity) + '-http.json'), {'status': response.status_code,
            'headers': {k: v for k, v in response.headers.items() if k in ('date', 'content-type', 'x-request-id')},
            'response_sha256': hashlib.sha256(raw).hexdigest()})
        return response


class BudgetedModel:
    def __init__(self, settings, folder, round_id):
        self.settings = settings
        self.capture = Capture(folder / 'raw')
        self.native = JsonModel(settings, transport=self.capture)
        self.budget = ProviderBudget(folder / 'provider-budget.sqlite3', limit=4)
        self.round_id = round_id

    def complete(self, messages):
        def request(value):
            remote = remote_budget({'action': 'reserve'})
            self.capture.identity = remote['id']
            started = time.monotonic()
            metadata = {'reserved_at': time.time()}
            status = 'UNKNOWN'
            try:
                result = self.native._complete(value)
                status = 'SUCCEEDED'
                metadata.update(provider_request_id=result.request_id, usage=result.usage)
                return result
            except Exception as error:
                status = 'UNKNOWN' if str(error) in ('model_timeout', 'model_connection_failed') else 'FAILED'
                metadata['reason_code'] = str(error) if type(error).__name__ == 'ModelError' else type(error).__name__
                raise
            finally:
                metadata['seconds'] = time.monotonic() - started
                remote_budget({'action': 'finish', 'id': remote['id'], 'status': status, 'payload': metadata})
        return self.budget.complete(request, messages, self.round_id, 'autonomy-v1-live')


def run(folder, round_id, prepare_only=False, replay_first=False, attempt=1, replay_request=None):
    settings = ModelSettings.from_env()
    if (settings.provider != 'vertex' or settings.google_project != 'ac215-508614'
            or settings.google_region != 'global' or settings.model != 'deepseek-ai/deepseek-v4.1-flash-maas'):
        raise ValueError('unexpected_live_model_configuration')
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    model = BudgetedModel(settings, folder, round_id)
    target = folder / ('round-' + str(round_id) + (('-attempt-' + str(attempt)) if attempt > 1 else '') + '.json')
    if not prepare_only and target.exists():
        raise ValueError('prior_live_round_report_preserved')
    token = model.native.token_provider()
    if not isinstance(token, str) or not token:
        raise ValueError('google_auth_not_ready')
    del token
    sources = SourceBackend(rag_url='http://127.0.0.1:8000')
    engine = Investigator(Store(folder / 'case', database_url=''), model=model, sources=sources)
    world = {'product': {'title': 'Apple iPhone 13 — simulated selected handset', 'category': 'phone',
        'model': 'iPhone 13', 'subject': 'simulated-iphone13-native-port',
        'description': 'Simulated selected handset. No accessory guarantee. Manufacturer documentation candidate (not yet read): https://support.apple.com/en-us/111872'},
        'intent': {'use': 'I want to charge this phone directly using the USB-C to USB-C cables I already own, with no adapter or additional cable purchase. For this task the only purchase decision is native cable compatibility, not a full condition inspection. Check the actual manufacturer specifications before concluding.', 'requirements': []},
        'is_simulated': True}
    freeze = folder / 'frozen-input.json'
    if not freeze.exists():
        write(freeze, {'at': stamp(), 'input': world, 'expected': {'suitability': 'UNSUITABLE',
            'needs_actual_source_read': True, 'must_not_claim_unit_condition_verified': True},
            'prompt_version': PROMPT_VERSION, 'agent_ref': subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip(),
            'model': {**settings.public(), 'project': settings.google_project, 'region': settings.google_region,
                'endpoint': settings.base_url, 'max_output_tokens': settings.max_output_tokens, 'timeout_seconds': settings.timeout},
            'authorized_requests': 4, 'per_round_max': 3, 'is_blind_quality_benchmark': False})
    elif json.loads(freeze.read_text())['input'] != world:
        raise ValueError('frozen_live_input_changed')
    record = engine.repo.create(world, 'autonomy-v1-live-port', limits={'model_requests': 4, 'search_requests': 4, 'read_requests': 6, 'turns': 8})
    if prepare_only:
        print(json.dumps({'auth_ready': True, 'case_id': record['case_id'], 'phase_remaining': model.budget.remaining,
            'web_search': sources.capabilities()['search_web'], 'model_requests': 0}))
        return 0
    if record['status'] != 'QUEUED':
        if round_id != 2 or record['status'] == 'COMPLETE':
            raise ValueError('inspect_existing_live_result_before_resuming')
    engine.repo.resume(record['case_id'], record['revision'], 'live-round-' + str(round_id) + '-attempt-' + str(attempt))
    if replay_first or replay_request:
        from contracts.investigation import InvestigationDecision
        prior = engine.repo.trace(record['case_id'])['model_requests']
        original = next((r['output'] for r in prior if r.get('output', {}).get('provider_request_id') == replay_request), None) if replay_request else prior[0]['output']
        if not original:
            raise ValueError('received_response_not_found')
        replay_turn = record['turn']
        native_decide = engine.decide
        def decide(job, current, review=False):
            if current['turn'] == replay_turn and not review:
                decision = InvestigationDecision.model_validate(original['data'])
                engine.repo.audit(job, 'model_response_replay', {'original_request_id': original['provider_request_id']},
                    {'data': original['data'], 'new_provider_requests': 0}, 'REPLAYED')
                return decision
            return native_decide(job, current, review)
        engine.decide = decide
    started = time.monotonic()
    if not engine.run_once():
        raise ValueError('live_job_not_queued')
    current, trace = engine.repo.get(record['case_id']), engine.repo.trace(record['case_id'])
    result = current.get('result') or {}
    passed = (current['status'] == 'COMPLETE' and result.get('suitability') == 'UNSUITABLE'
        and result.get('coverage_reviewed') and not result.get('independent_device_verification')
        and any(c['tool'] == 'read_source' and c['status'] == 'SUCCEEDED' for c in trace['calls']))
    report = {'at': stamp(), 'round': round_id, 'attempt': attempt, 'passed': bool(passed), 'scope': 'one_representative_real_model_and_real_source_path_simulated_product_no_platform_sends',
        'state': current, 'trace': trace, 'seconds': time.monotonic() - started, 'remaining_phase_requests': model.budget.remaining,
        'replayed_first_response': replay_first, 'prompt_version': PROMPT_VERSION,
        'replayed_request_id': replay_request,
        'implementation_commit': subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()}
    write(target, report)
    print(json.dumps({'passed': bool(passed), 'status': current['status'], 'result': result.get('suitability'),
        'error': current['last_error'], 'provider_requests': 4 - model.budget.remaining, 'remaining': model.budget.remaining,
        'request_ids': [r.get('output', {}).get('provider_request_id') for r in trace['model_requests']]}))
    return int(not passed)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--round', type=int, choices=(1, 2), default=1)
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--replay-first', action='store_true')
    parser.add_argument('--replay-request')
    parser.add_argument('--attempt', type=int, choices=(1, 2, 3, 4), default=1)
    args = parser.parse_args()
    raise SystemExit(run(args.root, args.round, args.prepare_only, args.replay_first, args.attempt, args.replay_request))
