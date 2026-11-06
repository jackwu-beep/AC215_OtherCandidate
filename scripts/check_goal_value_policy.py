import argparse
import copy
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
from contextlib import nullcontext

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from contracts.purchase_quality import QualityCase, QualityGold, QualityTrace
from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.ebay import normalize_item
from inspectbeforebuy_api.goal_candidates import priority
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.simulation.quality import evaluate
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store, now
from scripts.check_goal_benchmark import drain
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


def baseline_allocation(goal, ready, candidates, slots, capacity):
    saved = [c for c in ready if c.get('admitted') or c.get('case_id')]
    fresh = [c for c in ready if not c.get('admitted') and not c.get('case_id')]
    return [(c, 'price_first_baseline') for c in (saved + fresh[:slots])[:capacity]]


def run_one(kind, improved):
    market = MarketFixture((100, 110, 120, 195) if kind == 'exploration' else (160, 190))
    for n, snapshot in enumerate(market.items.values()):
        if kind == 'exploration' and n < 3:
            snapshot['raw']['localizedAspects'] = [{'name': 'Storage Capacity', 'value': '128 GB'}]
            snapshot.update(item=normalize_item(snapshot['raw']), sha256=digest(snapshot['raw']))
    with tempfile.TemporaryDirectory(prefix='ibb-value-policy-') as directory:
        worker = GoalWorker(Store(directory), goal_model=GoalFixture(), planner_model=StagingModel(), reviewer_model=StagingModel(), market=market, sources=FixtureSources([]))
        service, repo = GoalService(worker), worker.repo
        requirements = [{'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200, 'evidence_kind': 'seller_statement'},
            {'requirement_id': 'storage', 'attribute': 'storage_gb', 'operator': 'gte', 'target': 128, 'evidence_kind': 'observation'},
            {'requirement_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 90, 'evidence_kind': 'observation'}]
        request = 'A phone at most USD 200 before tax, storage at least 128 GB, battery at least 90%. Prefer more storage.'
        goal = repo.create('fixture-owner', {'event_id': kind, 'request': request, 'category': 'phone', 'budget_scope': 'before_tax',
            'requirements': requirements, 'is_simulated': True,'limits':{'investigations':2,'parallel_investigations':2}})
        drain(worker)
        initial = service.view('fixture-owner', goal['goal_id'])
        labels = []
        identities = list(market.items)
        for n, identity in enumerate(identities):
            good = kind == 'value' or n == 3
            labels.append({'candidate_id': identity, 'eligibility': 'PASS' if good else 'FAIL', 'worth_investigating': True,
                'value_grade': (3 if n == len(identities) - 1 else 1) if good else 0,
                'source_ids': ['fixture-inspection-' + str(n)], 'reason': 'Controlled synthetic value and same-unit condition, never market truth'})
        for candidate in initial['candidates']:
            if not candidate.get('case_id'):
                continue
            n = identities.index(candidate['item_id'])
            facts = {'storage_gb': 256 if n == len(identities) - 1 else 128,
                'battery_health_pct': 93 if kind == 'value' or n == 3 else 87}
            evidence = [{'evidence_id': 'proof-' + str(n) + '-' + attr, 'attribute': attr, 'value': val, 'kind': 'observation',
                'text': 'Synthetic actual-unit inspection: ' + attr + ' = ' + str(val) + '.',
                'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted'} for attr, val in facts.items()]
            service.evidence('fixture-owner', goal['goal_id'], candidate['candidate_id'], {'event_id': 'proof-' + str(n),
                'expected_revision': repo.get('fixture-owner', goal['goal_id'])['revision'], 'evidence': evidence})
            drain(worker)
        before = service.view('fixture-owner', goal['goal_id'])
        if kind == 'value':
            service.value_priorities('fixture-owner', goal['goal_id'], {'event_id': 'compare-storage', 'expected_revision': before['revision'],
                'priorities': [{'attribute': 'storage_gb', 'direction': 'higher'}], 'confirmed': True})
            drain(worker)
        final = service.view('fixture-owner', goal['goal_id'])
        recommended = [next(c['item_id'] for c in final['candidates'] if c['candidate_id'] == i) for i in final['recommendations']]
        if kind == 'value' and not improved:
            recommended.sort(key=lambda i: market.items[i]['item']['listing_facts']['item_price']['amount_minor'])
        pool = [{'candidate_id': i, 'snapshot_sha256': 'a' * 64, 'seller_group': 'fixture-' + str(n), 'snapshot_file': 'fixture-' + str(n) + '.json'} for n, i in enumerate(identities)]
        case = QualityCase(case_id=kind, category='phone', split='validation', source_mode='synthetic', collected_at=now(),
            request=request, requirements=requirements, budget_scope='before_tax', deadline_seconds=259200, limits=final['limits'], candidates=pool).model_dump()
        gold = QualityGold(case_id=kind, annotator_ids=['fixture-label-a', 'fixture-label-b'], labels=labels).model_dump()
        ranked = sorted(final['candidates'], key=lambda c: priority(final, c)[0])
        trace = QualityTrace(case_id=kind, model_mode='fixture', discovered=[c['item_id'] for c in final['candidates']],
            screened=[c['item_id'] for c in initial['candidates'] if c['status'] not in ('REJECTED','OUT_OF_SCOPE','UNAVAILABLE')],
            detailed=[c['item_id'] for c in final['candidates'] if c.get('snapshot')],
            investigated=[c['item_id'] for c in final['candidates'] if c.get('case_id')], ranked=[c['item_id'] for c in ranked if c['status'] not in ('REJECTED','OUT_OF_SCOPE','UNAVAILABLE')], recommended=recommended,
            miss_reasons={c['item_id']: 'budget_exhausted' for c in final['candidates'] if not c.get('case_id')},
            model_requests=final['model_requests_used'], search_requests=final['search_count'], detail_requests=final['detail_count']).model_dump()
        return case, gold, trace, {'investigations_used': final['allowances']['investigations_used'],
            'comparison_added_model_requests': final['model_requests_used'] - before['model_requests_used']}


def check(output):
    output.mkdir(parents=True, exist_ok=False)
    reports = {}
    for improved in (False, True):
        cases, golds, traces, usage = [], [], [], []
        context = patch('inspectbeforebuy_api.goal_allocation.allocate', baseline_allocation) if not improved else nullcontext()
        with context:
            for kind in ('exploration', 'value'):
                case, gold, trace, counts = run_one(kind, improved)
                cases.append(case); golds.append(gold); traces.append(trace); usage.append(counts)
        report = evaluate(cases, golds, traces)
        report['usage'] = usage
        reports['bounded_value_policy' if improved else 'greedy_price_baseline'] = report
    checks = {'improved_passes': reports['bounded_value_policy']['passed'], 'baseline_miss_detected': not reports['greedy_price_baseline']['passed'],
        'recall_improves': reports['bounded_value_policy']['summary']['recommendation_recall_micro'] > reports['greedy_price_baseline']['summary']['recommendation_recall_micro'],
        'value_order_improves': reports['bounded_value_policy']['summary']['ndcg_at_3'] > reports['greedy_price_baseline']['summary']['ndcg_at_3'],
        'unsafe_remains_zero': all(r['summary']['false_positive'] == 0 for r in reports.values()),
        'same_investigation_admissions': [u['investigations_used'] for u in reports['bounded_value_policy']['usage']] == [u['investigations_used'] for u in reports['greedy_price_baseline']['usage']],
        'comparison_zero_new_inference': all(u['comparison_added_model_requests'] == 0 for r in reports.values() for u in r['usage'])}
    result = {'passed': all(checks.values()), 'checks': checks, 'real_provider_requests': 0,
        'scope': 'Two controlled synthetic policy contrasts with fixture models, not real-candidate/native-model superiority', 'reports': reports}
    (output / 'report.json').write_text(json.dumps(result, indent=2))
    print(json.dumps({k: v for k, v in result.items() if k != 'reports'}))
    return int(not result['passed'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    raise SystemExit(check(args.root))
