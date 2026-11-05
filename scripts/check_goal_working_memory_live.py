import argparse
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.ebay import normalize_item
from inspectbeforebuy_api.llm import ModelError
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources, source_card
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_purchase_goals_live import LedgerModel
from scripts.check_role_recall_live import scenario
from scripts.check_superagent_live import GLOBAL_LEDGER, configs, drain
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


def allowance():
    with sqlite3.connect('file:' + str(GLOBAL_LEDGER.resolve()) + '?mode=ro', uri=True) as db:
        total = db.execute('SELECT total_limit FROM provider_budget_policy WHERE id=1').fetchone()[0]
        used = db.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0]
    return {'authorized': total, 'used': used, 'remaining': max(0, total - used)}


def freeze(folder, *, fixture=False):
    files = [*sorted((ROOT / 'contracts').glob('*.py')), *sorted((ROOT / 'services/api/src').rglob('*.py')),
        *sorted((ROOT / 'services/app/src').rglob('*.py')), *sorted((ROOT / 'scripts').glob('*.py')),
        ROOT / 'test/test_purchase_goal_worker.py']
    world, observed, _ = scenario()
    source = ROOT / 'test/output/purchase-goals-live-20261101-r2/official-source.json'
    budget = None if fixture else allowance()
    data = {'maximum_provider_requests': 3, 'role_caps': {'goal': 1, 'planner': 1, 'reviewer': 1}, 'fixture': fixture,
        'automatic_retries': False, 'budget_before': budget, 'additional_requests_needed': 0 if fixture else max(0, 3 - budget['remaining']),
        'scope': 'Fresh native coordinator/planner/reviewer on a controlled restored goal. Listings, same-unit inspection observations and time are fixtures; not live-market recall or a real multi-week soak.',
        'scenario': {'old_budget_usd': 200, 'new_budget_usd': 180, 'positive_price_usd': 160,
            'excluded_price_usd': 250, 'later_price_usd': 190, 'positive_battery_pct': 93,
            'expected_recommendation_recall': 1.0, 'expected_precision': 1.0,
            'later_price_revokes_without_another_call': True},
        'world': world, 'battery_observation': observed,
        'official_source': {'sources': [source_card('https://example.com/fixture-spec', 'Synthetic model specification fixture: the model offers 128 GB storage.',
            kind='manufacturer_spec', model='iPhone 13', category='phone', origin='fixture')]} if fixture else json.loads(source.read_text()),
        'source_sha256': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        'roles': {role: config.execution_config() for role, config in configs().items()}}
    if fixture:
        data['official_source']['sources'][0]['retrieved_at'] = '2026-11-02T00:00:00+00:00'
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'freeze.json'
    if path.exists() and json.loads(path.read_text()) != data:
        raise ValueError('goal_memory_freeze_changed')
    if not path.exists():
        path.write_text(json.dumps(data, indent=2))
    return data


class Campaign:
    def __init__(self, folder, *, fixture, approved_extra=0):
        self.folder, self.fixture = Path(folder), fixture
        self.used = {'goal': 0, 'planner': 0, 'reviewer': 0}
        self.packets = []
        self.extra = None
        self.configs = configs()
        if not fixture:
            budget = allowance()
            if any(not c.configured or c.provider == 'offline' for c in self.configs.values()):
                raise ValueError('configured_native_models_required')
            if budget != {'authorized': 30, 'used': 28, 'remaining': 2} or approved_extra != 1:
                raise ValueError('three_call_campaign_needs_two_reserved_calls_and_one_explicitly_approved_extra')
            self.original = ProviderBudget(GLOBAL_LEDGER, limit=30)
            self.extra = ProviderBudget(self.folder / 'approved-extra-budget.sqlite3', limit=1)
            if self.extra.remaining != 1:
                raise ValueError('campaign_already_started_no_blind_retry')

    def model(self, role):
        campaign = self
        fixture_model = GoalFixture() if role == 'goal' else StagingModel()
        class Model:
            settings = fixture_model.settings if campaign.fixture else campaign.configs[role]
            def complete(self, packet):
                if campaign.used[role] >= 1:
                    raise ModelError('goal_memory_campaign_role_cap')
                campaign.used[role] += 1
                memory = json.loads(packet[-1]['content'])['goal_working_memory']
                campaign.packets.append({'role': role, 'context_id': memory['context_id'],
                    'requirements_revision': memory['requirements_revision'], 'focus_candidate_id': memory['focus_candidate_id']})
                if campaign.fixture:
                    return fixture_model.complete(packet)
                budget = campaign.original if campaign.original.remaining else campaign.extra
                return LedgerModel(campaign.configs[role], 'goal_working_memory:' + role, campaign.folder, budget).complete(packet)
        return Model()


