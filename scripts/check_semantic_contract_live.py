import argparse
import copy
import json
import os
from pathlib import Path
import re
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.semantic_verifier import VERSION, PROMPT_VERSION
from inspectbeforebuy_api.simulation import benchmark
from scripts.check_semantic_verifier_live import FundedModel, RoundStore, limits, semantic_failure
from scripts.simulate_purchase import preflight


def main():
    parser = argparse.ArgumentParser(description='Bounded semantic contract live acceptance; requires a newly authorized total')
    parser.add_argument('--authorized-total', required=True, type=int, choices=(3, 6))
    parser.add_argument('--run', required=True)
    parser.add_argument('--agent-ref', required=True)
    parser.add_argument('--cases', nargs='+', choices=('t01', 't02', 't23'), default=['t01', 't02', 't23'])
    args = parser.parse_args()
    if not re.fullmatch('[a-z0-9-]{1,40}', args.run) or len(set(args.cases)) != len(args.cases):
        parser.error('run label or selected cases invalid')
    root = ROOT / 'test/output/semantic-verifier-v2/live' / args.run
    if root.exists():
        parser.error('existing evidence is preserved; diagnose before another run')
    lock, cases, gold = benchmark.load_suite(ROOT / 'test/fixtures/semantic_challenge/v1',
                                           verify_runtime=True, agent_ref=args.agent_ref)
    settings = ModelSettings.from_env()
    if {key: getattr(settings, key) for key in lock['model_config']} != lock['model_config']:
        raise ValueError('model configuration differs from frozen target')
    budget_path = ROOT / 'test/output/semantic-verifier-v2/provider-budget.sqlite3'
    budget = ProviderBudget(budget_path, limit=args.authorized_total)
    if not budget.remaining:
        raise ValueError('authorized provider budget exhausted')
    model = JsonModel(settings)
    preflight(model)
    os.environ.update(IBB_PROVIDER_BUDGET_DB=str(budget_path), IBB_PROVIDER_BUDGET_ROUND='auto')
    metadata = copy.deepcopy(lock)
    metadata.update(mode='live', factor='semantic-source-support-v2', semantic_version=VERSION,
                    prompt_version=PROMPT_VERSION, authorized_total=args.authorized_total)
    metadata['budgets']['segment_model_requests'] = 2
    metadata['runner_files']['scripts/check_semantic_contract_live.py'] = benchmark.file_hash(__file__)
    metadata['runner_version'] += ' + semantic live segment limit 2'
    store = RoundStore(root, metadata)
    store.budget = budget
    for name in args.cases:
        if not budget.remaining:
            break
        os.environ['IBB_PROVIDER_BUDGET_LABEL'] = args.run + ':' + name
        with patch.object(benchmark, 'AdvanceLimits', limits):
            row = benchmark.run_case(store, next(c for c in cases if c['id'] == name), gold[name], FundedModel(model, budget))
        print(json.dumps({'case': name, 'score': row['score']}, ensure_ascii=False), flush=True)
        if semantic_failure(row['runtime']['database']) or not row['score']['passed']:
            print('STOPPED: inspect rejection or failed case before any more provider requests', flush=True)
            break
    print(json.dumps(benchmark.summary(store), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
