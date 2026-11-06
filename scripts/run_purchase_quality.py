import argparse
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'services/api/src'),str(ROOT)]

from contracts.purchase_quality import QualityCase
from inspectbeforebuy_api.llm import JsonModel
from inspectbeforebuy_api.purchase_goal_worker import goal_role_settings
from inspectbeforebuy_api.simulation.quality_bundle import artifact,sha256
from inspectbeforebuy_api.simulation.quality_run import run_case
from inspectbeforebuy_api.staging import StagingModel
from scripts.run_live_purchase_goals import BudgetModel,TrialBudget


def freeze(pool,mode,max_calls,max_usd,shared_budget_root=None):
    pool=Path(pool)
    cases=[QualityCase.model_validate(c).model_dump() for c in json.loads((pool/'cases.json').read_text())]
    settings={role:replace(goal_role_settings(role),max_output_tokens=4096) for role in ('goal','planner','reviewer')} if mode=='native' else {}
    if mode=='native' and (not shared_budget_root or any(not s.configured or s.provider=='offline' for s in settings.values())):
        raise ValueError('native_models_and_existing_shared_budget_required')
    if mode=='native' and not (Path(shared_budget_root)/'live_allowances.sqlite3').is_file():
        raise ValueError('existing_shared_ledger_required_not_recreated')
    files={'cases.json'}|{r['snapshot_file'] for c in cases for r in c['candidates']}|{r['artifact_file'] for c in cases for r in c['evidence_schedule']}
    code=[*sorted((ROOT/'contracts').glob('*.py')),*sorted((ROOT/'services/api/src').rglob('*.py')),Path(__file__),ROOT/'scripts/run_live_purchase_goals.py']
    value={'mode':mode,'max_model_calls':max_calls,'max_estimated_usd':max_usd,
        'shared_ledger':str(Path(shared_budget_root).resolve()) if shared_budget_root else None,
        'marketplace_calls':0,'seller_messages':0,'automatic_retries':0,
        'models':{r:s.execution_config() for r,s in settings.items()},
        'inputs_sha256':{name:sha256(artifact(pool,name).read_bytes()) for name in sorted(files)},
        'source_sha256':{str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in code},
        'scope':'Frozen candidate-pool worker execution; gold is not loaded. Independent quality scoring is separate.'}
    return cases,settings,value


def execute(pool,output,mode='fixture',max_calls=8,max_usd=.08,shared_budget_root=None,prepare=False):
    if not 1<=max_calls<=8 or not 0<max_usd<=.08:
        raise ValueError('quality_pilot_cap_exceeded')
    cases,settings,value=freeze(pool,mode,max_calls,max_usd,shared_budget_root)
    output=Path(output);path=output/'freeze.json'
    if prepare:
        output.mkdir(parents=True,exist_ok=False);path.write_text(json.dumps(value,indent=2)+'\n')
        return {'prepared':True,'max_model_calls':max_calls if mode=='native' else 0,'max_estimated_usd':max_usd if mode=='native' else 0,'cases':len(cases)}
    if not path.is_file() or json.loads(path.read_text())!=value:
        raise ValueError('quality_run_requires_matching_freeze')
    if (output/'traces.json').exists() or (output/'budget').exists():
        raise ValueError('quality_run_already_started_no_automatic_retry')
    if mode=='native' and os.getenv('IBB_PROVIDER_BUDGET_DB'):
        raise ValueError('conflicting_provider_ledger_configuration')
    if mode=='native':
        shared=TrialBudget(shared_budget_root,{'model':28,'ebay':60},max_usd=.5)
        round_budget=TrialBudget(output/'budget',{'model':max_calls,'ebay':0},
            role_limits={'goal':0,'planner':6,'reviewer':2},max_usd=max_usd)
        models={r:BudgetModel(BudgetModel(JsonModel(s),shared,r,all_goals=True),round_budget,r,all_goals=True) for r,s in settings.items()}
    else:
        models={r:StagingModel() for r in ('goal','planner','reviewer')}
    traces=[]
    with patch.dict(os.environ,{'IBB_DATABASE_URL':'','IBB_GCS_BUCKET':'','IBB_GOAL_LOCAL_WORKERS':'0',
            'IBB_GOAL_SELLER_CONNECTOR':'disabled','IBB_GOAL_AUTO_INVESTIGATE':'1'}):
        for case in cases:
            trace,_,_=run_case(pool,case,output/case['case_id'],models,model_mode='native' if mode=='native' else 'fixture')
            traces.append(trace)
    (output/'traces.json').write_text(json.dumps(traces,indent=2)+'\n')
    report={'mode':mode,'cases':len(traces),'model_requests_in_goal_receipts':sum(t['model_requests'] for t in traces),
        'marketplace_requests':0,'seller_messages_sent':0,'recommendations':[t['recommended'] for t in traces],
        'scope':value['scope'],'frozen_input_sha256':sha256(path.read_bytes())}
    if mode=='native':report.update(round_budget=round_budget.status(),shared_budget=shared.status())
    (output/'execution.json').write_text(json.dumps(report,indent=2)+'\n')
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('command',choices=['prepare','run']);parser.add_argument('--pool',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--mode',choices=['fixture','native'],default='fixture')
    parser.add_argument('--max-model-calls',type=int,default=8);parser.add_argument('--max-usd',type=float,default=.08)
    parser.add_argument('--shared-budget-root',type=Path)
    args=parser.parse_args()
    print(json.dumps(execute(args.pool,args.output,args.mode,args.max_model_calls,args.max_usd,args.shared_budget_root,args.command=='prepare'),ensure_ascii=False))
