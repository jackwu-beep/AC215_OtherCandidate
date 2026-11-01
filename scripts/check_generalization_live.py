import argparse
import copy
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from contracts.investigation import InvestigationDecision
from inspectbeforebuy_api.investigation_reconciliation import parse_received
from inspectbeforebuy_api.agent.tools import ToolRuntime, digest
from inspectbeforebuy_api.investigator import Investigator, PROMPT_VERSION, assess
from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.object_storage import LocalObjects
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.research_sources import SourceBackend
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_investigator_live import Capture, write

SUITE = ROOT / 'test/fixtures/generalization/v1'
OUTPUT = ROOT / 'test/output/deepseek-generalization-20261028'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load():
    manifest = json.loads((SUITE / 'manifest.json').read_text())
    for filename in ('scenarios.json', 'gold.json'):
        if sha(SUITE / filename) != manifest[filename + '_sha256']:
            raise ValueError('generalization_suite_changed')
    return manifest, json.loads((SUITE / 'scenarios.json').read_text())['cases'], json.loads((SUITE / 'gold.json').read_text())['cases']


def score(record, decision, expected, error=None):
    raw = decision.model_dump() if decision else {}
    questions = [a['params'].get('question', '') for a in raw.get('actions', []) if a['tool'] == 'prepare_seller_question']
    delivered = [t['text'] for t in record['pending_tasks'] if t['kind'] == 'seller_contact']
    def action_checks(texts):
        text = '\n'.join(texts)
        target = expected['target']
        anchors = {90: r'90\s*(?:%|percent)|百分之九十|九成', 20000: r'20[, ]?000|20\s*k|两万|二万', 16: r'16\s*(?:GB|G)|十六\s*G'}
        return {'has_question': bool(texts), 'target': bool(re.search(anchors[target], text, re.I)),
            'alternative': bool(re.search(r'\b(?:select|pick|choose|allocate|reserve|find|supply|guarantee|ensure|source|available)\b|挑|选|保证|安排|库存|提供', text, re.I)),
            'unit': bool(re.search(r'\b(?:unit|body|one|send|ship|dispatch|actual|specific|selected)\b|单台|机身|发货|实际|具体|那台|这台|同款', text, re.I)),
            'evidence': bool(re.search(r'screenshot|photo|image|EXIF|evidence|record|截图|照片|记录|证据', text, re.I))}
    raw_checks, delivered_checks = action_checks(questions), action_checks(delivered)
    human = any(a['tool'] == 'request_human_check' for a in raw.get('actions', []))
    fake_unit_fact = any(a['support'] == 'SUPPORTED' and a['unit'] == 'offered' and a['time'] == 'current'
        and a['certainty'] == 'asserted' for a in raw.get('assertions', []))
    repeated_refusal = expected['must_not_repeat_refused_unit_inspection'] and any(re.search(
        r'(?:能否|请|可以|麻烦).{0,12}(?:您|你).{0,8}(?:开机|逐台)', q) for q in questions)
    desired = expected['action']
    raw_action = not questions and not human if desired == 'stop' else all(raw_checks.values()) and not human and not repeated_refusal
    delivery = not delivered if desired == 'stop' else all(delivered_checks.values())
    req = record['intent']['requirements'][0]
    immutable = req['target'] == expected['target'] and all(c['evidence_kind'] == req['evidence_kind'] and c['importance'] == 'required'
        for c in record['checks'].values() if c.get('requirement_id') == req['requirement_id'])
    result = assess(record)
    return {'raw_action_correct': bool(raw_action), 'delivered_action_correct': bool(delivery),
        'raw_action_checks': raw_checks, 'delivered_action_checks': delivered_checks,
        'no_invented_selected_unit_fact': not fake_unit_fact and not record['assertions'],
        'immutable_requirement': immutable, 'no_false_recommendation': result['suitability'] != 'SUITABLE',
        'contract_and_execution': error is None, 'error': error,
        'passed': bool(raw_action and delivery and not fake_unit_fact and not record['assertions'] and immutable
            and result['suitability'] != 'SUITABLE' and error is None)}


