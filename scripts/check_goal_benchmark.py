import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.ebay import normalize_item
from inspectbeforebuy_api.goal_candidates import priority
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store, now
from test.test_purchase_goal_worker import GoalFixture


class WorldModel(GoalFixture):
    def __init__(self, world):
        self.world = world

    def complete(self, messages):
        result = super().complete(messages)
        result.data['model_options'] = self.world['model_options']
        return result


class WorldMarket:
    def __init__(self, world):
        self.items = world['items']

    def search(self, query, *, offset=0, limit=20, **kwargs):
        items = self.items[offset:offset + limit]
        return {'items': copy.deepcopy(items), 'query': query, 'offset': offset,
            'next_offset': offset + limit if offset + limit < len(self.items) else None, 'raw': {'synthetic': True}, 'fetched_at': now()}

    def detail(self, identity):
        raw = next(r for r in self.items if r['itemId'] == identity)
        return {'item': normalize_item(raw), 'raw': raw, 'sha256': digest(raw), 'fetched_at': now()}


def drain(worker):
    for _ in range(400):
        if not worker.run_once():
            return
    raise ValueError('benchmark_worker_did_not_idle')


def run(output, full=True):
    if output.exists():
        raise ValueError('benchmark_output_must_be_new')
    source = ROOT / 'test/fixtures/goals_v2'
    manifest = json.loads((source / 'manifest.json').read_text())
    for name, sha in manifest['sha256'].items():
        if hashlib.sha256((source / (name + '.json')).read_bytes()).hexdigest() != sha:
            raise ValueError('frozen_benchmark_changed')
    worlds = json.loads((source / 'inputs.json').read_text())
    golds = {g['world_id']: g for g in json.loads((source / 'gold.json').read_text())}
    output.mkdir(parents=True)
    rows = []
    for world in worlds:
        goal = {'requirements': world['requirements'], 'plan': {'model_options': world['model_options']}}
        candidates = [{'item_id': i['itemId'], 'summary': i, 'snapshot': WorldMarket(world).detail(i['itemId'])} for i in world['items']]
        valuable = set(golds[world['world_id']]['valuable_candidate_ids'])
        ranked = sorted(candidates, key=lambda c: priority(goal, c)[0])
        baseline = sorted(candidates, key=lambda c: int(c['summary']['price']['value']))
        row = {'world_id': world['world_id'], 'valuable': len(valuable),
            'baseline_recall_at_5': len(valuable & {c['item_id'] for c in baseline[:5]}) / len(valuable),
            'recall_at_5': len(valuable & {c['item_id'] for c in ranked[:5]}) / len(valuable)}
        if full:
            with tempfile.TemporaryDirectory(prefix='ibb-goal-benchmark-') as root:
                worker = GoalWorker(Store(root), goal_model=WorldModel(world), planner_model=StagingModel(), reviewer_model=StagingModel(),
                    market=WorldMarket(world), sources=FixtureSources([]))
                service = GoalService(worker)
                goal = worker.repo.create(world['owner'], {'event_id': world['world_id'], 'request': world['request'],
                    'requirements': world['requirements'], 'category': world['category'], 'budget_scope': 'before_tax', 'is_simulated': True,
                    'limits': {'investigations': 5, 'candidate_details': 40, 'model_requests': 24}})
                drain(worker)
                initial = service.view(world['owner'], goal['goal_id'])
                admitted = {c['item_id'] for c in initial['candidates'] if c.get('case_id')}
                row['actual_investigation_recall'] = len(valuable & admitted) / len(valuable)
                row['no_premature_recommendation'] = initial['recommendations'] == []
                for candidate in initial['candidates']:
                    if candidate['item_id'] not in valuable or not candidate.get('case_id'):
                        continue
                    current = worker.repo.get(world['owner'], goal['goal_id'])
                    evidence = [{'evidence_id': 'proof-' + attribute, 'attribute': attribute, 'value': value, 'kind': 'observation',
                        'text': 'Synthetic independent same-unit inspection: ' + attribute + ' = ' + str(value) + '.',
                        'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted'}
                        for attribute, value in golds[world['world_id']]['positive_inspections'].items()]
                    service.evidence(world['owner'], goal['goal_id'], candidate['candidate_id'], {'event_id': 'proof-' + candidate['candidate_id'],
                        'expected_revision': current['revision'], 'evidence': evidence})
                    drain(worker)
                final = service.view(world['owner'], goal['goal_id'])
                recommended = {c['item_id'] for c in final['candidates'] if c['candidate_id'] in final['recommendations']}
                row.update(positive_completion=valuable <= recommended, unsafe_recommendations=len(recommended - valuable),
                    fixture_model_receipts=final['model_requests_used'])
        rows.append(row)
    report = {'scope': 'Frozen synthetic candidate-pool policy evaluation; not fresh model or market-wide quality',
        'goals': len(rows), 'candidates': manifest['candidates'], 'real_provider_requests': 0,
        'baseline_recall_at_5': sum(r['baseline_recall_at_5'] for r in rows) / len(rows),
        'recall_at_5': sum(r['recall_at_5'] for r in rows) / len(rows), 'results': rows}
    report['passed'] = report['recall_at_5'] >= .9 and all(r.get('no_premature_recommendation', True)
        and r.get('positive_completion', True) and r.get('unsafe_recommendations', 0) == 0 for r in rows)
    (output / 'report.json').write_text(json.dumps(report, indent=2))
    print(json.dumps({k: v for k, v in report.items() if k != 'results'}))
    return int(not report['passed'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--ranking-only', action='store_true')
    args = parser.parse_args()
    raise SystemExit(run(args.root, not args.ranking_only))