def completion_checks(requests, *, revision, fixture, role_caps=None):
    rows = [r for r in requests if r['config']['requirements_revision'] == revision]
    caps = role_caps or {'goal': 1, 'planner': 1, 'reviewer': 1}
    completed = all(1 <= len(found := [r for r in rows if r['config']['role'] == role]) <= caps[role]
        and all(r['status'] == 'SUCCEEDED' for r in found) for role in ('goal', 'planner', 'reviewer'))
    return {'all_three_roles_succeeded': completed,
        'no_unresolved_provider_outcomes': all(r['status'] not in ('STARTED', 'UNKNOWN') for r in rows),
        'native_origin_confirmed': fixture or completed and all((r.get('output', {}).get('telemetry') or {}).get('origin') == 'live_provider'
            and (r.get('output', {}).get('telemetry') or {}).get('dispatched') is True for r in rows)}


def run(folder, *, fixture, approved_extra=0, campaign=None, frozen=None, before_price_change=None):
    folder = Path(folder)
    if (folder / 'runtime').exists():
        raise ValueError('goal_memory_campaign_runtime_must_be_new')
    frozen = frozen or freeze(folder, fixture=fixture)
    campaign = campaign or Campaign(folder, fixture=fixture, approved_extra=approved_extra)
    market = MarketFixture((160, 250))
    for snapshot in market.items.values():
        snapshot['raw'].update(title='Controlled inspected iPhone 13 128 GB', description=frozen['world']['product']['description'])
        snapshot['item'] = normalize_item(snapshot['raw'])
    source_rows = [{k: r[k] for k in ('url', 'text', 'title', 'kind', 'model', 'category', 'fresh') if k in r}
        for r in frozen['official_source']['sources']]
    worker = GoalWorker(Store(folder / 'runtime'), goal_model=GoalFixture(), planner_model=StagingModel(),
        reviewer_model=StagingModel(), market=market, sources=FixtureSources(source_rows))
    service, repo = GoalService(worker), worker.repo
    requirements = copy.deepcopy(frozen['world']['intent']['requirements'])
    for row in requirements:
        if row['attribute'] == 'total_price_usd':
            row['evidence_kind'] = 'seller_statement'
    goal = repo.create('memory-test-owner', {'event_id': 'memory', 'request': frozen['world']['intent']['use'],
        'category': 'phone', 'budget_scope': 'before_tax', 'is_simulated': True, 'requirements': requirements})
    identity = goal['goal_id']
    drain(worker)
    candidate = next(c for c in repo.candidates('memory-test-owner', identity) if c.get('case_id'))
    evidence = copy.deepcopy(frozen['world']['evidence']) + [copy.deepcopy(frozen['battery_observation'])]
    for entry in evidence:
        entry['subject'] = candidate['item_id']
    service.evidence('memory-test-owner', identity, candidate['candidate_id'], {'event_id': 'inspections',
        'expected_revision': repo.get('memory-test-owner', identity)['revision'], 'evidence': evidence})
    drain(worker)
    before = service.view('memory-test-owner', identity)
    if candidate['candidate_id'] not in before['recommendations']:
        raise ValueError('fixture_preparation_must_have_verified_positive')
    current = repo.get('memory-test-owner', identity)
    updated = [{**r, 'target': 180} if r['attribute'] == 'total_price_usd' else r for r in current['intent']['requirements']]
    repo.change('memory-test-owner', identity, 'lower-budget', current['revision'], current['request'].replace('USD 200', 'USD 180'), updated)
    for role in ('goal', 'planner', 'reviewer'):
        setattr(worker, ('goal_model' if role == 'goal' else role + '_model'), campaign.model(role))
    drain(worker)
    ready = service.view('memory-test-owner', identity)
    requests = repo.requests('memory-test-owner', identity)
    completion = completion_checks(requests, revision=2, fixture=fixture)
    positive = candidate['candidate_id'] in ready['recommendations']
    retained = service.detail('memory-test-owner', identity, candidate['candidate_id'])['investigation']
    (folder / 'ready.json').write_text(json.dumps(ready, indent=2))
    (folder / 'positive-case.json').write_text(json.dumps(retained, indent=2))
    edge_checks = before_price_change(worker, service, candidate, folder) if before_price_change else {}
    snapshot = market.items[candidate['item_id']]
    snapshot['raw']['price']['value'] = '190'
    snapshot['item'] = normalize_item(snapshot['raw'])
    service.action('memory-test-owner', identity, {'event_id': 'new-price', 'expected_revision': repo.get('memory-test-owner', identity)['revision'],
        'action': 'refresh_candidate', 'candidate_id': candidate['candidate_id']})
    drain(worker)
    final = service.view('memory-test-owner', identity)
    role_count_check = ({'roles_within_frozen_caps': all(1 <= campaign.used[r] <= cap for r, cap in campaign.role_caps.items())}
        if hasattr(campaign, 'role_caps') else {'all_three_roles_called_once': campaign.used == {'goal': 1, 'planner': 1, 'reviewer': 1}})
    checks = {**completion, **role_count_check, **edge_checks,
        'positive_recalled': positive, 'excluded_candidate_never_recommended': ready['recommendations'] == [candidate['candidate_id']],
        'independently_reviewed': bool((retained.get('result') or {}).get('coverage_reviewed')),
        'new_budget_preserved': next((r['target'] for r in (ready.get('intent') or {}).get('requirements', []) if r['attribute'] == 'total_price_usd'), None) == 180,
        'price_change_revokes': not final['recommendations'], 'fresh_memory_read_by_all_roles': all(p['requirements_revision'] == 2 for p in campaign.packets)}
    report = {'passed': all(checks.values()), 'checks': checks, 'fixture': fixture, 'scope': frozen['scope'],
        'recommendation_recall': 1.0 if positive else 0.0, 'precision': 1.0 if positive and checks['excluded_candidate_never_recommended'] else None,
        'provider_requests': 0 if fixture else campaign.provider_requests if hasattr(campaign, 'provider_requests') else allowance()['used'] - frozen['budget_before']['used'] + 1 - campaign.extra.remaining, 'role_calls': campaign.used,
        'original_allowance_after': None if fixture else allowance(),
        'role_receipts': [{'role': r['config']['role'], 'status': r['status'], 'request_id': r['request_id']}
            for r in requests if r['config']['requirements_revision'] == 2],
        'memory_contexts_consumed': campaign.packets, 'seller_messages': 0,
        'freeze_sha256': hashlib.sha256((folder / 'freeze.json').read_bytes()).hexdigest()}
    (folder / 'report.json').write_text(json.dumps(report, indent=2))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['freeze', 'fixture', 'live'])
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--approved-extra-requests', type=int, default=0, choices=[0, 1])
    args = parser.parse_args()
    result = freeze(args.output) if args.mode == 'freeze' else run(args.output, fixture=args.mode == 'fixture', approved_extra=args.approved_extra_requests)
    print(json.dumps({k: v for k, v in result.items() if k not in ('world', 'battery_observation', 'official_source', 'source_sha256', 'roles')}))
    raise SystemExit(0 if args.mode == 'freeze' or result['passed'] else 1)
