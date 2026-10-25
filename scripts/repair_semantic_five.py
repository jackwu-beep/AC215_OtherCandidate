import argparse
import copy
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.semantic_verifier import PROMPT_VERSION, messages, sha
from inspectbeforebuy_api.simulation import benchmark
from scripts.check_semantic_verifier_live import RoundStore, limits
from scripts.semantic_coverage import CoverageModel, LOCK, OUTPUT, SUITE, axes
from scripts.simulate_purchase import preflight


def main():
    parser = argparse.ArgumentParser(description='Only the two replay-proven contract errors; shared remaining four requests')
    parser.add_argument('--case', choices=('t13', 't14'), required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--agent-ref', required=True)
    args = parser.parse_args()
    if args.root.exists():
        parser.error('existing evidence is preserved; inspect before any paid retry')
    lock, cases, gold = benchmark.load_suite(SUITE, verify_runtime=True, agent_ref=args.agent_ref)
    baseline = json.loads(LOCK.read_text())
    settings = ModelSettings.from_env()
    if {k: getattr(settings, k) for k in baseline['model_config']} != baseline['model_config']:
        raise ValueError('frozen model configuration changed')
    path = OUTPUT / 'provider-budget.sqlite3'
    with sqlite3.connect('file:' + str(path.resolve()) + '?mode=ro', uri=True) as db:
        used = db.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0]
    if not 32 <= used <= 34:
        raise ValueError('at least two of the four reserved requests are required; no new budget may be created')
    budget = ProviderBudget(path, limit=36)
    model = JsonModel(settings)
    preflight(model)
    os.environ.update(IBB_PROVIDER_BUDGET_DB=str(path.resolve()), IBB_PROVIDER_BUDGET_ROUND='auto')
    metadata = copy.deepcopy(lock)
    metadata.update(mode='live', factor='per-statement-proposition-repair', parent_agent_ref=baseline['agent_ref'],
        prompt_version=PROMPT_VERSION, system_prompt_hash=sha(messages({'message': 'public input'}, {'context': {'inventory': 'single'}})[0]['content']),
        shared_budget_database=str(path.relative_to(ROOT)), shared_budget_used_before=used,
        driver_sha256=benchmark.file_hash(__file__), fresh_case=args.case)
    metadata['budgets'].update(live_total=36, segment_model_requests=2)
    store = RoundStore(args.root, metadata)
    store.budget = budget
    case = next(c for c in cases if c['id'] == args.case)
    with patch.object(benchmark, 'AdvanceLimits', limits):
        row = benchmark.run_case(store, case, gold[args.case], CoverageModel(model, budget, 'five-repair:' + args.case))
    result = axes(case, row, gold[args.case], args.root)
    with store.connect() as db:
        db.execute('CREATE TABLE repair_axes(case_id TEXT PRIMARY KEY,payload TEXT NOT NULL)')
        db.execute('INSERT INTO repair_axes VALUES(?,?)', (args.case, json.dumps(result)))
    print(json.dumps({'case': args.case, 'score': row['score'], 'axes': result,
        'new_provider_requests': 36 - budget.remaining - used, 'shared_budget_remaining': budget.remaining}, ensure_ascii=False, indent=2))
    if not all(result[key] for key in ('extraction', 'writeback', 'judgment', 'action', 'full_gold_pass')):
        raise SystemExit('STOP: diagnose this response before any further paid request')


if __name__ == '__main__':
    main()
