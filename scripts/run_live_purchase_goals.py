import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
from dataclasses import replace
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'),str(ROOT)]

import uvicorn

from inspectbeforebuy_api.ebay import EbayClient, EbayError
from inspectbeforebuy_api.goals_app import create_goal_app
from inspectbeforebuy_api.llm import JsonModel, ModelError, ModelSettings
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker, goal_role_settings
from inspectbeforebuy_api.tracking_store import Store
from inspectbeforebuy_api.traceroot_monitor import load_checkout_credentials


class TrialBudget:
    def __init__(self, root, limits, role_limits=None, max_usd=None):
        Path(root).mkdir(parents=True,exist_ok=True)
        self.path = Path(root) / 'live_allowances.sqlite3'
        self.limits = limits
        self.role_limits = role_limits or {}
        self.max_usd=max_usd
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,path TEXT NOT NULL,created_at TEXT DEFAULT CURRENT_TIMESTAMP)')
            db.execute('CREATE TABLE IF NOT EXISTS costs(call_id INTEGER PRIMARY KEY,reserved_usd REAL NOT NULL,payload TEXT NOT NULL)')

    def spend(self, db):
        reserved, completed, pending = 0.0, 0.0, 0.0
        for hold, raw in db.execute('SELECT reserved_usd,payload FROM costs'):
            reserved += hold
            try:
                receipt = json.loads(raw)
                usage = receipt.get('usage') or {}
                prompt, output = usage.get('prompt_tokens'), usage.get('completion_tokens')
                total = usage.get('total_tokens', prompt + output if type(prompt) is int and type(output) is int else None)
                valid = (receipt.get('status') == 'SUCCEEDED' and type(prompt) is int and type(output) is int
                    and prompt >= 0 and output >= 0 and prompt + output > 0
                    and type(total) is int and total == prompt + output)
            except (ValueError, AttributeError, TypeError):
                valid = False
            if valid and hold > 0:
                completed += (prompt * .30 + output * 1.20) / 1000000
            else:
                pending += hold
        return {'reserved_usd': reserved, 'estimated_completed_usd': completed,
            'unresolved_reserved_usd': pending, 'committed_usd': completed + pending}

    def take(self, kind, path, reserved_usd=0):
        with sqlite3.connect(self.path,timeout=30) as db:
            db.execute('BEGIN IMMEDIATE')
            count = db.execute('SELECT COUNT(*) FROM calls WHERE kind=?',(kind,)).fetchone()[0]
            role_count = db.execute('SELECT COUNT(*) FROM calls WHERE kind=? AND path=?',(kind,path)).fetchone()[0]
            if count >= self.limits[kind] or kind=='model' and self.role_limits and role_count >= self.role_limits.get(path,0):
                if kind == 'model':
                    raise ModelError('architecture_provider_budget_exhausted')
                raise EbayError(429,'ebay_trial_allowance_exhausted','The live test search allowance has been reached. Saved listings remain available.')
            if kind == 'model' and self.max_usd is not None and self.spend(db)['committed_usd'] + reserved_usd > self.max_usd:
                raise ModelError('architecture_provider_budget_exhausted')
            identity=db.execute('INSERT INTO calls(kind,path) VALUES(?,?)',(kind,path)).lastrowid
            if kind=='model':
                db.execute('INSERT INTO costs VALUES(?,?,?)',(identity,reserved_usd,'{}'))
            return identity

    def status(self):
        with sqlite3.connect(self.path) as db:
            count=db.execute("SELECT COUNT(*) FROM calls WHERE kind='model'").fetchone()[0]
            spend = self.spend(db)
            return {'used':count,'remaining':max(0,self.limits['model']-count),**spend,'max_usd':self.max_usd,
                'remaining_usd':None if self.max_usd is None else max(0,self.max_usd-spend['committed_usd']),
                'accounting':'uncached_usage_estimate_with_unresolved_reservations'}


class BudgetMarket(EbayClient):
    live_only = True

    def __init__(self, budget):
        super().__init__()
        self.budget = budget

    def _json(self, method, url, **kwargs):
        self.budget.take('ebay',urlsplit(url).path)
        return super()._json(method,url,**kwargs)


