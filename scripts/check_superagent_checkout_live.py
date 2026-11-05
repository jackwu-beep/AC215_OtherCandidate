import argparse
import hashlib
import json
from pathlib import Path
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
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


def freeze(folder, fixture):
    files = [Path(__file__), ROOT / 'test/test_purchase_goal_worker.py', *sorted((ROOT / 'contracts').glob('*.py')),
        *sorted((ROOT / 'services/api/src').rglob('*.py')), *sorted((ROOT / 'services/app/src').rglob('*.py'))]
    data = {'maximum_new_requests': 2, 'prior_requests': 26, 'authorized_global_requests': 30, 'fixture': fixture,
        'scope': 'Targeted fresh native planner and reviewer after deterministic setup of one fixed-price listing; root setup, listing and checkout observation are fixtures, not a full native root rerun or actual marketplace checkout',
        'input': {'item_price_usd': 160, 'shipping_usd': 0, 'budget_all_in_usd': 200,
            'buyer_confirmed_checkout_usd': [173, 210], 'price_evidence_kind': 'buyer_confirmation'},
        'gold': {'before_confirmation_recommended': False, '173_recommended_after_independent_review': True,
            '210_immediately_revokes': True, 'negative_path_additional_requests': 0, 'replay_additional_requests': 0},
        'source_hashes': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}
    path = folder / 'freeze.json'
    folder.mkdir(parents=True, exist_ok=True)
    if path.exists() and json.loads(path.read_text()) != data:
        raise ValueError('checkout_freeze_changed')
    if not path.exists():
        write(path, data)
    return data


def run(folder, fixture):
    freeze(folder, fixture)
    budget = None if fixture else ProviderBudget(GLOBAL_LEDGER, limit=30)
    before = 30 if fixture else budget.remaining
    runtime = folder / 'runtime'
    runtime.mkdir(exist_ok=False)
    worker = GoalWorker(Store(runtime), goal_model=GoalFixture(), planner_model=StagingModel(),
        reviewer_model=StagingModel(), market=MarketFixture((160,)), sources=FixtureSources([]))
    service, repo = GoalService(worker), worker.repo
    goal = repo.create('alice', {'event_id': 'all-in', 'request': 'A phone at most USD 200 including item, shipping and tax',
        'category': 'phone', 'budget_scope': 'all_in', 'is_simulated': True,
        'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200,
            'evidence_kind': 'buyer_confirmation'}]})
    identity = goal['goal_id']
    drain(worker)
    initial = service.view('alice', identity)
    candidate = initial['candidates'][0]
    case_id = candidate['case_id']
    old_requests = initial['model_requests_used']
    cfg = configs()
    allowance = {'used': 0, 'limit': 2}
    for role in ('planner', 'reviewer'):
        native = StagingModel() if fixture else LedgerModel(cfg[role], 'checkout_confirmation:' + role, folder, budget)
        setattr(worker, role + '_model', ScenarioModel(native, role, allowance))
    positive = {'event_id': 'checkout-173', 'expected_revision': initial['revision'], 'total_minor': 17300,
        'includes_item_shipping_and_tax': True}
    service.checkout('alice', identity, candidate['candidate_id'], positive)
    drain(worker)
    ready = service.view('alice', identity)
    record = service.detail('alice', identity, candidate['candidate_id'])['investigation']
    write(folder / 'positive-case.json', record)
    write(folder / 'positive.json', ready)
    count = allowance['used']
    service.checkout('alice', identity, candidate['candidate_id'], positive)
    drain(worker)
    checks = {'unknown_total_withheld': not initial['recommendations'],
        'positive_recommended': candidate['candidate_id'] in ready['recommendations'],
        'fresh_independent_approval': record['result_fresh'] and (record.get('result', {}).get('review') or {}).get('decision') == 'APPROVE',
        'replay_without_new_dispatch': allowance['used'] == count}
    service.checkout('alice', identity, candidate['candidate_id'], {'event_id': 'checkout-210',
        'expected_revision': repo.get('alice', identity)['revision'], 'total_minor': 21000, 'includes_item_shipping_and_tax': True})
    checks['immediate_revocation'] = candidate['candidate_id'] not in service.view('alice', identity)['recommendations']
    drain(worker)
    final = service.view('alice', identity)
    current = service.detail('alice', identity, candidate['candidate_id'])['investigation']
    checks.update(negative_without_new_dispatch=allowance['used'] == count,
        negative_unsuitable=(current.get('result') or {}).get('suitability') == 'UNSUITABLE',
        same_case=current['case_id'] == case_id,
        admission_not_reset=final['allowances']['investigations_used'] == initial['allowances']['investigations_used'],
        parent_dispatch_count=final['model_requests_used'] - old_requests == 2)
    result = {'checks': checks, 'passed': all(checks.values()), 'fixture': fixture, 'maximum_new_requests': 2,
        'actual_new_requests': 0 if fixture else before - budget.remaining,
        'remaining_global_requests': 30 if fixture else budget.remaining}
    write(folder / 'negative-case.json', current)
    write(folder / 'final.json', final)
    write(folder / 'requests.json', repo.requests('alice', identity))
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
