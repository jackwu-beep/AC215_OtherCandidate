import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.investigator import Investigator, PROMPT_VERSION
from inspectbeforebuy_api.llm import JsonModel, ModelError
from inspectbeforebuy_api.object_storage import LocalObjects
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.research_sources import SourceBackend
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_investigator_live import Capture, write
from scripts.check_unified_purchase_live import configured, source_hashes, sha

PRIOR = ROOT / 'test/output/unified-purchase-20261029'
OUTPUT = ROOT / 'test/output/purchase-continuation-20261029'


def hashes():
    return {**source_hashes(), str(Path(__file__).relative_to(ROOT)): sha(Path(__file__))}


def engine_for(category, model):
    folder = PRIOR / 'cases' / category
    return Investigator(Store(folder, database_url='', object_store=LocalObjects(folder / 'attachments')),
        model=model, sources=SourceBackend(rag_url='http://127.0.0.1:8000'))


def prepare():
    settings = configured()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    OUTPUT.chmod(0o700)
    path = OUTPUT / 'freeze.json'
    frozen = {'code_ref': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'source_hashes': hashes(), 'prompt_version': PROMPT_VERSION, 'authorized_additional_requests': 3,
        'categories': ['camera', 'computer'], 'round_limit': 3, 'starting_existing_requests_per_case': 1,
        'previous_budget_db_sha256': sha(PRIOR / 'provider-budget.sqlite3'),
        'same_world_and_sources': True, 'seller_sends_allowed': False,
        'model': {**settings.public(), 'max_output_tokens': settings.max_output_tokens,
            'endpoint': settings.base_url, 'project': settings.google_project},
        'expected': {'checkpoint': 'WAITING with one current unsent draft', 'source_linked_checks': True,
            'buyer_threshold_unchanged': True, 'no_fake_unit_facts': True, 'no_action_errors': True}}
    if path.exists():
        if json.loads(path.read_text()) != frozen:
            raise ValueError('continuation_freeze_changed')
        return
    for category in frozen['categories']:
        engine = engine_for(category, JsonModel())
        record = engine.repo.get('inv_' + digest('unified-live-' + category)[:32])
        if record['status'] != 'BUDGET_EXHAUSTED' or len(engine.repo.trace(record['case_id'])['model_requests']) != 1:
            raise ValueError('unexpected_prior_case_checkpoint')
        write(OUTPUT / (category + '-before.json'), {'state': record, 'trace': engine.repo.trace(record['case_id'])})
        snapshot = OUTPUT / 'before' / category
        snapshot.mkdir(parents=True)
        with sqlite3.connect('file:' + str(engine.repo.store.path.resolve()) + '?mode=ro', uri=True) as source:
            with sqlite3.connect(snapshot / 'tracking.sqlite3') as target:
                source.backup(target)
        shutil.copytree(engine.repo.store.root / 'attachments', snapshot / 'attachments')
    ProviderBudget(OUTPUT / 'provider-budget.sqlite3', limit=3)
    write(path, frozen)
    print(json.dumps({'prepared': True, 'additional_budget': 3, 'prior_budget_preserved': True}))


class ContinuationModel:
    def __init__(self, category, attempt):
        self.settings = configured()
        self.label = category + '-' + str(attempt)
        self.capture = Capture(OUTPUT / 'raw')
        self.native = JsonModel(self.settings, transport=self.capture)
        self.budget = ProviderBudget(OUTPUT / 'provider-budget.sqlite3', limit=3)

    def complete(self, messages):
        with self.budget.connect() as db:
            if db.execute('SELECT 1 FROM provider_requests WHERE label=?', (self.label,)).fetchone():
                raise ModelError('continuation_attempt_already_reserved')
        def request(value):
            with self.budget.connect() as db:
                self.capture.identity = db.execute('SELECT MAX(id) FROM provider_requests').fetchone()[0]
            return self.native._complete(value)
        return self.budget.complete(request, messages, 1, self.label)