class BudgetModel:
    def __init__(self, native, budget, role, goal_id=None, candidate_id=None, all_goals=False):
        self.native, self.budget, self.role = native,budget,role
        self.goal_id = goal_id
        self.candidate_id = candidate_id
        self.all_goals=all_goals
        self.settings = native.settings

    def complete(self, packet):
        state = json.loads(packet[-1]['content']) if packet else {}
        if not self.all_goals and (not self.goal_id or (state.get('goal_working_memory') or {}).get('goal_id') != self.goal_id):
            raise ModelError('architecture_provider_budget_exhausted')
        if self.role != 'goal' and not self.allows_candidate(self.goal_id,(state.get('goal_working_memory') or {}).get('focus_candidate_id')):
            raise ModelError('architecture_provider_budget_exhausted')
        reserved=0
        if self.budget.max_usd is not None:
            if self.settings.provider!='vertex' or self.settings.model!='deepseek-ai/deepseek-v4.1-flash-maas':
                raise ModelError('trial_pricing_not_configured_for_model')
            reserved=((len(json.dumps(packet,ensure_ascii=False).encode())+256)*.30+self.settings.max_output_tokens*1.20)/1000000
        identity=self.budget.take('model',self.role,reserved)
        receipt={'status':'UNKNOWN','usage':None}
        try:
            result=self.native.complete(packet)
            receipt={'status':'SUCCEEDED','usage':result.usage if isinstance(result.usage,dict) else None,
                'provider_request_id':result.request_id if isinstance(result.request_id,str) else None}
            return result
        except Exception as error:
            receipt={'status':'FAILED','reason':str(error) if isinstance(error,ModelError) else type(error).__name__,'usage':getattr(error,'receipt',{}).get('usage')}
            raise
        finally:
            with sqlite3.connect(self.budget.path) as db:
                db.execute('UPDATE costs SET payload=? WHERE call_id=?',(json.dumps(receipt),identity))

    def allows_candidate(self,goal_id,candidate_id):
        return self.all_goals or self.goal_id == goal_id and (not self.candidate_id or self.candidate_id==candidate_id)


def application(root, ebay_http_limit=60, model_call_limit=0, analysis_goal_id=None, analysis_candidate_id=None, background_workers=2,all_goals=False,budget_root=None,max_usd=None):
    if model_call_limit and not analysis_goal_id and not all_goals:
        raise ValueError('approved_analysis_goal_required')
    store = Store(root)
    budget = TrialBudget(budget_root or root,{'ebay':ebay_http_limit,'model':model_call_limit},None if all_goals or not analysis_candidate_id else {'goal':1,'planner':3,'reviewer':1},max_usd=max_usd)
    market = BudgetMarket(budget)
    if not market.settings.configured or market.settings.environment != 'production':
        raise ValueError('live_ebay_production_configuration_required')
    def factory():
        models = {role:BudgetModel(JsonModel(replace(goal_role_settings(role),max_output_tokens=4096) if model_call_limit else ModelSettings()),budget,role,analysis_goal_id,analysis_candidate_id,all_goals)
            for role in ('goal','planner','reviewer')}
        return GoalWorker(store,goal_model=models['goal'],planner_model=models['planner'],reviewer_model=models['reviewer'],market=market)
    return create_goal_app(store,worker_factory=factory,background_workers=background_workers)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--port',type=int,default=18095)
    parser.add_argument('--ebay-http-limit',type=int,default=60)
    parser.add_argument('--model-call-limit',type=int,default=0)
    parser.add_argument('--analysis-goal-id')
    parser.add_argument('--analysis-candidate-id')
    parser.add_argument('--background-workers',type=int,choices=range(5),default=2)
    parser.add_argument('--all-goals',action='store_true')
    parser.add_argument('--budget-root',type=Path)
    parser.add_argument('--max-usd',type=float)
    args = parser.parse_args()
    if args.ebay_http_limit < 1 or args.model_call_limit < 0:
        parser.error('allowances must be non-negative and eBay must have at least one request')
    load_checkout_credentials(ROOT, os.environ)
    uvicorn.run(application(args.root,args.ebay_http_limit,args.model_call_limit,args.analysis_goal_id,args.analysis_candidate_id,args.background_workers,args.all_goals,args.budget_root,args.max_usd),host='127.0.0.1',port=args.port,access_log=False)
