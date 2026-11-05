import argparse
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.llm import ModelError
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker, goal_role_settings
from inspectbeforebuy_api.staging import StagingModel
from scripts import check_goal_working_memory_live as base
from scripts.check_purchase_goals_live import LedgerModel
from scripts.check_superagent_live import drain
from test.test_purchase_goal_worker import GoalFixture

LEDGER = ROOT / 'test/output/goal-working-memory-v2/provider-budget.sqlite3'
CAPS = {'goal': 1, 'planner': 1, 'reviewer': 3}


def budget_status():
    if not LEDGER.exists():
        return {'authorized': 5, 'used': 0, 'remaining': 5}
    with sqlite3.connect('file:' + str(LEDGER.resolve()) + '?mode=ro', uri=True) as db:
        limit = db.execute('SELECT total_limit FROM provider_budget_policy WHERE id=1').fetchone()[0]
        used = db.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0]
    return {'authorized': limit, 'used': used, 'remaining': max(0, limit - used)}


def freeze(folder, *, fixture):
    folder = Path(folder)
    frozen = base.freeze(folder / 'inputs', fixture=fixture)
    frozen['world']['evidence'] = [r for r in frozen['world']['evidence']
        if not (r['attribute'] == 'battery_health_pct' and r['kind'] == 'seller_statement')]
    frozen.update(campaign_version='goal-memory-five-v2', maximum_provider_requests=5, role_caps=CAPS,
        budget_before=None if fixture else budget_status(), additional_requests_needed=0,
        ledger=None if fixture else str(LEDGER.relative_to(ROOT)),
        prior_ledgers_are_immutable=True,
        roles={r: goal_role_settings(r).execution_config() for r in CAPS},
        source_policy='This controlled correction case uses same-unit observations; the optional seller battery claim is absent. Conflicting-source acceptance remains separate.',
        scope='Fresh native roles on one controlled phone goal, including budget change, negative observation, explicit correction and price refresh; simulated listings and observations, not market-wide quality or a real multi-week soak.')
    frozen['scenario'].update(negative_battery_pct=87, corrected_battery_pct=94,
        negative_observation_requires_withholding=True, corrected_observation_requires_positive_recall=True)
    path = folder / 'freeze.json'
    if path.exists() and json.loads(path.read_text()) != frozen:
        raise ValueError('five_call_freeze_changed')
    if not path.exists():
        path.write_text(json.dumps(frozen, indent=2))
    return frozen


class FiveCallCampaign:
    role_caps = CAPS

    def __init__(self, folder, *, fixture, approved_requests=0):
        self.folder, self.fixture = Path(folder), fixture
        self.used, self.packets = {role: 0 for role in CAPS}, []
        self.configs = {role: goal_role_settings(role) for role in CAPS}
        if not fixture:
            if approved_requests != 5:
                raise ValueError('explicit_five_request_authorization_required')
            if any(not c.configured or c.provider == 'offline' for c in self.configs.values()):
                raise ValueError('configured_native_models_required')
            self.budget = ProviderBudget(LEDGER, limit=5)
            if self.budget.remaining != 5:
                raise ValueError('five_call_campaign_already_started_no_blind_restart')

    @property
    def provider_requests(self):
        return 0 if self.fixture else 5 - self.budget.remaining

    def model(self, role):
        campaign = self
        fixture_model = GoalFixture() if role == 'goal' else StagingModel()
        class Model:
            settings = fixture_model.settings if campaign.fixture else campaign.configs[role]
            def complete(self, packet):
                if sum(campaign.used.values()) >= 5 or campaign.used[role] >= CAPS[role]:
                    raise ModelError('five_call_campaign_cap')
                campaign.used[role] += 1
                memory = json.loads(packet[-1]['content'])['goal_working_memory']
                campaign.packets.append({'role': role, 'context_id': memory['context_id'],
                    'requirements_revision': memory['requirements_revision'], 'focus_candidate_id': memory['focus_candidate_id']})
                if campaign.fixture:
                    return fixture_model.complete(packet)
                return LedgerModel(campaign.configs[role], 'goal_memory_v2:' + role, campaign.folder, campaign.budget).complete(packet)
        return Model()


