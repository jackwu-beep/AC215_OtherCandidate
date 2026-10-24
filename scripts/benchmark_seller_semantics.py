"""Paired semantic-boundary check using the unchanged v1 worlds and scorer."""
import argparse
import copy
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.simulation.benchmark import BenchmarkStore, file_hash, load_suite, run_case, summary
from scripts.benchmark_purchase import open_run
from scripts.simulate_purchase import preflight


def reuse(store, source, case_id):
    row = copy.deepcopy(source.read()['cases'][case_id])
    row['provenance'] = {'kind': 'historical_response', 'source': str(source.root),
                         'source_database_sha256': file_hash(source.path)}
    shutil.copytree(source.root / 'cases' / case_id, store.root / 'cases' / case_id)
    with source.connect() as old, store.connect() as db:
        db.execute('INSERT INTO episodes VALUES(?,?)', (case_id, json.dumps(row)))
        db.executemany('INSERT INTO snapshots VALUES(?,?,?)', old.execute(
            'SELECT * FROM snapshots WHERE case_id=?', (case_id,)).fetchall())
        db.executemany('INSERT INTO calls(case_id,round_id,payload) VALUES(?,?,?)', old.execute(
            'SELECT case_id,round_id,payload FROM calls WHERE case_id=?', (case_id,)).fetchall())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--phase', required=True, choices=('before', 'after'))
    parser.add_argument('--agent-ref')
    parser.add_argument('--history', type=Path, default=ROOT / 'test/output/purchase-benchmark-v1-live')
    args = parser.parse_args()
    if args.root.exists():
        parser.error('use a new root; existing paid evidence is never overwritten or retried')
    lock, cases, gold = load_suite(verify_runtime=True, agent_ref=args.agent_ref)
    settings = ModelSettings.from_env()
    if {key: getattr(settings, key) for key in lock['model_config']} != lock['model_config']:
        raise ValueError('model configuration differs from frozen baseline')
    model = JsonModel(settings)
    preflight(model)
    metadata = copy.deepcopy(lock)
    metadata.update(mode='live', factor='baseline' if args.phase == 'before' else 'seller-semantics')
    store = BenchmarkStore(args.root, metadata)
    if args.phase == 'before':
        source = open_run(args.history)
        for key in ('suite_hash', 'gold_hash', 'scorer_hash', 'model_config', 'budgets', 'tools', 'runner_files', 'agent_ref'):
            if source.metadata[key] != metadata[key]:
                raise ValueError('historical provenance differs: ' + key)
        for name in ('s05', 's20'):
            reuse(store, source, name)
        names, round_id = ('s12', 's19'), 1
    else:
        names, round_id = ('s05', 's12', 's19', 's20'), 2
    for name in names:
        case = next(c for c in cases if c['id'] == name)
        row = run_case(store, case, gold[name], model, round_id)
        print(json.dumps({'case': name, 'score': row['score'], 'stop': row['runtime']['stop']}, ensure_ascii=False), flush=True)
    print(json.dumps(summary(store), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
