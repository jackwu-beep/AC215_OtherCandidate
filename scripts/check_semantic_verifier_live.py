import argparse
import copy
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

ROOT = Path(os.getenv('IBB_ACCEPTANCE_PROJECT') or Path(__file__).resolve().parents[1]).resolve()
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.simulation import benchmark
from inspectbeforebuy_api.simulation.adapter import AdvanceLimits
from scripts.simulate_purchase import preflight


def next_round(budget):
    with budget.connect() as db:
        return db.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0] // 3 + 1


class FundedModel:
    def __init__(self, model, budget):
        self.model, self.settings, self.budget = model, model.settings, budget

    def complete(self, messages):
        return self.budget.complete(self.model._complete, messages, next_round(self.budget), os.environ['IBB_PROVIDER_BUDGET_LABEL'])


class RoundStore(benchmark.BenchmarkStore):
    def reserve(self, case_id, round_id):
        return super().reserve(case_id, next_round(self.budget))


def limits(**kwargs):
    return AdvanceLimits(**{**kwargs, 'max_model_calls': 2})


def semantic_failure(database):
    with sqlite3.connect(database) as db:
        return bool(db.execute("SELECT 1 FROM agent_audit WHERE tool='model.semantic_verifier' AND status IN ('REJECTED','UNKNOWN') LIMIT 1").fetchone())


def main():
    parser = argparse.ArgumentParser(description='Shared six-request paired semantic verification acceptance')
    parser.add_argument('--phase', required=True, choices=('baseline', 'candidate'))
    parser.add_argument('--agent-ref', required=True)
    args = parser.parse_args()
    root = ROOT / 'test/output/semantic-verifier-v1/live' / args.phase
    if root.exists():
        parser.error('existing results are preserved; no automatic paid retries')
    lock, cases, gold = benchmark.load_suite(ROOT / 'test/fixtures/semantic_challenge/v1', verify_runtime=True, agent_ref=args.agent_ref)
    settings = ModelSettings.from_env()
    if {key: getattr(settings, key) for key in lock['model_config']} != lock['model_config']:
        raise ValueError('model configuration differs')
    model = JsonModel(settings)
    preflight(model)
    budget = ProviderBudget(ROOT / 'test/output/semantic-verifier-v1/provider-budget.sqlite3')
    funded = FundedModel(model, budget)
    metadata = copy.deepcopy(lock)
    metadata.update(mode='live', factor='architecture-baseline' if args.phase == 'baseline' else 'semantic-verifier')
    metadata['budgets']['segment_model_requests'] = 2
    metadata['runner_files']['scripts/check_semantic_verifier_live.py'] = benchmark.file_hash(__file__)
    metadata['runner_version'] += ' + semantic live segment limit 2'
    store = RoundStore(root, metadata)
    store.budget = budget
    for name in ('t01', 't02', 't23'):
        os.environ['IBB_PROVIDER_BUDGET_LABEL'] = args.phase + ':' + name
        with patch.object(benchmark, 'AdvanceLimits', limits):
            row = benchmark.run_case(store, next(c for c in cases if c['id'] == name), gold[name], funded)
        print(json.dumps({'case': name, 'score': row['score'], 'stop': row['runtime']['stop']}, ensure_ascii=False), flush=True)
        if args.phase == 'candidate' and semantic_failure(row['runtime']['database']):
            print(json.dumps({'stopped_after_case': name, 'reason': 'diagnose_rejected_or_unknown_semantic_response_before_more_requests'}), flush=True)
            break
    print(json.dumps(benchmark.summary(store), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
