import argparse
import copy
import importlib.util
import json
import os
from pathlib import Path
import sys

ROOT = Path(os.getenv('IBB_ACCEPTANCE_PROJECT') or Path(__file__).resolve().parents[1]).resolve()
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.simulation.benchmark import BenchmarkStore, load_suite, run_case, summary
from scripts.simulate_purchase import preflight


def budget_type():
    try:
        from inspectbeforebuy_api.provider_budget import ProviderBudget
    except ImportError:
        path = Path(__file__).with_name('ibb_provider_budget.py')
        spec = importlib.util.spec_from_file_location('inspectbeforebuy_api.provider_budget', path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        ProviderBudget = module.ProviderBudget
    return ProviderBudget


class BaselineBudgetModel:
    def __init__(self, model, budget):
        self.model, self.settings, self.budget = model, model.settings, budget

    def complete(self, messages):
        return self.budget.complete(self.model.complete, messages, 1, os.environ['IBB_PROVIDER_BUDGET_LABEL'])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--phase', choices=('baseline', 'candidate'), required=True)
    parser.add_argument('--agent-ref', required=True)
    args = parser.parse_args()
    root = ROOT / 'test/output/architecture-v1' / args.phase
    if root.exists():
        parser.error('existing evidence is preserved; inspect it instead of paid automatic retries')
    lock, cases, gold = load_suite(verify_runtime=True, agent_ref=args.agent_ref)
    settings = ModelSettings.from_env()
    if {key: getattr(settings, key) for key in lock['model_config']} != lock['model_config']:
        raise ValueError('model configuration differs from frozen baseline')
    model = JsonModel(settings)
    preflight(model)
    budget_path = ROOT / 'test/output/architecture-v1/provider-budget.sqlite3'
    budget = budget_type()(budget_path)
    os.environ['IBB_PROVIDER_BUDGET_DB'] = str(budget_path)
    os.environ['IBB_PROVIDER_BUDGET_ROUND'] = '1' if args.phase == 'baseline' else '2'
    if args.phase == 'baseline':
        if hasattr(model, '_complete'):
            raise ValueError('baseline must use the direct pre-architecture model implementation')
        model = BaselineBudgetModel(model, budget)
    elif not hasattr(model, '_complete'):
        raise ValueError('candidate must use the shared provider budget guard')
    metadata = copy.deepcopy(lock)
    metadata.update(mode='live', factor='semantic-baseline' if args.phase == 'baseline' else 'tools-skills-dag',
        architecture={'trace': 'checkpoint-v1' if args.phase == 'candidate' else 'legacy-v2',
                      'plan': 'purchase-dag-v1' if args.phase == 'candidate' else 'candidate_ids',
                      'provider_budget': str(budget_path)})
    store = BenchmarkStore(root, metadata)
    for name in ('s01', 's05', 's23'):
        os.environ['IBB_PROVIDER_BUDGET_LABEL'] = args.phase + ':' + name
        row = run_case(store, next(c for c in cases if c['id'] == name), gold[name], model,
                       1 if args.phase == 'baseline' else 2)
        print(json.dumps({'case': name, 'score': row['score'], 'stop': row['runtime']['stop']}, ensure_ascii=False), flush=True)
    print(json.dumps(summary(store), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
