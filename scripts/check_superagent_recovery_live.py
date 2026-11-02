import argparse
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.llm import ModelError
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_investigator_live import write
from scripts.check_purchase_goals_live import LedgerModel
from scripts.check_superagent_live import GLOBAL_LEDGER, ScenarioModel, configs, drain
from test.test_purchase_goal_worker import MarketFixture


class StoredGoalOnly:
    def __init__(self, settings):
        self.settings = settings

    def complete(self, packet):
        raise ModelError('new_goal_dispatch_not_authorized_in_recovery')


def prepare(folder, fixture):
    sources = ['correction_and_injection', 'late_response_cancel']
    files = [Path(__file__), *sorted((ROOT / 'contracts').glob('*.py')),
        *sorted((ROOT / 'services/api/src').rglob('*.py')), *sorted((ROOT / 'services/app/src').rglob('*.py'))]
    data = {'maximum_new_requests': 3, 'caps': {'correction_recovery': 2, 'late_cancel_recovery': 1},
        'prior_global_requests': 23, 'global_authorization': 30, 'ledger': str(GLOBAL_LEDGER.relative_to(ROOT)), 'fixture': fixture,
        'scope': 'Unchanged failed native states cloned before repair; current corrected evidence and original goal output retained; not a fresh full rerun',
        'source_hashes': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        'saved_states': {name: hashlib.sha256((ROOT / 'test/output/super-agent-v2/live-r2' / name / 'runtime/tracking.sqlite3').read_bytes()).hexdigest() for name in sources},
        'gold': {'correction': 'fresh independent approval on unchanged corrected evidence', 'cancel': 'stored root reused; one late planner receipt saved; no result published'}}
    path = folder / 'freeze.json'
    folder.mkdir(parents=True, exist_ok=True)
    if path.exists() and json.loads(path.read_text()) != data:
        raise ValueError('recovery_freeze_changed')
    if not path.exists():
        write(path, data)
    return data


def run(folder, fixture):
    frozen = prepare(folder, fixture)
    budget = None if fixture else ProviderBudget(GLOBAL_LEDGER, limit=30)
    before = 30 if fixture else budget.remaining
    reports = []
    for original, label in [('correction_and_injection', 'correction_recovery'), ('late_response_cancel', 'late_cancel_recovery')]:
        output = folder / label
        output.mkdir(exist_ok=False)
        shutil.copytree(ROOT / 'test/output/super-agent-v2/live-r2' / original / 'runtime', output / 'runtime')
        allowance = {'used': 0, 'limit': frozen['caps'][label]}
        cfgs = configs()
        native = {'planner': StagingModel(), 'reviewer': StagingModel()} if fixture else {r: LedgerModel(cfgs[r], label + ':' + r, output, budget) for r in ('planner', 'reviewer')}
        models = {r: ScenarioModel(model, r, allowance) for r, model in native.items()}
        source = json.loads((ROOT / 'test/output/super-agent-v2/live-r2/official-source.json').read_text())
        sources = FixtureSources(source['sources'])
        sources.capabilities = lambda: {'read_source': True, 'search_web': False, 'search_knowledge': False, 'search_community': False}
        sources.read_source = lambda url: copy.deepcopy(source) if url == source['sources'][0]['url'] else {'sources': []}
        worker = GoalWorker(Store(output / 'runtime'), goal_model=StoredGoalOnly(StagingModel.settings if fixture else cfgs['goal']),
            planner_model=models['planner'], reviewer_model=models['reviewer'], market=MarketFixture((160,)), sources=sources)
        repo, service = worker.repo, GoalService(worker)
        goal = repo.list('alice')[0]
        identity = goal['goal_id']
        old_requests = len(repo.requests('alice', identity))
        checks = {}
        if label == 'correction_recovery':
            candidate = repo.candidates('alice', identity)[0]
            record = service.detail('alice', identity, candidate['candidate_id'])['investigation']
            evidence_before = copy.deepcopy(record['evidence'])
            repo.expand('alice', identity, 'explicit-recovery-allowance', goal['revision'], {**goal['limits'], 'model_requests': goal['limits']['model_requests'] + 2})
            service.action('alice', identity, {'event_id': 'continue-saved-correction', 'expected_revision': repo.get('alice', identity)['revision'],
                'action': 'continue_candidate', 'candidate_id': candidate['candidate_id']})
            drain(worker)
            final = service.view('alice', identity)
            current = service.detail('alice', identity, candidate['candidate_id'])['investigation']
            checks = {'same_case': current['case_id'] == record['case_id'], 'unchanged_evidence': current['evidence'] == evidence_before,
                'fresh_independent_approval': current['result_fresh'] and (current.get('result', {}).get('review') or {}).get('decision') == 'APPROVE',
                'corrected_candidate_recommended': candidate['candidate_id'] in final['recommendations'],
                'no_admission_refund': final['allowances']['investigations_used'] == 1}
            write(output / 'case.json', current)
        else:
            service.action('alice', identity, {'event_id': 'pause-after-root-rejection', 'expected_revision': goal['revision'], 'action': 'pause'})
            service.action('alice', identity, {'event_id': 'reuse-saved-root', 'expected_revision': repo.get('alice', identity)['revision'], 'action': 'resume'})
            drain(worker, discovery_only=True)
            current = service.view('alice', identity)
            checks['root_reused_without_new_dispatch'] = len(repo.requests('alice', identity)) == old_requests and bool(current.get('plan'))
            checks['explanation_shortened_only'] = (current.get('plan') or {}).get('rationale', '').endswith('[shortened]')
            world = json.loads((ROOT / 'test/output/super-agent-v2/live-r2/freeze.json').read_text())
            for candidate in current['candidates']:
                evidence = copy.deepcopy(world['world']['evidence']) + [copy.deepcopy(world['positive_inspection'])]
                for entry in evidence:
                    entry['subject'] = candidate['item_id']
                    if entry['attribute'] == 'total_price_usd':
                        entry.update(value=160, text='Buyer confirmed this offered unit price USD 160 including shipping before tax.')
                service.evidence('alice', identity, candidate['candidate_id'], {'event_id': 'proof-' + candidate['candidate_id'],
                    'expected_revision': repo.get('alice', identity)['revision'], 'evidence': evidence})
            def cancel():
                service.action('alice', identity, {'event_id': 'cancel-during-planner', 'expected_revision': repo.get('alice', identity)['revision'], 'action': 'cancel'})
            models['planner'].before = cancel
            drain(worker)
            final = service.view('alice', identity)
            checks['late_planner_receipt_retained'] = any(r['config']['role'] == 'planner' and r['status'] == 'SUCCEEDED' for r in repo.requests('alice', identity))
            checks['cancelled_without_published_result'] = final['lifecycle'] == 'CANCELLED' and not final['recommendations']
        write(output / 'final.json', final)
        write(output / 'requests.json', repo.requests('alice', identity))
        report = {'scenario': label, 'fixture': fixture, 'checks': checks, 'passed': all(checks.values()), 'new_model_attempts': allowance['used']}
        write(output / 'report.json', report)
        reports.append(report)
        print(json.dumps(report), flush=True)
    result = {'results': reports, 'passed': all(r['passed'] for r in reports), 'actual_new_requests': 0 if fixture else before - budget.remaining,
        'remaining_global_authorization': 30 if fixture else budget.remaining}
    write(folder / 'report.json', result)
    return int(not result['passed'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['freeze', 'run'])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--fixture', action='store_true')
    args = parser.parse_args()
    if args.mode == 'freeze':
        print(json.dumps(prepare(args.root, args.fixture)))
    else:
        raise SystemExit(run(args.root, args.fixture))
