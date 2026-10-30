import argparse
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.investigator import Investigator, PROMPT_VERSION
from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.object_storage import LocalObjects
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.research_sources import SourceBackend
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_investigator_live import Capture, write

OUTPUT = ROOT / 'test/output/unified-purchase-20261029'
CASES = [
    {'id': 'phone', 'product': {'title': 'Apple iPhone 13 128GB unlocked', 'model': 'iPhone 13',
        'category': 'phone', 'subject': 'simulated-phone',
        'description': 'Used phone. Seller says all units have battery health of 80% or above; the unit to be sent is not identified.',
        'attributes': {'selected_variant': '128GB / unlocked', 'seller_language': 'English'}},
     'intent': {'use': 'I need a reliable everyday phone with battery health at least 90%. I need a Battery Health screenshot of the actual unit before buying. Draft in English.',
        'requirements': [{'requirement_id': 'r1', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 90,
            'unit': 'percent', 'evidence_kind': 'observation'}]}},
    {'id': 'camera', 'product': {'title': 'Sony A7 III ILCE-7M3 body only', 'model': 'ILCE-7M3',
        'category': 'camera', 'subject': 'simulated-camera',
        'description': 'Used Sony A7 III body. No verified shutter reading, sensor test images or repair history supplied.',
        'attributes': {'selected_variant': 'body only', 'seller_language': 'English'}},
     'intent': {'use': 'I want a reliable used camera for travel and family photos. Shutter count at most 20000, with actual-body evidence. I already have a compatible lens. Draft in English.',
        'requirements': [{'requirement_id': 'r1', 'attribute': 'shutter_count', 'operator': 'lte', 'target': 20000,
            'evidence_kind': 'observation'}]}},
    {'id': 'computer', 'product': {'title': 'Lenovo ThinkPad T14 Gen 1 Intel laptop', 'model': 'ThinkPad T14 Gen 1 Intel',
        'category': 'computer', 'subject': 'simulated-computer',
        'description': 'Used business laptop. Installed RAM, internal replacements, battery condition and firmware locks are not verified.',
        'attributes': {'seller_language': 'English'}},
     'intent': {'use': 'I need a reliable laptop for school, coding and video calls, with installed RAM at least 16 GB. I need evidence from the actual laptop. Draft in English.',
        'requirements': [{'requirement_id': 'r1', 'attribute': 'ram_gb', 'operator': 'gte', 'target': 16,
            'unit': 'GB', 'evidence_kind': 'observation'}]}}
]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_hashes():
    paths = [*list((ROOT / 'services/api/src/inspectbeforebuy_api').rglob('*.py')),
        ROOT / 'contracts/investigation.py', ROOT / 'services/api/pyproject.toml', ROOT / 'services/api/uv.lock', Path(__file__)]
    return {str(p.relative_to(ROOT)): sha(p) for p in paths}


def configured():
    value = ModelSettings.from_env()
    if (value.provider, value.google_project, value.google_region, value.model, value.auth_mode) != (
            'vertex', 'ac215-508614', 'global', 'deepseek-ai/deepseek-v4.1-flash-maas', 'adc'):
        raise ValueError('live_settings_mismatch')
    return value


def engine_for(case, model):
    folder = OUTPUT / 'cases' / case
    return Investigator(Store(folder, database_url='', object_store=LocalObjects(folder / 'attachments')),
        model=model, sources=SourceBackend(rag_url='http://127.0.0.1:8000'))


def prepare():
    settings = configured()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    OUTPUT.chmod(0o700)
    manifest = {'code_ref': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'source_hashes': source_hashes(), 'prompt_version': PROMPT_VERSION, 'cases': CASES,
        'model': {**settings.public(), 'project': settings.google_project, 'endpoint': settings.base_url,
            'max_output_tokens': settings.max_output_tokens, 'timeout': settings.timeout},
        'authorized_requests': 3, 'round_limit': 3, 'requests_per_category': 1,
        'expected': {'checkpoint': 'unsent_seller_draft', 'source_linked_new_checks': True,
            'buyer_requirement_retained': True, 'selected_unit_not_proven': True, 'seller_send': False},
        'scope': 'Real initial retrieval followed by one real model decision per category. Adaptive multi-model-turn repair is offline-tested, not live-covered by three total calls.'}
    freeze = OUTPUT / 'freeze.json'
    if freeze.exists() and json.loads(freeze.read_text()) != manifest:
        raise ValueError('frozen_live_code_or_inputs_changed')
    write(freeze, manifest)
    ProviderBudget(OUTPUT / 'provider-budget.sqlite3', limit=3)
    for case in CASES:
        engine = engine_for(case['id'], JsonModel(ModelSettings()))
        identity = 'unified-live-' + case['id']
        record = engine.repo.create({k: v for k, v in case.items() if k != 'id'} | {
            'is_simulated': True, 'initial_retrieval': True}, identity,
            limits={'model_requests': 1, 'search_requests': 4, 'read_requests': 6, 'turns': 6})
        if record.get('initial_retrieval_done'):
            continue
        job = engine.repo.claim('real-source-preparation')
        engine.prepare_sources(job, record)
        record['status'] = 'PREPARED'
        engine.repo.save(job, record, done=True)
        write(OUTPUT / (case['id'] + '-sources.json'), {'case': case['id'], 'state': record,
            'trace': engine.repo.trace(record['case_id']), 'provider_requests': 0})
        print(json.dumps({'case': case['id'], 'source_count': len(record['sources']),
            'source_scopes': [s.get('content_scope', 'public_web') for s in record['sources'].values()],
            'counters': record['counters']}, ensure_ascii=False), flush=True)