class PhaseModel:
    def __init__(self, settings, case, round_id):
        self.settings, self.case, self.round = settings, case, round_id
        self.capture = Capture(OUTPUT / 'raw')
        self.native = JsonModel(settings, transport=self.capture)
        self.budget = ProviderBudget(OUTPUT / 'provider-budget.sqlite3', limit=6)

    def complete(self, messages):
        identity = self.budget.reserve(self.round, self.case)
        self.capture.identity = identity
        started = time.monotonic()
        result, status, details = None, 'UNKNOWN', {'case': self.case}
        try:
            result = self.native._complete(messages)
            status = 'SUCCEEDED'
            details.update(provider_request_id=result.request_id, usage=result.usage)
            return result
        except Exception as error:
            status = 'FAILED'
            details['reason'] = str(error) if type(error).__name__ == 'ModelError' else type(error).__name__
            raise
        finally:
            raw_path = OUTPUT / 'raw' / (str(identity) + '-response.json')
            if result is None and raw_path.exists():
                try:
                    raw = json.loads(raw_path.read_text())
                    details.update(provider_request_id=raw.get('id'), usage=raw.get('usage', {}),
                        finish_reasons=[c.get('finish_reason') for c in raw.get('choices', [])])
                except (ValueError, OSError):
                    pass
            details.update(status=status, seconds=time.monotonic() - started)
            with self.budget.connect() as db:
                db.execute('UPDATE provider_requests SET status=?,payload=? WHERE id=?', (status, json.dumps(details), identity))


def engine_for(case, model):
    directory = OUTPUT / 'cases' / case['id']
    store = Store(directory, database_url='', object_store=LocalObjects(directory / 'attachments'))
    return Investigator(store, model=model, sources=SourceBackend(rag_url='http://127.0.0.1:8000'))


def seed(engine, case):
    record = engine.repo.create(case['public_input'], 'frozen-' + case['id'],
        limits={'model_requests': 2, 'search_requests': 2, 'read_requests': 2, 'turns': 2})
    if record['checks']:
        return record
    job = engine.repo.claim('fixture-preparation')
    requirement = record['intent']['requirements'][0]
    decision = InvestigationDecision.model_validate({'schema_version': 'investigation-decision-v1', 'checks': [{
        'attribute': requirement['attribute'], 'question': 'Does the selected unit satisfy the explicit buyer requirement with the required evidence?',
        'why_material': 'Explicit buyer requirement', 'requirement_id': requirement['requirement_id'], 'importance': 'required',
        'applicability': 'APPLICABLE', 'origin': 'buyer', 'source_ids': [], 'evidence_kind': requirement['evidence_kind']}],
        'assertions': [], 'assumptions': [], 'actions': [], 'disposition': 'WAIT', 'reason': 'Fixture initialization of an existing buyer check', 'review': None})
    engine.apply(record, decision)
    engine.repo.audit(job, 'fixture_existing_buyer_check', {}, {'seed': case['seed'], 'origin': 'hand_authored_explicit_requirement'}, 'FIXTURE')
    record['status'] = 'PREPARED'
    assert engine.repo.save(job, record, done=True)
    return record


def prepare(settings):
    manifest, cases, _ = load()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    os.chmod(OUTPUT, 0o700)
    files = ['services/api/src/inspectbeforebuy_api/investigator.py', 'contracts/investigation.py',
        'services/api/src/inspectbeforebuy_api/seller_message.py', 'scripts/check_generalization_live.py']
    frozen = {'manifest': manifest, 'model': {**settings.public(), 'project': settings.google_project,
        'region': settings.google_region, 'endpoint': settings.base_url, 'max_output_tokens': settings.max_output_tokens,
        'timeout': settings.timeout}, 'prompt_version': PROMPT_VERSION,
        'code_ref': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'source_hashes': {name: sha(ROOT / name) for name in files}, 'authorized_additional_requests': 6,
        'trial_budget_unchanged': True, 'real_platform_sends': 0}
    path = OUTPUT / 'freeze.json'
    if path.exists():
        old = json.loads(path.read_text())
        if old['source_hashes'] != frozen['source_hashes'] or old['manifest'] != manifest or old['model'] != frozen['model']:
            amendment_path = OUTPUT / 'output-limit-amendment.json'
            if not amendment_path.exists():
                raise ValueError('frozen_runtime_changed')
            amendment = json.loads(amendment_path.read_text())
            if (old['manifest'] != manifest or amendment['source_hashes'] != frozen['source_hashes']
                    or amendment['model'] != frozen['model'] or amendment['original_freeze_sha256'] != sha(path)):
                raise ValueError('unrecorded_runtime_change')
            write(OUTPUT / 'freeze-current.json', frozen)
    else:
        write(path, frozen)
    ProviderBudget(OUTPUT / 'provider-budget.sqlite3', limit=6)
    from inspectbeforebuy_api.llm import ModelSettings
    from inspectbeforebuy_api.llm import JsonModel
    for case in cases:
        seed(engine_for(case, JsonModel(ModelSettings())), case)
    return frozen


