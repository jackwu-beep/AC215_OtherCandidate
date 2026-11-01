import argparse
import copy
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.simulation import benchmark
from scripts.check_semantic_verifier_live import FundedModel, RoundStore, limits
from scripts.simulate_purchase import preflight


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--agent-ref', required=True)
    args = parser.parse_args()
    root = ROOT / 'test/output/semantic-verifier-v1/live/candidate-repair-t23'
    if root.exists():
        parser.error('existing failure and repair evidence cannot be overwritten')
    lock, cases, gold = benchmark.load_suite(ROOT / 'test/fixtures/semantic_challenge/v1', verify_runtime=True, agent_ref=args.agent_ref)
    settings = ModelSettings.from_env()
    if {k: getattr(settings, k) for k in lock['model_config']} != lock['model_config']:
        raise ValueError('model configuration differs')
    budget_path = ROOT / 'test/output/semantic-verifier-v1/provider-budget.sqlite3'
    budget = ProviderBudget(budget_path)
    if budget.remaining != 1:
        raise ValueError('this repair requires exactly one remaining authorized request')
    model = JsonModel(settings)
    preflight(model)
    os.environ['IBB_PROVIDER_BUDGET_DB'] = str(budget_path)
    os.environ['IBB_PROVIDER_BUDGET_ROUND'] = 'auto'
    os.environ['IBB_PROVIDER_BUDGET_LABEL'] = 'candidate-repair:t23'
    metadata = copy.deepcopy(lock)
    metadata.update(mode='live', factor='semantic-verifier-prompt-v2')
    metadata['budgets']['segment_model_requests'] = 2
    metadata['runner_files']['scripts/check_semantic_verifier_live.py'] = benchmark.file_hash(ROOT / 'scripts/check_semantic_verifier_live.py')
    metadata['runner_version'] += ' + semantic live segment limit 2'
    metadata['repair_driver'] = {'sha256': benchmark.file_hash(__file__), 'single_remaining_request': True,
                                 'planner_uses_rules_when_shared_budget_empty': True}
    store = RoundStore(root, metadata)
    store.budget = budget
    with patch.object(benchmark, 'AdvanceLimits', limits):
        row = benchmark.run_case(store, next(c for c in cases if c['id'] == 't23'), gold['t23'], FundedModel(model, budget))
    print(json.dumps({'case': 't23', 'score': row['score']}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
