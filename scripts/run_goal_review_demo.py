import argparse
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

import uvicorn

from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.ebay import normalize_item
from inspectbeforebuy_api.goals_app import create_goal_app
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test.test_purchase_goal_worker import GoalFixture, MarketFixture



class CapturedMarket:
    source_mode = 'captured_marketplace'

    def __init__(self, folder):
        folder=Path(folder)
        manifest=json.loads((folder/'manifest.json').read_text())
        self.items={row['item_id']:json.loads((folder/row['file']).read_text()) for row in manifest['items']}

    def search(self, query, **kwargs):
        return {'query':query,'items':[{'itemId':key,'title':snapshot['item']['title'],'itemWebUrl':snapshot['raw'].get('itemWebUrl','')} for key,snapshot in self.items.items()],
            'fetched_at':max(snapshot['fetched_at'] for snapshot in self.items.values()),'sha256':digest(list(self.items)), 'raw':{'captured_snapshot_replay':True}}

    def detail(self, item_id):
        return copy.deepcopy(self.items[item_id])

def demo(root, marketplace=None):
    store = Store(root)
    if marketplace:
        market=CapturedMarket(marketplace)
    else:
        market = MarketFixture((160, 120, 110, 29))
        descriptions = ['Specific offered handset. Minor cosmetic scuffs.', 'Wi-Fi ONLY. Will not connect with any network.',
            'SIM TRAY MISSING. Tested and working.', 'One smartphone chosen at random. You may receive a model not pictured.']
        titles = ['Inspected phone · 128 GB', 'Phone · Wi-Fi only · 128 GB', 'Phone · missing SIM tray · 128 GB', 'Random smartphone · unit unspecified']
        for index, snapshot in enumerate(market.items.values()):
            snapshot['raw'].update(title=titles[index], description=descriptions[index],
                localizedAspects=[] if index == 3 else [{'name': 'Storage Capacity', 'value': '128 GB'}])
            snapshot.update(item=normalize_item(snapshot['raw']), sha256=digest(snapshot['raw']))
    def factory():
        return GoalWorker(store, goal_model=GoalFixture(), planner_model=StagingModel(), reviewer_model=StagingModel(), market=market, sources=FixtureSources([]))
    worker = factory()
    owner = 'user_' + hashlib.sha256(b'reviewer').hexdigest()[:32]
    if not worker.repo.list(owner):
        goal = worker.repo.create(owner, {'event_id':'marketplace-handoff-demo' if marketplace else 'review-board-demo','request':'A used phone at most USD 200 before tax, at least 128 GB, battery health at least 90%. Decide within 3 days.',
            'deadline_at':(datetime.now(timezone.utc)+timedelta(days=3)).isoformat(),'budget_scope':'before_tax','is_simulated':True,'requirements':[
                {'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':200,'evidence_kind':'seller_statement'},
                {'requirement_id':'storage','attribute':'storage_gb','operator':'gte','target':128,'evidence_kind':'observation'},
                {'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':'observation'}]})
        for _ in range(100):
            if not worker.run_once():
                break
        if not marketplace:
            candidate=next(c for c in worker.repo.candidates(owner,goal['goal_id']) if c['item_id']==next(iter(market.items)))
            entries=[{'evidence_id':'demo-'+attribute,'attribute':attribute,'value':value,'kind':'observation','subject':candidate['item_id'],
                'time':'current','certainty':'asserted','text':text} for attribute,value,text in [('storage_gb',128,'This offered unit shows Storage 128 GB.'),('battery_health_pct',93,'This offered unit shows Battery Health 93%.')]]
            GoalService(worker).evidence(owner,goal['goal_id'],candidate['candidate_id'],{'event_id':'demo-inspection','expected_revision':worker.repo.get(owner,goal['goal_id'])['revision'],'evidence':entries})
            for _ in range(100):
                if not worker.run_once():
                    break
    goal=worker.repo.list(owner)[0]
    if goal.get('last_error') == 'goal_investigation_budget_exhausted':
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); db.lock('purchase-goal',goal['goal_id'])
            worker.repo.enqueue(db,goal,'RANK','recheck-deferred-fallback')
    (Path(root)/'demo.json').write_text(json.dumps({'goal_id':goal['goal_id'],'scope':'Real eBay snapshots with simulated investigation and no fabricated unit observations' if marketplace else 'All models, listings and inspections are fixtures; zero real model requests'},indent=2))
    return create_goal_app(store, worker_factory=factory, background_workers=2)


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--port',type=int,default=18091)
    parser.add_argument('--marketplace-snapshots',type=Path)
    args=parser.parse_args()
    uvicorn.run(demo(args.root,args.marketplace_snapshots),host='127.0.0.1',port=args.port,access_log=False)
