import argparse
import copy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.simulation.benchmark import BenchmarkStore, load_suite, run_case, summary
from scripts.benchmark_purchase import open_run, rescore
from inspectbeforebuy_api.simulation.scoring import paired_compare

SUITE = ROOT / 'test/fixtures/semantic_challenge/v1'


def main():
    parser = argparse.ArgumentParser(description='Frozen novel-expression challenge; no provider requests')
    parser.add_argument('command', choices=('run', 'score', 'compare'))
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--right', type=Path)
    parser.add_argument('--agent-ref')
    parser.add_argument('--factor', default='architecture-baseline')
    args = parser.parse_args()
    lock, cases, gold = load_suite(SUITE, verify_runtime=args.command == 'run', agent_ref=args.agent_ref)
    if args.command == 'score':
        print(json.dumps(rescore(open_run(args.root), gold), ensure_ascii=False, indent=2))
        return
    if args.command == 'compare':
        if not args.right:
            parser.error('compare requires --right')
        print(json.dumps(paired_compare(open_run(args.root).read(), open_run(args.right).read()), ensure_ascii=False, indent=2))
        return
    if args.root.exists():
        parser.error('existing evidence is preserved; use a new run directory')
    metadata = copy.deepcopy(lock)
    metadata.update(mode='offline', factor=args.factor)
    store = BenchmarkStore(args.root, metadata)
    for case in cases:
        row = run_case(store, case, gold[case['id']])
        print(json.dumps({'case': case['id'], 'family': case['family'], 'split': case['split'],
            'passed': row['score']['passed'], 'issues': row['score']['issues'], 'stop': row['runtime']['stop']}, ensure_ascii=False), flush=True)
    print(json.dumps(summary(store), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