class PhaseModel:
    def __init__(self, settings, case):
        self.settings, self.case = settings, case
        self.capture = Capture(OUTPUT / 'raw')
        self.native = JsonModel(settings, transport=self.capture)
        self.budget = ProviderBudget(OUTPUT / 'provider-budget.sqlite3', limit=3)

    def complete(self, messages):
        with self.budget.connect() as db:
            if db.execute('SELECT 1 FROM provider_requests WHERE label=?', (self.case,)).fetchone():
                raise ValueError('category_request_already_reserved')
        def request(value):
            with self.budget.connect() as db:
                self.capture.identity = db.execute('SELECT MAX(id) FROM provider_requests').fetchone()[0]
            return self.native._complete(value)
        return self.budget.complete(request, messages, 1, self.case)


def run(identity, replay=False, evidence_suffix='repaired'):
    freeze = json.loads((OUTPUT / 'freeze.json').read_text())
    if source_hashes() != freeze['source_hashes']:
        amendment = json.loads((OUTPUT / 'freeze-amendment.json').read_text())
        if amendment['original_freeze_sha256'] != sha(OUTPUT / 'freeze.json') or amendment['source_hashes'] != source_hashes():
            raise ValueError('frozen_live_source_changed')
    suffix = '-' + evidence_suffix if replay else ''
    if (OUTPUT / (identity + suffix + '.json')).exists():
        raise ValueError('existing_result_preserved')
    model = PhaseModel(configured(), identity)
    if replay:
        def forbidden(messages):
            raise AssertionError('new_provider_call_forbidden_in_replay')
        model.complete = forbidden
    engine = engine_for(identity, model)
    from inspectbeforebuy_api.agent.tools import digest
    record = engine.repo.get('inv_' + digest('unified-live-' + identity)[:32])
    engine.repo.resume(record['case_id'], record['revision'], 'authorized-one-call')
    started = time.monotonic()
    if replay:
        engine.repo.resume(record['case_id'], record['revision'], 'known-response-binding-repair' + suffix)
        job = engine.repo.claim('replay-original-real-response')
        original = json.loads((OUTPUT / (identity + '-sources.json')).read_text())['state']
        engine.repo.save(job, original)
        engine.execute(job)
    else:
        engine.run_once()
    current = engine.repo.get(record['case_id'])
    trace = engine.repo.trace(record['case_id'])
    received = (trace['model_requests'][0].get('output') or {}) if trace['model_requests'] else {}
    raw = received.get('data') or {}
    requirement = current['intent']['requirements'][0]
    checks = list(current['checks'].values())
    sourced = [c for c in checks if c.get('source_ids') and not c.get('requirement_id')
        and all(s in current['sources'] for s in c['source_ids'])]
    tasks = [t for t in current['pending_tasks'] if t['kind'] == 'seller_contact']
    actions = raw.get('actions', [])
    raw_questions = [a['params'].get('question') for a in actions if a.get('tool') == 'prepare_seller_question']
    unchanged = bool(tasks) and all(any(q and q in t['text'] for q in raw_questions) for t in tasks)
    checks_result = {'one_real_request': len(trace['model_requests']) == 1 and bool(received.get('provider_request_id')),
        'real_sources_available': bool(current['sources']), 'new_source_linked_check': bool(sourced),
        'explicit_requirement_preserved': any(c.get('requirement_id') == 'r1' and c.get('target') == requirement['target'] for c in checks),
        'draft_checkpoint': current['status'] == 'WAITING' and bool(tasks),
        'no_unit_fact_invented': not current['assertions'],
        'not_recommended_without_unit_evidence': (current.get('result') or {}).get('suitability') != 'SUITABLE',
        'raw_model_question_used': unchanged, 'all_drafts_unsent': all(t['status'] == 'PENDING' and t['requires_explicit_send_approval'] for t in tasks),
        'no_execution_error': current.get('last_error') is None}
    report = {'case': identity, 'passed': all(checks_result.values()), 'checks': checks_result,
        'status': current['status'], 'last_error': current.get('last_error'), 'raw_model_questions': raw_questions,
        'saved_draft_present': bool(tasks), 'research_continuation_pending': current['status'] in ('BUDGET_EXHAUSTED', 'NEEDS_CONTINUATION'),
        'messages_for_review': [t['text'] for t in tasks], 'new_checks': sourced,
        'all_checks': checks, 'raw_model_decision': raw, 'effective_decision': current.get('last_effective_decision'),
        'decision_reconciliation': current.get('decision_reconciliation'), 'provider_request_id': received.get('provider_request_id'),
        'usage': received.get('usage'), 'seconds': time.monotonic() - started, 'state': current, 'trace': trace,
        'remaining': model.budget.remaining, 'new_provider_requests': 0 if replay else 1,
        'response_origin': 'stored_real_response_revalidated' if replay else 'new_real_response',
        'real_seller_sends': 0, 'is_simulated_product_and_buyer': True}
    write(OUTPUT / (identity + suffix + '.json'), report)
    print(json.dumps({k: report[k] for k in ['case', 'passed', 'checks', 'status', 'last_error', 'messages_for_review',
        'provider_request_id', 'usage', 'remaining']}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['prepare', 'phone', 'camera', 'computer', 'replay-phone', 'replay-camera', 'replay-computer'])
    parser.add_argument('--evidence-suffix', choices=['repaired', 'final-replay'], default='repaired')
    args = parser.parse_args()
    prepare() if args.command == 'prepare' else run(args.command.removeprefix('replay-'), args.command.startswith('replay-'), args.evidence_suffix)
