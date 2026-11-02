import argparse
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

import uvicorn

from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.ebay import normalize_item
from inspectbeforebuy_api.goals_app import create_goal_app
from inspectbeforebuy_api.llm import Completion
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store, now
from scripts.run_goal_review_demo import CapturedMarket


class DemoPlanner:
    settings = StagingModel.settings

    def complete(self, messages):
        state = json.loads(messages[-1]['content'])
        category = state.get('category', 'unknown')
        if category == 'unknown':
            category = 'camera' if 'camera' in state['request'].lower() or '相机' in state['request'] else 'phone'
        return Completion({'schema_version':'purchase-goal-plan-v1','title':category.capitalize() + ' choice · demo',
            'category':category,'queries':['used ' + category],'requirements':[],'model_options':[category],
            'clarifications':[],'rationale':'Interactive fixture demonstration, not native model or market quality evidence.'}, 'fixture', 'interactive-demo')


class DemoMarket:
    def __init__(self, folder):
        self.phones = CapturedMarket(folder).items
        for snapshot in self.phones.values():
            snapshot['origin'] = {'source_mode':'captured_marketplace','fetched_at':snapshot['fetched_at'],'sha256':snapshot['sha256']}
            snapshot['fetched_at'] = now()
            snapshot['sha256'] = digest({'demo_replay':True,'origin':snapshot['origin'],'replayed_at':snapshot['fetched_at']})
        self.cameras = {}
        self.synthetic = {}
        definitions = [('v1|123456788000|0', 'phone', 'Demo handset · Wi-Fi only · SIM tray missing', 65),
            ('v1|123456788001|0', 'camera', 'Demo DSLR body · standard condition', 220),
            ('v1|123456788002|0', 'camera', 'Demo DSLR body · long title with cosmetic wear and original accessories', 280),
            ('v1|123456788003|0', 'camera', 'Demo camera · above your budget', 999)]
        for identity, category, title, price in definitions:
            raw = {'itemId':identity,'title':title,'seller':{'username':'demo-seller'},'price':{'value':str(price),'currency':'USD'},
                'buyingOptions':['FIXED_PRICE'],'shippingOptions':[{'shippingCostType':'FIXED','shippingCost':{'value':'0','currency':'USD'}}],
                'description':'SIMULATED DEMO LISTING. ' + title,'localizedAspects':[]}
            snapshot = {'raw':raw,'item':normalize_item(raw),'sha256':digest(raw),'fetched_at':now()}
            self.synthetic[identity] = snapshot
            (self.phones if category == 'phone' else self.cameras)[identity] = snapshot

    def item_source_mode(self, identity):
        return 'synthetic' if identity in self.synthetic else 'demo_replay'

    def search(self, query, **kwargs):
        items = self.cameras if 'camera' in query.lower() else self.phones
        return {'query':query,'items':[{'itemId':identity,'title':snapshot['item']['title'],'itemWebUrl':snapshot['raw'].get('itemWebUrl','')} for identity,snapshot in items.items()],
            'fetched_at':now(),'sha256':digest(query),'raw':{'interactive_demo':True}}

    def detail(self, identity):
        return copy.deepcopy((self.phones | self.cameras)[identity])


def demo(root, folder):
    if os.environ.get('LLM_PROVIDER') != 'offline':
        raise ValueError('interactive_demo_requires_offline_provider')
    store, market = Store(root), DemoMarket(folder)
    def factory():
        return GoalWorker(store, goal_model=DemoPlanner(), planner_model=StagingModel(), reviewer_model=StagingModel(), market=market, sources=FixtureSources([]))
    worker = factory()
    service = GoalService(worker)
    owner = 'user_' + hashlib.sha256(b'reviewer').hexdigest()[:32]
    configs = {
        'phone': (200, [('storage_gb','gte',128),('battery_health_pct','gte',90)]),
        'camera': (300, [('shutter_count','lte',50000),('lens_mount','eq','Canon EF')]),
    }
    goals = {}
    for category,(budget,fields) in configs.items():
        event = 'interactive-' + category
        existing = next((g for g in worker.repo.list(owner) if g.get('demo_scenario') == event), None)
        if existing:
            goals[category] = existing['goal_id']
            continue
        requirements = [{'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':budget,'evidence_kind':'seller_statement'}] + [
            {'requirement_id':attribute,'attribute':attribute,'operator':operator,'target':target,'evidence_kind':'observation'} for attribute,operator,target in fields]
        request = 'A used phone at most USD 200 before tax, at least 128 GB storage and at least 90% battery health.' if category == 'phone' else 'A used camera at most USD 300 before tax, shutter count at most 50,000 and a Canon EF lens mount.'
        goal = worker.repo.create(owner, {'event_id':event,'request':request,
            'category':category,'budget_scope':'before_tax','is_simulated':True,'requirements':requirements,
            'deadline_at':(datetime.now(timezone.utc)+timedelta(days=3)).isoformat()})
        worker.repo.mutate(owner,goal['goal_id'],'mark-demo',goal['revision'],{'demo':event},lambda db,current:current.update(demo_scenario=event))
        for _ in range(150):
            if not worker.run_once():
                break
        candidates = worker.repo.candidates(owner,goal['goal_id'])
        selected = [c for c in candidates if c['item_id'] in ('v1|960123040052|0','v1|206631747117|0')] if category == 'phone' else [c for c in candidates if c['item_id'] in ('v1|123456788001|0','v1|123456788002|0')]
        for index,candidate in enumerate(selected):
            values = [('storage_gb',128),('battery_health_pct',93 + index)] if category == 'phone' else [('shutter_count',12000 + 10000 * index),('lens_mount','Canon EF')]
            entries = [{'evidence_id':'demo-' + attribute,'attribute':attribute,'value':value,'kind':'observation','subject':candidate['item_id'],
                'time':'current','certainty':'asserted','text':'SIMULATED DEMO ONLY: this is invented walkthrough evidence for ' + attribute + ' ' + str(value) + ', not a real device inspection.'} for attribute,value in values]
            service.evidence(owner,goal['goal_id'],candidate['candidate_id'],{'event_id':'seed-demo-' + candidate['candidate_id'],'expected_revision':worker.repo.get(owner,goal['goal_id'])['revision'],'evidence':entries})
            for _ in range(100):
                if not worker.run_once():
                    break
        if len(service.view(owner,goal['goal_id'])['recommendations']) != 2:
            raise RuntimeError('interactive_demo_requires_two_reviewed_options_' + category)
        goals[category] = goal['goal_id']
    (Path(root)/'demo.json').write_text(json.dumps({'goals':goals,'scope':'Isolated interactive sandbox. Phone listings replay historical real captures with an explicit simulated replay time and preserved original capture provenance. All unit evidence and model decisions are fixtures. Camera and dual-issue listings are synthetic. No seller sends or payments.'},indent=2))
    return create_goal_app(store, worker_factory=factory, background_workers=2)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--marketplace-snapshots',type=Path,default=ROOT/'docs/evidence/marketplace-handoff-v1-20261102/market')
    parser.add_argument('--port',type=int,default=18094)
    args = parser.parse_args()
    uvicorn.run(demo(args.root,args.marketplace_snapshots),host='127.0.0.1',port=args.port,access_log=False)
