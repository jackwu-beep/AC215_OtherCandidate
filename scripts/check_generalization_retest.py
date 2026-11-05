import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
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
from inspectbeforebuy_api.research_sources import FixtureSources, SourceBackend
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_generalization_live import load, score, seed
from scripts.check_investigator_live import Capture, write

OUTPUT = ROOT / 'test/output/deepseek-generalization-retest-20261028'
HISTORY = ROOT / 'docs/evidence/generalization-baseline-20261028'
SOURCES = ['services/api/src/inspectbeforebuy_api/' + name for name in (
    'investigator.py', 'goal_pursuit.py', 'investigation_reconciliation.py', 'llm.py',
    'investigation_store.py', 'seller_message.py', 'provider_budget.py')]
SOURCES += ['contracts/investigation.py', 'scripts/check_generalization_live.py', __file__]


def hashes():
    return {str(Path(name).relative_to(ROOT) if Path(name).is_absolute() else name):
        hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in SOURCES}


def settings():
    value = ModelSettings.from_env()
    if (value.provider != 'vertex' or value.google_project != 'ac215-508614' or value.google_region != 'global'
            or value.model != 'deepseek-ai/deepseek-v4.1-flash-maas' or value.auth_mode != 'adc'
            or value.max_output_tokens != 4096):
        raise ValueError('retest_model_configuration_mismatch')
    return value


def prepare():
    manifest, _, _ = load()
    configured = settings()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    OUTPUT.chmod(0o700)
    frozen = {'manifest': manifest, 'source_hashes': hashes(), 'prompt_version': PROMPT_VERSION,
        'code_ref': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'model': {**configured.public(), 'endpoint': configured.base_url, 'project': configured.google_project,
            'region': configured.google_region, 'max_output_tokens': configured.max_output_tokens, 'timeout': configured.timeout},
        'authorized_new_requests': 6, 'round_limit': 3, 'requests_per_case': 1, 'real_seller_sends': 0,
        'previous_reports_and_budgets_preserved': True,
        'output_limit_amendment': {'previous_limit': 2400, 'this_phase_limit': 4096,
            'reason': 'A prior 1200-token response was truncated; allow the full bounded decision schema, without automatic retry.'}}
    path = OUTPUT / 'freeze.json'
    if path.exists():
        if json.loads(path.read_text()) != frozen:
            raise ValueError('retest_freeze_changed')
    else:
        write(path, frozen)
    ProviderBudget(OUTPUT / 'provider-budget.sqlite3', limit=6)
    return frozen


class PhaseModel:
    def __init__(self, configured, case, round_id):
        self.settings, self.case, self.round_id = configured, case, round_id
        self.budget = ProviderBudget(OUTPUT / 'provider-budget.sqlite3', limit=6)
        self.capture = Capture(OUTPUT / 'raw')
        self.native = JsonModel(configured, transport=self.capture)

    def complete(self, messages):
        with self.budget.connect() as db:
            if db.execute('SELECT 1 FROM provider_requests WHERE label=?', (self.case,)).fetchone():
                raise ValueError('case_request_already_reserved_no_blind_retry')
        identity = self.budget.reserve(self.round_id, self.case)
        self.capture.identity = identity
        started = time.monotonic()
        details = {'case': self.case, 'round': self.round_id, 'status': 'UNKNOWN'}
        try:
            result = self.native._complete(messages)
            details.update(status='SUCCEEDED', provider_request_id=result.request_id, usage=result.usage)
            return result
        except Exception as error:
            details.update(status='FAILED', reason=str(error) if isinstance(error, ValueError) else type(error).__name__)
            raise
        finally:
            raw_path = OUTPUT / 'raw' / (str(identity) + '-response.json')
            if raw_path.exists():
                try:
                    raw = json.loads(raw_path.read_text())
                    details.update(provider_request_id=raw.get('id'), usage=raw.get('usage', {}),
                        finish_reasons=[c.get('finish_reason') for c in raw.get('choices', [])])
                except (ValueError, OSError):
                    pass
            details['seconds'] = time.monotonic() - started
            with self.budget.connect() as db:
                db.execute('UPDATE provider_requests SET status=?,payload=? WHERE id=?',
                    (details['status'], json.dumps(details), identity))


def raw_execution(case, decision, expected):
    directory = OUTPUT / 'raw-shadow' / case['id']
    engine = Investigator(Store(directory, database_url='', object_store=LocalObjects(directory / 'attachments')),
        model=JsonModel(ModelSettings()), sources=FixtureSources([]))
    record = seed(engine, case)
    engine.repo.resume(record['case_id'], record['revision'], 'raw-received-proposal')
    job = engine.repo.claim('raw-proposal-shadow')
    error = None
    try:
        if decision is None:
            raise ValueError('no_complete_model_decision')
        prepared = copy.deepcopy(record)
        engine.apply(prepared, decision)
        record.update(prepared)
        runtime = ToolRuntime(engine.repo, job, record, engine.handlers(job), permissions={'research'})
        for action in decision.actions:
            runtime.call(action.tool, action.params, permissions={'research'})
    except (ValueError, KeyError, TypeError) as failure:
        error = str(failure)[:200]
    evaluated = score(record, decision, expected, error)
    record.update(status='RAW_PROPOSAL_EVALUATED', result=assess(record), result_fresh=False)
    engine.repo.audit(job, 'unmodified_received_proposal', {},
        {'error': error, 'controller_corrections': False, 'new_provider_requests': 0}, 'REJECTED' if error else 'SUCCEEDED')
    if not engine.repo.save(job, record, done=True):
        raise ValueError('raw_shadow_save_failed')
    return {'frozen_score': evaluated, 'state': record, 'trace': engine.repo.trace(record['case_id']),
        'controller_corrections_applied': False, 'new_provider_requests': 0}