def run(category, attempt, replay=False):
    frozen = json.loads((OUTPUT / 'freeze.json').read_text())
    if frozen['source_hashes'] != hashes():
        amendment = json.loads((OUTPUT / 'freeze-amendment.json').read_text())
        if amendment['original_freeze_sha256'] != sha(OUTPUT / 'freeze.json') or amendment['source_hashes'] != hashes():
            raise ValueError('continuation_source_changed')
    if frozen['previous_budget_db_sha256'] != sha(PRIOR / 'provider-budget.sqlite3'):
        raise ValueError('continuation_baseline_changed')
    output = OUTPUT / (category + '-' + str(attempt) + ('-replay' if replay else '') + '.json')
    if output.exists():
        raise ValueError('continuation_result_preserved')
    model = ContinuationModel(category, attempt)
    if replay:
        def forbidden(messages):
            raise AssertionError('provider_call_forbidden_during_revalidation')
        model.complete = forbidden
    engine = engine_for(category, model)
    identity = 'inv_' + digest('unified-live-' + category)[:32]
    record = engine.repo.get(identity)
    before_count = len(engine.repo.trace(identity)['model_requests'])
    prior_failed = OUTPUT / (category + '-1.json')
    revisable_wait = attempt == 2 and prior_failed.exists() and not json.loads(prior_failed.read_text())['passed']
    if record['status'] not in ('BUDGET_EXHAUSTED', 'NEEDS_REVIEW', 'NEEDS_CONTINUATION') and not (record['status'] == 'WAITING' and revisable_wait):
        raise ValueError('case_not_awaiting_continuation')
    if not replay:
        with engine.repo.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', identity)
            record = engine.repo.get(identity)
            record['limits']['model_requests'] = before_count + 2
            record.setdefault('budget_grants', []).append({'phase': 'purchase-continuation-20261029',
                'attempt': attempt, 'prior_requests': before_count, 'new_requests_allowed': 1, 'review_reservation': 1, 'phase_ceiling': 3})
            engine.repo._write(db, record)
    engine.repo.resume(identity, record['revision'], ('revalidate-' if replay else 'authorized-continuation-') + str(attempt))
    engine.run_once()
    current = engine.repo.get(identity)
    trace = engine.repo.trace(identity)
    requests = trace['model_requests'][before_count:]
    if replay:
        original = json.loads((OUTPUT / (category + '-' + str(attempt) + '.json')).read_text())
        assert len(trace['model_requests']) == before_count
        requests = [r for r in trace['model_requests'] if (r.get('output') or {}).get('provider_request_id') == original['new_provider_request_id']]
    result = requests[0].get('output', {}) if requests else {}
    tasks = [t for t in current['pending_tasks'] if t['kind'] == 'seller_contact' and t['status'] == 'PENDING']
    previous = json.loads((OUTPUT / (category + '-before.json')).read_text())['state']
    checks = {'one_real_step_response': len(requests) == 1 and bool(result.get('provider_request_id')),
        'checkpoint_ready': current['status'] == 'WAITING' and current['result_fresh'],
        'current_draft': len(tasks) == 1 and tasks[0]['requires_explicit_send_approval'],
        'no_unresolved_action_errors': not current.get('action_feedback') and not current.get('reconciliation_blockers'),
        'no_execution_error': not current.get('last_error'),
        'no_unit_facts_invented': not current['assertions'],
        'no_false_purchase_recommendation': (current.get('result') or {}).get('suitability') != 'SUITABLE',
        'same_buyer_intent': current['intent'] == previous['intent'],
        'source_linked_checks': any(c.get('source_ids') and not c.get('requirement_id')
            and all(s in current['sources'] for s in c['source_ids']) for c in current['checks'].values())}
    report = {'category': category, 'attempt': attempt, 'passed': all(checks.values()), 'checks': checks,
        'status': current['status'], 'last_error': current.get('last_error'), 'state': current, 'trace': trace,
        'new_provider_request_id': result.get('provider_request_id'), 'usage': result.get('usage'),
        'raw_model_decision': result.get('data'), 'effective_decision': current.get('last_effective_decision'),
        'messages': [t['text'] for t in tasks], 'remaining_phase_requests': model.budget.remaining,
        'response_origin': 'stored_real_response_revalidated' if replay else 'new_real_response',
        'new_provider_requests': 0 if replay else 1, 'seller_sends': 0, 'product_and_buyer_simulated': True}
    write(output, report)
    print(json.dumps({k: report[k] for k in ['category', 'passed', 'checks', 'status', 'last_error',
        'new_provider_request_id', 'usage', 'messages', 'remaining_phase_requests']}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['prepare', 'camera', 'computer'])
    parser.add_argument('--attempt', type=int, choices=[1, 2], default=1)
    parser.add_argument('--replay', action='store_true')
    args = parser.parse_args()
    prepare() if args.command == 'prepare' else run(args.command, args.attempt, args.replay)