def corrections(worker, service, candidate, folder):
    owner, identity = 'memory-test-owner', candidate['goal_id']
    current = service.view(owner, identity)
    if candidate['candidate_id'] not in current['recommendations']:
        return {'negative_observation_withheld': False, 'correction_recalled': False, 'corrections_used_review_only': False}
    planner_before = sum(r['config']['role'] == 'planner' and r['config']['requirements_revision'] == 2
        for r in worker.repo.requests(owner, identity))
    checks = {}
    owners = [worker.owner]
    for label, value in [('negative', 87), ('corrected', 94)]:
        worker = GoalWorker(worker.repo.store, goal_model=worker.goal_model, planner_model=worker.planner_model,
            reviewer_model=worker.reviewer_model, market=worker.market, sources=worker.sources)
        service = GoalService(worker)
        owners.append(worker.owner)
        record = service.detail(owner, identity, candidate['candidate_id'])['investigation']
        inactive = {i for e in record['evidence'] for i in e.get('supersedes', [])}
        old = [e['evidence_id'] for e in record['evidence'] if e['attribute'] == 'battery_health_pct'
            and e['kind'] == 'observation' and e['evidence_id'] not in inactive]
        service.evidence(owner, identity, candidate['candidate_id'], {'event_id': 'battery-' + label,
            'expected_revision': worker.repo.get(owner, identity)['revision'], 'evidence': [{
                'evidence_id': 'battery-' + label, 'attribute': 'battery_health_pct', 'value': value,
                'kind': 'observation', 'text': 'Correction of the earlier entry: the same offered unit Battery Health screen shows Maximum Capacity ' + str(value) + '%.',
                'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted', 'supersedes': old}]})
        drain(worker)
        view = service.view(owner, identity)
        case = service.detail(owner, identity, candidate['candidate_id'])['investigation']
        (Path(folder) / (label + '-case.json')).write_text(json.dumps(case, indent=2))
        (Path(folder) / (label + '-goal.json')).write_text(json.dumps(view, indent=2))
        approved = bool(case.get('result_fresh') and (case.get('result') or {}).get('coverage_reviewed')
            and (case.get('result') or {}).get('review', {}).get('decision') == 'APPROVE')
        if label == 'negative':
            checks['negative_observation_withheld'] = approved and candidate['candidate_id'] not in view['recommendations']
            checks['negative_supported_by_current_evidence'] = (case.get('result') or {}).get('suitability') == 'UNSUITABLE'
            if not checks['negative_observation_withheld']:
                checks['correction_recalled'] = False
                break
        else:
            checks['correction_recalled'] = approved and candidate['candidate_id'] in view['recommendations']
    planner_after = sum(r['config']['role'] == 'planner' and r['config']['requirements_revision'] == 2
        for r in worker.repo.requests(owner, identity))
    checks['corrections_used_review_only'] = planner_before == planner_after
    checks['new_workers_recovered_correction_context'] = len(owners) == 3 and len(set(owners)) == 3
    return checks


def run(folder, *, fixture, approved_requests=0):
    folder = Path(folder)
    if (folder / 'runtime').exists():
        raise ValueError('five_call_runtime_must_be_new')
    frozen = freeze(folder, fixture=fixture)
    campaign = FiveCallCampaign(folder, fixture=fixture, approved_requests=approved_requests)
    report = base.run(folder, fixture=fixture, campaign=campaign, frozen=frozen, before_price_change=corrections)
    with sqlite3.connect('file:' + str((folder / 'runtime/tracking.sqlite3').resolve()) + '?mode=ro', uri=True) as db:
        requests = [{'request_id': i, 'status': status, **json.loads(raw)} for i, status, raw in
            db.execute('SELECT id,status,payload FROM purchase_goal_requests')]
        memory_bound = True
        for request in requests:
            if request['config']['requirements_revision'] != 2:
                continue
            memory = json.loads(request['messages'][-1]['content'])['goal_working_memory']
            row = db.execute('SELECT payload FROM purchase_goal_contexts WHERE id=?', (memory['context_id'],)).fetchone()
            memory_bound = memory_bound and bool(row and json.loads(row[0]) == memory
                and request['config']['working_memory_id'] == memory['context_id'])
    report['checks'].update(base.completion_checks(requests, revision=2, fixture=fixture, role_caps=CAPS))
    report['checks'].update(exact_five_role_completions=campaign.used == CAPS, memory_snapshots_match_receipts=memory_bound)
    report.update(passed=all(report['checks'].values()), maximum_provider_requests=5, provider_requests=campaign.provider_requests,
        new_budget_after={'authorized': 5, 'used': sum(campaign.used.values()), 'remaining': 5 - sum(campaign.used.values())} if fixture else budget_status(),
        recommendation_recall=1.0 if report['checks']['positive_recalled'] and report['checks'].get('correction_recalled') else 0.5 if report['checks']['positive_recalled'] else 0.0,
        recall_denominator='Two positive checkpoints of one controlled candidate; not population recall',
        role_receipts=[{'role': r['config']['role'], 'status': r['status'], 'request_id': r['request_id']} for r in requests if r['config']['requirements_revision'] == 2],
        freeze_sha256=hashlib.sha256((folder / 'freeze.json').read_bytes()).hexdigest())
    (folder / 'report.json').write_text(json.dumps(report, indent=2))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['freeze', 'fixture', 'live'])
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--approved-requests', type=int, choices=[0, 5], default=0)
    args = parser.parse_args()
    result = freeze(args.output, fixture=False) if args.mode == 'freeze' else run(args.output, fixture=args.mode == 'fixture', approved_requests=args.approved_requests)
    print(json.dumps({k: v for k, v in result.items() if k not in ('world', 'battery_observation', 'official_source', 'source_sha256', 'roles')}))
    raise SystemExit(0 if args.mode == 'freeze' or result['passed'] else 1)