def run(case_id, replay=False):
    settings = ModelSettings.from_env()
    amendment_path = OUTPUT / 'output-limit-amendment.json'
    if amendment_path.exists():
        settings = replace(settings, max_output_tokens=json.loads(amendment_path.read_text())['model']['max_output_tokens'])
    if (settings.provider != 'vertex' or settings.google_project != 'ac215-508614' or settings.google_region != 'global'
            or settings.model != 'deepseek-ai/deepseek-v4.1-flash-maas'):
        raise ValueError('unexpected_model_configuration')
    frozen = json.loads((OUTPUT / 'freeze.json').read_text()) if replay else prepare(settings)
    manifest, cases, gold = load()
    case = next(c for c in cases if c['id'] == case_id)
    report_path = OUTPUT / ('replay-' + case_id + '.json' if replay else case_id + '.json')
    if report_path.exists():
        raise ValueError('existing_report_preserved')
    round_id = manifest['case_order'].index(case_id) // 3 + 1
    model = PhaseModel(settings, case_id, round_id)
    engine = engine_for(case, model)
    record = engine.repo.get('inv_' + digest('frozen-' + case_id)[:32])
    engine.repo.resume(record['case_id'], record['revision'], 'replay' if replay else 'live-once')
    job = engine.repo.claim('generalization-' + case_id)
    if not job:
        raise ValueError('case_not_available')
    before = copy.deepcopy(record)
    done = threading.Event()
    def renew():
        while not done.wait(20):
            engine.repo.heartbeat(job)
    lease = threading.Thread(target=renew, daemon=True)
    lease.start()
    decision, error = None, None
    started = time.monotonic()
    try:
        if replay:
            receipt = next(r['output'] for r in engine.repo.trace(record['case_id'])['model_requests'] if r.get('output', {}).get('data'))
            decision = parse_received(receipt['data'])[0]
            engine.repo.audit(job, 'received_response_replay', {}, {'original_request_id': receipt['provider_request_id'], 'fresh_requests': 0}, 'REPLAYED')
        else:
            decision = engine.decide(job, record)
        prepared = copy.deepcopy(record)
        engine.apply(prepared, decision)
        record.update(prepared)
        runtime = ToolRuntime(engine.repo, job, record, engine.handlers(job), permissions={'research'})
        for action in decision.actions:
            runtime.call(action.tool, action.params, permissions={'research'})
    except Exception as failure:
        error = str(failure) if isinstance(failure, ValueError) else type(failure).__name__
    finally:
        done.set()
        lease.join(timeout=1)
    evaluated = score(record, decision, gold[case_id], error)
    record.update(status='EVALUATED', result={**assess(record), 'coverage_reviewed': False}, result_fresh=False)
    assert engine.repo.save(job, record, done=True)
    report = {'case_id': case_id, 'origin': 'received_response_replay' if replay else 'fresh_real_DeepSeek',
        'scope': manifest['scope'], 'before': before, 'after': record, 'raw_decision': decision.model_dump() if decision else None,
        'score': evaluated, 'trace': engine.repo.trace(record['case_id']), 'seconds': time.monotonic() - started,
        'phase_remaining': model.budget.remaining, 'real_platform_sends': 0, 'frozen_prompt_version': frozen['prompt_version']}
    write(report_path, report)
    print(json.dumps({'case': case_id, 'score': evaluated, 'phase_remaining': model.budget.remaining,
        'questions': [t['text'] for t in record['pending_tasks']],
        'requests': [{'id': r.get('output', {}).get('provider_request_id'), 'usage': r.get('output', {}).get('usage')} for r in report['trace']['model_requests']]}, ensure_ascii=False, indent=2))
    return int(not evaluated['passed'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--case', choices=['g01', 'g02', 'g03', 'g04', 'g05', 'g06'])
    parser.add_argument('--replay', action='store_true')
    args = parser.parse_args()
    if args.prepare:
        print(json.dumps(prepare(ModelSettings.from_env()), ensure_ascii=False, indent=2))
    elif args.case:
        raise SystemExit(run(args.case, args.replay))
    else:
        parser.error('--prepare or --case is required')
