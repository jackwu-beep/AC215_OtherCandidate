"""Frozen purchase benchmark: run, rescore SQLite traces, or compare paired runs."""
import argparse
import copy
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.simulation.benchmark import BenchmarkStore, SUITE, load_suite, run_case, summary
from inspectbeforebuy_api.simulation.scoring import paired_compare, score_episode


def open_run(root):
    with sqlite3.connect(Path(root) / 'benchmark.sqlite3') as db:
        metadata = json.loads(db.execute('SELECT payload FROM metadata WHERE id=1').fetchone()[0])
    return BenchmarkStore(root, metadata)


def rescore(store, gold):
    from inspectbeforebuy_api.simulation import PurchaseAgentAdapter
    for case_id, row in store.read()['cases'].items():
        if row['score'] is None:
            continue
        with store.connect() as db:
            snapshots = [json.loads(r[0]) for r in db.execute('SELECT payload FROM snapshots WHERE case_id=? ORDER BY seq', (case_id,))]
        runtime = row['runtime']
        with PurchaseAgentAdapter(store.root / 'cases' / case_id) as adapter:
            trace = adapter.export_trace(runtime['case_id'])
        evaluated = score_episode(gold[case_id], snapshots, runtime['events'], trace, runtime)
        if evaluated != row['score']:
            raise ValueError('stored score differs from immutable trace rescore: ' + case_id)
    return summary(store)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('run')
    run.add_argument('--root', type=Path, required=True)
    run.add_argument('--live', action='store_true')
    run.add_argument('--round', type=int, choices=(1, 2))
    run.add_argument('--split', choices=('dev', 'validation', 'all'), default='all')
    run.add_argument('--agent-ref')
    run.add_argument('--factor', default='baseline')
    score = commands.add_parser('score')
    score.add_argument('--root', type=Path, required=True)
    compare = commands.add_parser('compare')
    compare.add_argument('--left', type=Path, required=True)
    compare.add_argument('--right', type=Path, required=True)
    args = parser.parse_args()
    lock, cases, gold = load_suite()
    if args.command == 'compare':
        print(json.dumps(paired_compare(open_run(args.left).read(), open_run(args.right).read()), indent=2))
        return 0
    if args.command == 'score':
        print(json.dumps(rescore(open_run(args.root), gold), ensure_ascii=False, indent=2))
        return 0
    lock, cases, gold = load_suite(verify_runtime=True, agent_ref=args.agent_ref)
    if args.live and (not args.round or args.split != 'all'):
        parser.error('live runs use the preselected representatives and require --round 1 or 2')
    if not args.live and args.round:
        parser.error('--round applies only to live runs')
    model = None
    if args.live:
        from scripts.simulate_purchase import preflight
        settings = ModelSettings.from_env()
        actual = {key: getattr(settings, key) for key in lock['model_config']}
        if actual != lock['model_config']:
            raise ValueError('live model configuration differs from the frozen baseline')
        model = JsonModel(settings)
        preflight(model)
        names = lock['live_representatives'][(args.round - 1) * 3:args.round * 3]
        selected = [c for name in names for c in cases if c['id'] == name]
    else:
        selected = [c for c in cases if args.split == 'all' or c['split'] == args.split]
    metadata = copy.deepcopy(lock)
    metadata['mode'] = 'live' if args.live else 'offline'
    metadata['factor'] = args.factor
    store = BenchmarkStore(args.root, metadata)
    existing = store.read()['cases']
    for case in selected:
        if case['id'] in existing:
            if existing[case['id']]['score'] is None:
                raise ValueError('incomplete prior case; inspect trace before retrying')
            print(json.dumps({'case': case['id'], 'resumed_existing_result': True}))
            continue
        row = run_case(store, case, gold[case['id']], model, args.round or 0)
        result = row['score']
        print(json.dumps({'case': case['id'], 'category': case['category'], 'split': case['split'],
            'passed': result['passed'], 'prediction': result['prediction'], 'gold': result['gold_verdict'],
            'failure': result['primary_failure'], 'stop': row['runtime']['stop'],
            'actual_model_requests': result['actual_model_requests'], 'issues': result['issues']}, ensure_ascii=False))
    print(json.dumps(summary(store), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
