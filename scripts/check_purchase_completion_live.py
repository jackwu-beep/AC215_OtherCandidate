import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'services/api/src'),str(ROOT)]

from inspectbeforebuy_api.goal_comparison import compare
from inspectbeforebuy_api.llm import JsonModel,ModelSettings
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker,goal_role_settings
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.tracking_store import Store
from scripts.run_live_purchase_goals import TrialBudget,BudgetModel
from test.test_purchase_goal_worker import MarketFixture


def run(root,budget_root):
    root.mkdir(parents=True,exist_ok=True)
    if (root/'started.json').exists():
        raise ValueError('acceptance_already_started')
    (root/'started.json').write_text(json.dumps({'scope':'controlled data with live models; not real listing evidence','max_calls_shared':20,'max_usd_shared':.50}))
    budget=TrialBudget(budget_root,{'model':20,'ebay':100},max_usd=.50)
    models={role:BudgetModel(JsonModel(replace(goal_role_settings(role),max_output_tokens=4096)),budget,role,all_goals=True) for role in ('planner','reviewer')}
    market=MarketFixture()
    for item in market.items.values():
        item['item']['description']='Controlled acceptance sample. User supplied a current complete same-unit inspection. No actual item is for sale.'
    worker=GoalWorker(Store(root),goal_model=JsonModel(ModelSettings()),planner_model=models['planner'],reviewer_model=models['reviewer'],market=market,sources=FixtureSources([]))
    service=GoalService(worker)
    goal=worker.repo.create('acceptance',{'event_id':'controlled-recall','request':'A used phone, battery health at least 90%.',
        'category':'phone','search_query':'used phone','conditions_confirmed':True,'budget_scope':'before_tax',
        'requirements':[{'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':'observation'}]})
    def drain():
        for _ in range(70):
            if not worker.run_once():return
        raise ValueError('worker_did_not_finish')
    os.environ['IBB_GOAL_AUTO_INVESTIGATE']='0'
    drain()
    candidates=service.view('acceptance',goal['goal_id'])['candidates']
    expected=[]
    for candidate,battery in zip(candidates,[93,87]):
        evidence=[]
        facts={'battery_health_pct':battery,'activation_lock_status':True,'imei_clean_status':True,'carrier_lock_status':True,
            'screen_condition':True,'functional_condition':True,'liquid_damage':False,'parts_service_history':False,
            'cosmetic_condition':'Light cosmetic wear accepted by buyer'}
        quotes={'activation_lock_status':'Activation Lock disabled and previous Apple ID signed out',
            'imei_clean_status':'IMEI checked clean, not reported lost or blacklisted',
            'carrier_lock_status':'Carrier Lock shows No SIM restrictions','screen_condition':'Screen inspection passed: no cracks, burn-in, touch or dead-pixel defects',
            'functional_condition':'Camera, microphones, speakers, connectivity, buttons, charging and touch all passed',
            'liquid_damage':'No liquid damage found during inspection','parts_service_history':'No Unknown or non-genuine parts in Parts and Service History',
            'cosmetic_condition':'Light cosmetic wear accepted by buyer'}
        for attribute,value in facts.items():
            quote='Battery Health Maximum Capacity '+str(battery)+'%.' if attribute=='battery_health_pct' else quotes[attribute]+'.'
            evidence.append({'evidence_id':'controlled-'+candidate['candidate_id']+'-'+attribute,'attribute':attribute,'value':value,
                'kind':'observation','text':'Controlled acceptance observation of this exact offered unit now: '+quote,
                'subject':candidate['item_id'],'time':'current','certainty':'asserted'})
        current=service.view('acceptance',goal['goal_id'])
        service.evidence('acceptance',goal['goal_id'],candidate['candidate_id'],{'event_id':'facts-'+str(battery),'expected_revision':current['revision'],'evidence':evidence})
        drain()
        if battery>=90:expected.append(candidate['candidate_id'])
    current=service.view('acceptance',goal['goal_id'])
    report=compare(service,'acceptance',goal['goal_id'],[c['candidate_id'] for c in candidates])
    actual=current['recommendations'];hit=len(set(actual)&set(expected))
    result={'scope':'controlled data, live planner/reviewer','goal_id':goal['goal_id'],'expected':expected,'recommended':actual,
        'recall':hit/len(expected),'precision':hit/len(actual) if actual else None,'budget':budget.status(),'comparison':report,
        'cases':[service.detail('acceptance',goal['goal_id'],c['candidate_id']) for c in candidates]}
    (root/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print(json.dumps({k:result[k] for k in ('scope','goal_id','recall','precision','budget')},ensure_ascii=False))
    if set(actual)!=set(expected):
        raise ValueError('controlled_recall_or_precision_failed')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--budget-root',type=Path,required=True)
    args=parser.parse_args()
    run(args.root,args.budget_root)
