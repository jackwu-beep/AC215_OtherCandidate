import copy
import json
from pathlib import Path
import time

from contracts.purchase_quality import QualityCase, QualityTrace
from ..goal_candidates import priority
from ..purchase_goal_service import GoalService
from ..purchase_goal_worker import GoalWorker
from ..research_sources import FixtureSources
from ..tracking_store import Store, now
from .quality_bundle import artifact, sha256
from .quality_review import load_snapshot


class SnapshotMarket:
    source_mode='marketplace_snapshot'

    def __init__(self,pool,case):
        self.source_mode=case['source_mode']
        self.items={c['candidate_id']:load_snapshot(pool,c) for c in case['candidates']}

    def search(self,query,*,limit=20,offset=0,**kwargs):
        items=list(self.items.items())[offset:offset+limit]
        return {'query':query,'items':[{**s.get('raw',{}),'itemId':i,'title':s['item']['title']} for i,s in items],
            'next_offset':offset+limit if offset+limit<len(self.items) else None,'fetched_at':now(),
            'raw':{'source':'frozen_snapshot_replay','live_marketplace_request':False}}

    def detail(self,identity):
        value=copy.deepcopy(self.items[identity])
        value['source_captured_at']=value.get('fetched_at')
        value.update(fetched_at=now(),evaluation_replay=True)
        return value


def run_case(pool,case,output,models,*,model_mode='fixture'):
    case=QualityCase.model_validate(case).model_dump()
    output=Path(output)
    if output.exists():
        raise ValueError('quality_run_output_must_be_new')
    market=SnapshotMarket(pool,case)
    for event in case['evidence_schedule']:
        if sha256(artifact(pool,event['artifact_file']).read_bytes())!=event['artifact_sha256']:
            raise ValueError('quality_evidence_artifact_changed')
    output.mkdir(parents=True)
    worker=GoalWorker(Store(output/'runtime',database_url=''),goal_model=models['goal'],planner_model=models['planner'],
        reviewer_model=models['reviewer'],market=market,sources=FixtureSources([]))
    service=GoalService(worker);owner='quality-evaluation'
    goal=worker.repo.create(owner,{'event_id':case['case_id'],'request':case['request'],'search_query':case['search_query'] or case['category'],
        'conditions_confirmed':True,'category':case['category'],'requirements':case['requirements'],
        'budget_scope':case['budget_scope'],'limits':case['limits'],
        'is_simulated':True})
    if case['value_priorities']:
        service.value_priorities(owner,goal['goal_id'],{'event_id':'frozen-value-priorities',
            'expected_revision':goal['revision'],'priorities':case['value_priorities'],'confirmed':True})
    identity=goal['goal_id'];started=time.monotonic();screened=None;exclusions={};delivered=set()
    rank=worker.rank
    def capture_rank(job,goal):
        nonlocal screened,exclusions
        rank(job,goal)
        state=service.view(owner,identity)
        with worker.repo.store.connect() as db:
            pending=db.execute("SELECT 1 FROM purchase_goal_jobs WHERE goal_id=? AND kind IN ('SEARCH','DETAIL','REFINE') AND status IN ('QUEUED','RUNNING')",(identity,)).fetchone()
        if state['candidates'] and not pending and screened is None:
            screened=[c['item_id'] for c in state['candidates'] if c['status'] not in ('REJECTED','OUT_OF_SCOPE','UNAVAILABLE')]
            exclusions={c['item_id']:c.get('exclusion_reason',c['status']) for c in state['candidates'] if c['item_id'] not in screened}
    worker.rank=capture_rank
    for _ in range(500):
        processed=worker.run_once()
        state=service.view(owner,identity)
        injected=False
        for event in case['evidence_schedule']:
            if event['source_id'] in delivered or event['available_after_seconds']>time.monotonic()-started:
                continue
            candidate=next((c for c in state['candidates'] if c['item_id']==event['candidate_id']
                and (c.get('case_id') or c.get('admitted')) and c['status'] not in ('REJECTED','OUT_OF_SCOPE','UNAVAILABLE')),None)
            if not candidate or not event['binding_reviewed'] or not event['observations']:
                continue
            if event['action']=='ask_seller' and not candidate.get('case_id'):
                continue
            if any(e['subject']!=candidate['item_id'] for e in event['observations']):
                raise ValueError('quality_evidence_subject_mismatch')
            current=worker.repo.get(owner,identity)
            service.evidence(owner,identity,candidate['candidate_id'],{'event_id':event['source_id'],
                'expected_revision':current['revision'],'evidence':event['observations']})
            delivered.add(event['source_id']);injected=True
        if not processed and not injected:
            break
    else:
        raise ValueError('quality_worker_did_not_idle')
    state=service.view(owner,identity);candidates=state['candidates']
    by_id={c['candidate_id']:c['item_id'] for c in candidates}
    ranked=sorted([c for c in candidates if c['item_id'] in (screened or [])],key=lambda c:priority(state,c)[0])
    missed={c['item_id']:'budget_exhausted' if 'budget' in (state.get('last_error') or '') else
        'evidence_unavailable' if c.get('case_id') and (c.get('result') or {}).get('suitability')=='INSUFFICIENTLY_VERIFIED' else
        'review_blocked' if c.get('case_id') else 'not_allocated' for c in candidates if c['candidate_id'] not in state['recommendations']}
    trace=QualityTrace(case_id=case['case_id'],model_mode=model_mode,discovered=[c['item_id'] for c in candidates],
        screened=screened,screening_exclusions=exclusions,detailed=[c['item_id'] for c in candidates if c.get('snapshot')],
        investigated=[c['item_id'] for c in candidates if c.get('case_id')],ranked=[c['item_id'] for c in ranked],
        recommended=[by_id[i] for i in state['recommendations']],miss_reasons=missed,
        model_requests=state['model_requests_used'],search_requests=state['search_count'],detail_requests=state['detail_count'],
        elapsed_seconds=int(time.monotonic()-started),error_code=state.get('last_error')).model_dump()
    (output/'trace.json').write_text(json.dumps(trace,indent=2)+'\n')
    (output/'state.json').write_text(json.dumps(state,indent=2)+'\n')
    (output/'execution.json').write_text(json.dumps({'source':'frozen_snapshot_replay','is_live_inventory':False,
        'evidence_delivered':sorted(delivered),'seller_messages_sent':0,'marketplace_requests':0,
        'model_mode':model_mode},indent=2)+'\n')
    return trace,state,worker