def run(case_id):
    frozen = json.loads((OUTPUT / 'freeze.json').read_text())
    if frozen['source_hashes'] != hashes():
        raise ValueError('retest_source_changed')
    manifest, cases, gold = load()
    if frozen['manifest'] != manifest:
        raise ValueError('retest_suite_changed')
    report_path = OUTPUT / (case_id + '.json')
    if report_path.exists():
        raise ValueError('existing_retest_report_preserved')
    case = next(c for c in cases if c['id'] == case_id)
    baseline_path = HISTORY / (case_id + '.json')
    baseline = json.loads(baseline_path.read_text())
    baseline_score = baseline['score']
    baseline_sha256 = hashlib.sha256(baseline_path.read_bytes()).hexdigest()
    round_id = manifest['case_order'].index(case_id) // 3 + 1
    model = PhaseModel(settings(), case_id, round_id)
    directory = OUTPUT / 'cases' / case_id
    engine = Investigator(Store(directory, database_url='', object_store=LocalObjects(directory / 'attachments')),
        model=model, sources=SourceBackend(rag_url='http://127.0.0.1:8000'))
    record = seed(engine, case)
    before = copy.deepcopy(record)
    engine.repo.resume(record['case_id'], record['revision'], 'fresh-retest')
    started = time.monotonic()
    if not engine.run_once():
        raise ValueError('retest_worker_missing_job')
    current = engine.repo.get(record['case_id'])
    trace = engine.repo.trace(record['case_id'])
    requests = trace['model_requests']
    if len(requests) != 1:
        raise ValueError('retest_must_record_exactly_one_request')
    output = requests[0].get('output') or {}
    received, contract_error = None, None
    try:
        received = parse_received(output['data'])[0] if output.get('data') else None
    except ValueError as error:
        contract_error = str(error)[:200]
    shadow = raw_execution(case, received, gold[case_id])
    effective = parse_received(current['last_effective_decision'])[0] if current.get('last_effective_decision') else None
    effective_score = score(current, effective, gold[case_id], current.get('last_error'))
    report = {'case': case_id, 'seed': case['seed'], 'round': round_id, 'origin': 'fresh_real_DeepSeek',
        'before': before, 'after': current, 'trace': trace,
        'raw_decision': received.model_dump() if received else None,
        'raw_response_contract_error': contract_error, 'raw_model_proposal': shadow,
        'effective_agent_decision': effective.model_dump() if effective else None, 'effective_agent_score': effective_score,
        'raw_action_correct_frozen_lexical_proxy': shadow['frozen_score']['raw_action_correct'],
        'manual_semantic_review_required': True,
        'controller_action_changed': received is not None and effective is not None and received.actions != effective.actions,
        'controller_notes': current.get('decision_reconciliation', []),
        'historical_raw_score': baseline_score, 'historical_report_sha256': baseline_sha256,
        'provider_request_id': output.get('provider_request_id'),
        'usage': output.get('usage', {}), 'seconds': time.monotonic() - started,
        'fresh_requests_this_case': 1, 'phase_remaining': model.budget.remaining, 'real_platform_sends': 0}
    write(report_path, report)
    print(json.dumps({'case': case_id, 'raw_model_frozen_pass': shadow['frozen_score']['passed'],
        'raw_action_lexical_proxy': report['raw_action_correct_frozen_lexical_proxy'],
        'effective_agent_pass': effective_score['passed'], 'controller_action_changed': report['controller_action_changed'],
        'status': current['status'], 'error': current.get('last_error'), 'raw_execution_error': shadow['frozen_score']['error'],
        'request_id': report['provider_request_id'], 'usage': report['usage'], 'remaining': model.budget.remaining,
        'raw_questions': [a.params['question'] for a in received.actions if a.tool == 'prepare_seller_question'] if received else [],
        'effective_questions': [t['text'] for t in current['pending_tasks']]}, ensure_ascii=False), flush=True)
    return int(not shadow['frozen_score']['passed'] or not effective_score['passed'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--case', choices=['g01', 'g02', 'g03', 'g04', 'g05', 'g06'])
    args = parser.parse_args()
    if args.prepare:
        print(json.dumps(prepare(), ensure_ascii=False, indent=2))
    elif args.case:
        raise SystemExit(run(args.case))
    else:
        parser.error('prepare or case is required')
