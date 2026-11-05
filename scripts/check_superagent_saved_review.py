import argparse
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_investigator_live import write
from scripts.check_purchase_goals_live import LedgerModel
from scripts.check_superagent_live import GLOBAL_LEDGER, ScenarioModel, configs, drain
from scripts.check_superagent_recovery_live import StoredGoalOnly
from test.test_purchase_goal_worker import MarketFixture

SOURCE_STATE = ROOT / 'test/output/super-agent-v2/recovery-live/correction_recovery/runtime'


def freeze(folder, fixture):
    files = [Path(__file__), *sorted((ROOT / 'contracts').glob('*.py')),
        *sorted((ROOT / 'services/api/src').rglob('*.py')), *sorted((ROOT / 'services/app/src').rglob('*.py'))]
    value = {'maximum_new_requests': 1, 'authorized_global_requests': 30, 'prior_requests': 25, 'fixture': fixture,
        'scope': 'Revalidate unchanged captured planner response 24; fresh reviewer on the same corrected evidence; no new goal or planner dispatch',
        'state_sha256': hashlib.sha256((SOURCE_STATE / 'tracking.sqlite3').read_bytes()).hexdigest(),
        'source_hashes': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        'gold': {'recommendation': True, 'new_planner_requests': 0, 'fresh_independent_approval': True}}
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'freeze.json'
    if path.exists() and json.loads(path.read_text()) != value:
        raise ValueError('saved_review_freeze_changed')
    if not path.exists():
        write(path, value)
    return value


def run(folder, fixture):
    freeze(folder, fixture)
    budget = None if fixture else ProviderBudget(GLOBAL_LEDGER, limit=30)
    before = 30 if fixture else budget.remaining
    destination = folder / 'runtime'
    shutil.copytree(SOURCE_STATE, destination)
    cfg = configs()
    allowance = {'used': 0, 'limit': 1}
    native = StagingModel() if fixture else LedgerModel(cfg['reviewer'], 'saved_correction_review:reviewer', folder, budget)
    sources = FixtureSources([])
    sources.capabilities = lambda: {'read_source': True, 'search_web': False, 'search_knowledge': False, 'search_community': False}
    worker = GoalWorker(Store(destination), goal_model=StoredGoalOnly(StagingModel.settings if fixture else cfg['goal']),
        planner_model=StoredGoalOnly(StagingModel.settings if fixture else cfg['planner']), reviewer_model=ScenarioModel(native, 'reviewer', allowance),
        market=MarketFixture((160,)), sources=sources)
    service, repo = GoalService(worker), worker.repo
    goal = repo.list('alice')[0]
    identity = goal['goal_id']
    candidate = repo.candidates('alice', identity)[0]
    original = service.detail('alice', identity, candidate['candidate_id'])['investigation']
    old_parent = len(repo.requests('alice', identity))
    service.action('alice', identity, {'event_id': 'revalidate-saved-planner-explanation', 'expected_revision': goal['revision'],
        'action': 'continue_candidate', 'candidate_id': candidate['candidate_id']})
    drain(worker)
    current = service.detail('alice', identity, candidate['candidate_id'])['investigation']
    final = service.view('alice', identity)
    checks = {'same_case_and_evidence': current['case_id'] == original['case_id'] and current['evidence'] == original['evidence'],
        'only_one_new_role_request': len(repo.requests('alice', identity)) - old_parent == 1,
        'fresh_independent_approval': current['result_fresh'] and (current.get('result', {}).get('review') or {}).get('decision') == 'APPROVE',
        'corrected_candidate_recommended': candidate['candidate_id'] in final['recommendations'],
        'admission_not_reset': final['allowances']['investigations_used'] == 1}
    result = {'checks': checks, 'passed': all(checks.values()), 'fixture': fixture,
        'maximum_new_requests': 1, 'actual_new_requests': 0 if fixture else before - budget.remaining,
        'remaining_global_requests': 30 if fixture else budget.remaining}
    write(folder / 'case.json', current)
    write(folder / 'final.json', final)
    write(folder / 'trace.json', worker.engine({'goal_id': identity, 'owner_id': 'alice'}).repo.trace(current['case_id']))
    write(folder / 'report.json', result)
    print(json.dumps(result))
    return int(not result['passed'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['freeze', 'run'])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--fixture', action='store_true')
    args = parser.parse_args()
    if args.mode == 'freeze':
        freeze(args.root, args.fixture)
    else:
        raise SystemExit(run(args.root, args.fixture))
