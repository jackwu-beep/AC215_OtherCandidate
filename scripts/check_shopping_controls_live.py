import argparse
import json
from pathlib import Path
import sqlite3
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'services/api/src'),str(ROOT)]

from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.goal_comparison import compare
from inspectbeforebuy_api.llm import JsonModel,ModelError,ModelSettings
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker,goal_role_settings
from inspectbeforebuy_api.research_sources import SourceBackend,SourceError
from inspectbeforebuy_api.tracking_store import Store,now
from scripts.run_live_purchase_goals import BudgetMarket,TrialBudget


def write(path,data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')


class ClosedSources(SourceBackend):
    def __init__(self):
        self.rag_url=''

    def capabilities(self):
        return {name:False for name in ('search_knowledge','search_web','search_community','read_source','read_comments','read_xiaohongshu')}

    def blocked(self,*args,**kwargs):
        raise SourceError('external_research_not_in_approved_scope')

    search_knowledge=search_web=search_community=read_source=read_comments=blocked


class ScopedModel:
    def __init__(self,native,approval,global_budget,freeze,role):
        self.native,self.settings=native,native.settings
        self.approval,self.global_budget,self.freeze,self.role=approval,global_budget,freeze,role
        self.candidates={c['candidate_id'] for c in freeze['candidates']}

    def allows_candidate(self,goal_id,candidate_id):
        return goal_id==self.freeze['goal_id'] and candidate_id in self.candidates

    def complete(self,packet):
        state=json.loads(packet[-1]['content'])
        memory=state.get('goal_working_memory') or {}
        candidate=memory.get('focus_candidate_id')
        if not self.allows_candidate(memory.get('goal_id'),candidate) or memory.get('requirements_revision')!=self.freeze['requirements_revision']:
            raise ModelError('approved_scope_changed')
        key=self.role+':'+candidate
        self.approval.take('model',key)
        self.global_budget.take('model','shopping-controls-v1:'+key)
        return self.native.complete(packet)


class RefreshMarket(BudgetMarket):
    def __init__(self,global_budget,approval,freeze):
        super().__init__(global_budget)
        self.approval=approval
        self.allowed={c['item_id'] for c in freeze['candidates']}

    def _json(self,method,url,**kwargs):
        from urllib.parse import urlsplit
        self.approval.take('ebay',urlsplit(url).path)
        return super()._json(method,url,**kwargs)

    def detail(self,item_id):
        if item_id not in self.allowed:
            raise ValueError('listing_not_in_approved_scope')
        return super().detail(item_id)

    def search(self,*args,**kwargs):
        raise ValueError('search_not_in_approved_scope')


class ReviewWorker(GoalWorker):
    def case(self,job,goal,candidate):
        engine,record=super().case(job,goal,candidate)
        with self.repo.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case',record['case_id'])
            record=engine.repo.get(record['case_id'])
            if not record.get('shopping_review_limits'):
                record['limits'].update(model_requests=4,search_requests=1,read_requests=1,turns=6)
                record['shopping_review_limits']=True
                engine.repo._write(db,record)
        return engine,record


def counts(budget):
    with sqlite3.connect(budget.path) as db:
        return {kind:count for kind,count in db.execute('SELECT kind,COUNT(*) FROM calls GROUP BY kind')}


def revalidate(root,folder,freeze_path):
    freeze=json.loads(freeze_path.read_text())
    approval=TrialBudget(folder,{'model':0,'ebay':0})
    global_budget=TrialBudget(root,{'model':13,'ebay':60})
    before=counts(approval)
    models={role:ScopedModel(JsonModel(goal_role_settings(role)),approval,global_budget,freeze,role) for role in ('planner','reviewer')}
    worker=ReviewWorker(Store(root),goal_model=JsonModel(ModelSettings()),planner_model=models['planner'],reviewer_model=models['reviewer'],
        market=RefreshMarket(global_budget,approval,freeze),sources=ClosedSources())
    with worker.repo.store.connect() as db:
        owner=db.execute('SELECT owner_id FROM purchase_goals WHERE id=?',(freeze['goal_id'],)).fetchone()[0]
    identity=freeze['goal_id'];goal=worker.repo.get(owner,identity)
    if goal['requirements_revision']!=freeze['requirements_revision']:
        raise ValueError('frozen_goal_changed')
    service=GoalService(worker)
    records=[]
    for candidate in freeze['candidates']:
        record=service.detail(owner,identity,candidate['candidate_id'])['investigation']
        if not record or record.get('review_history') or not record.get('review_pending'):
            continue
        goal=worker.repo.get(owner,identity)
        service.action(owner,identity,{'event_id':'shopping-review-v1-known-response','expected_revision':goal['revision'],
            'action':'continue_candidate','candidate_id':candidate['candidate_id']})
        with worker.repo.store.connect() as db:
            job=db.execute("SELECT id FROM purchase_goal_jobs WHERE goal_id=? AND candidate_id=? AND kind='INVESTIGATE' AND status='QUEUED' ORDER BY rowid DESC LIMIT 1",(identity,candidate['candidate_id'])).fetchone()
        if not job or not worker.run_once(job[0]):
            raise ValueError('known_review_not_processed')
        updated=service.detail(owner,identity,candidate['candidate_id'])['investigation']
        records.append({'candidate_id':candidate['candidate_id'],'status':updated['status'],'last_error':updated['last_error'],
            'result':updated['result'],'protocol_repairs':updated.get('response_protocol_repairs')})
    after=counts(approval)
    if after!=before:
        raise ValueError('known_response_revalidation_dispatched_new_request')
    write(folder/'known-review-replay.json',{'new_model_calls':0,'before':before,'after':after,'records':records})
    print(json.dumps({'new_model_calls':0,'records':[{'candidate_id':r['candidate_id'],'status':r['status'],'last_error':r['last_error']} for r in records]}))


def repair_revision(root,folder,freeze_path):
    freeze=json.loads(freeze_path.read_text())
    caps={role+':'+c['candidate_id']:n for c in freeze['candidates'] for role,n in [('planner',3),('reviewer',1)]}
    approval=TrialBudget(folder,{'model':8,'ebay':3},caps)
    global_budget=TrialBudget(root,{'model':13,'ebay':60})
    models={role:ScopedModel(JsonModel(goal_role_settings(role)),approval,global_budget,freeze,role) for role in ('planner','reviewer')}
    worker=ReviewWorker(Store(root),goal_model=JsonModel(ModelSettings()),planner_model=models['planner'],reviewer_model=models['reviewer'],
        market=RefreshMarket(global_budget,approval,freeze),sources=ClosedSources())
    repo=worker.repo;identity=freeze['goal_id']
    with repo.store.connect() as db:owner=db.execute('SELECT owner_id FROM purchase_goals WHERE id=?',(identity,)).fetchone()[0]
    service=GoalService(worker);goal=repo.get(owner,identity)
    if goal['requirements_revision']!=freeze['requirements_revision']:
        raise ValueError('frozen_goal_changed')
    before=counts(approval)
    for candidate in freeze['candidates']:
        record=service.detail(owner,identity,candidate['candidate_id'])['investigation']
        if not record or record.get('last_error')!='review_requires_revision':continue
        marker=folder/(candidate['candidate_id']+'-repair-start.json')
        if marker.exists() and json.loads(marker.read_text())['before']!=counts(approval):raise ValueError('repair_already_attempted')
        write(marker,{'started_at':now(),'before':before})
        engine=worker.engine({})
        with repo.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case',record['case_id'])
            latest=engine.repo.get(record['case_id'])
            latest['limits']['model_requests']=4
            engine.repo._write(db,latest)
        service.action(owner,identity,{'event_id':'shopping-review-v1-planner-repair','expected_revision':repo.get(owner,identity)['revision'],
            'action':'continue_candidate','candidate_id':candidate['candidate_id']})
        with repo.store.connect() as db:
            job=db.execute("SELECT id FROM purchase_goal_jobs WHERE goal_id=? AND candidate_id=? AND kind='INVESTIGATE' AND status='QUEUED' ORDER BY rowid DESC LIMIT 1",(identity,candidate['candidate_id'])).fetchone()
        if not job or not worker.run_once(job[0]):raise ValueError('repair_not_processed')
        updated=service.detail(owner,identity,candidate['candidate_id'])['investigation']
        write(folder/'planner-repair.json',{'candidate_id':candidate['candidate_id'],'before':before,'after':counts(approval),
            'status':updated['status'],'last_error':updated['last_error'],'record':updated})
        print(json.dumps({'candidate_id':candidate['candidate_id'],'before':before,'after':counts(approval),'status':updated['status'],'last_error':updated['last_error']}))


def final_review(root,folder,freeze_path):
    freeze=json.loads(freeze_path.read_text())
    candidate_id=freeze['candidates'][0]['candidate_id']
    caps={role+':'+c['candidate_id']:n for c in freeze['candidates'] for role,n in [('planner',3),('reviewer',1)]}
    caps.update({'planner:'+candidate_id:2,'reviewer:'+candidate_id:2})
    approval=TrialBudget(folder,{'model':8,'ebay':3},caps)
    global_budget=TrialBudget(root,{'model':13,'ebay':60})
    models={role:ScopedModel(JsonModel(goal_role_settings(role)),approval,global_budget,freeze,role) for role in ('planner','reviewer')}
    worker=ReviewWorker(Store(root),goal_model=JsonModel(ModelSettings()),planner_model=models['planner'],reviewer_model=models['reviewer'],
        market=RefreshMarket(global_budget,approval,freeze),sources=ClosedSources())
    repo=worker.repo;identity=freeze['goal_id'];service=GoalService(worker)
    with repo.store.connect() as db:owner=db.execute('SELECT owner_id FROM purchase_goals WHERE id=?',(identity,)).fetchone()[0]
    goal=repo.get(owner,identity)
    if goal['requirements_revision']!=freeze['requirements_revision']:raise ValueError('frozen_goal_changed')
    marker=folder/'final-review-allocation.json'
    if marker.exists():raise ValueError('final_review_already_attempted')
    write(marker,{'approved_at':now(),'global_max':8,'role_caps':caps,'before':counts(approval)})
    detail=service.detail(owner,identity,candidate_id)
    record=detail['investigation'];engine=worker.engine({})
    if record['status']!='WAITING' or len(record['pending_tasks'])!=1 or not record.get('review_history'):
        raise ValueError('unexpected_final_review_state')
    with repo.store.connect() as db:
        db.execute('BEGIN IMMEDIATE');db.lock('research-case',record['case_id'])
        record=engine.repo.get(record['case_id'])
        record.update(review_pending=True,status='QUEUED',result_fresh=False)
        record['limits']['model_requests']=4
        engine.repo._write(db,record)
        engine.repo._queue(db,record,'shopping-review-v1-final-independent-review')
        latest=repo.get(owner,identity,db)
        job_id=repo.enqueue(db,latest,'INVESTIGATE','shopping-review-v1-final-independent-review',candidate_id=candidate_id)
    if not worker.run_once(job_id):raise ValueError('final_review_not_processed')
    updated=service.detail(owner,identity,candidate_id)['investigation']
    write(folder/'final-review.json',{'candidate_id':candidate_id,'counts':counts(approval),'record':updated})
    print(json.dumps({'candidate_id':candidate_id,'counts':counts(approval),'status':updated['status'],
        'last_error':updated['last_error'],'review':(updated.get('result') or {}).get('review')},ensure_ascii=False))


def run(root,folder,freeze_path):
    freeze=json.loads(freeze_path.read_text())
    ids={c['candidate_id'] for c in freeze['candidates']}
    if len(ids)!=2 or freeze['requested_additional_model_calls']!=8 or freeze['per_candidate']!={'max_planner_calls':3,'max_reviewer_calls':1}:
        raise ValueError('unexpected_frozen_allowance')
    folder.mkdir(parents=True,exist_ok=True)
    approval=TrialBudget(folder,{'model':8,'ebay':3},{role+':'+c:limit for c in ids for role,limit in [('planner',3),('reviewer',1)]})
    global_budget=TrialBudget(root,{'model':13,'ebay':60})
    store=Store(root)
    models={role:ScopedModel(JsonModel(goal_role_settings(role)),approval,global_budget,freeze,role) for role in ('planner','reviewer')}
    if not all(m.settings.configured for m in models.values()):
        raise ValueError('model_configuration_unavailable')
    worker=ReviewWorker(store,goal_model=JsonModel(ModelSettings()),planner_model=models['planner'],reviewer_model=models['reviewer'],
        market=RefreshMarket(global_budget,approval,freeze),sources=ClosedSources())
    service,repo=GoalService(worker),worker.repo
    with store.connect() as db:
        row=db.execute('SELECT owner_id FROM purchase_goals WHERE id=?',(freeze['goal_id'],)).fetchone()
    if not row:
        raise ValueError('frozen_goal_missing')
    owner=row[0];identity=freeze['goal_id']
    def current():
        goal=repo.get(owner,identity)
        if goal['requirements_revision']!=freeze['requirements_revision'] or goal['requirements']!=freeze['requirements'] or goal['lifecycle']!='OPEN':
            raise ValueError('frozen_goal_changed')
        return goal
    current()
    for row in freeze['candidates']:
        candidate=repo.candidate(owner,identity,row['candidate_id'])
        if candidate['item_id']!=row['item_id'] or candidate.get('case_id'):
            raise ValueError('unexpected_frozen_candidate_state')
    preflight=folder/'preflight.json'
    if preflight.exists():
        raise ValueError('approved_run_already_started_no_automatic_retry')
    write(preflight,{'started_at':now(),'freeze_sha256':digest(freeze),'global_before':counts(global_budget),
        'models':{role:m.settings.execution_config() for role,m in models.items()},'max_new_model_calls':8,'source_capabilities':worker.sources.capabilities()})
    def drain(kinds):
        for _ in range(60):
            current()
            with store.connect() as db:
                jobs=db.execute("SELECT id,kind,candidate_id FROM purchase_goal_jobs WHERE goal_id=? AND requirements_revision=? AND status='QUEUED' ORDER BY rowid",(identity,freeze['requirements_revision'])).fetchall()
            selected=next((j for j in jobs if j[1] in kinds and (not j[2] or j[2] in ids)),None)
            if not selected:return
            worker.run_once(selected[0])
        raise ValueError('approved_run_step_limit')
    try:
        for candidate in freeze['candidates']:
            goal=current()
            service.action(owner,identity,{'event_id':'shopping-review-v1-refresh:'+candidate['candidate_id'],
                'expected_revision':goal['revision'],'action':'refresh_candidate','candidate_id':candidate['candidate_id']})
        drain(('DETAIL','RANK'))
        drain(('INVESTIGATE','RANK'))
        for candidate in freeze['candidates']:
            goal=current()
            saved=repo.candidate(owner,identity,candidate['candidate_id'])
            if not saved.get('case_id'):continue
            engine=worker.engine({})
            record=engine.repo.get(saved['case_id'])
            if record['status'] not in ('WAITING','EXHAUSTED') or record.get('review_history'):continue
            if not record.get('result_fresh') or not record.get('checks'):continue
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                db.lock('research-case',record['case_id'])
                record=engine.repo.get(record['case_id'])
                spent=db.execute('SELECT COUNT(*) FROM research_requests WHERE run_id=?',(record['case_id'],)).fetchone()[0]
                record.update(review_pending=True,status='QUEUED',result_fresh=False)
                record['limits']['model_requests']=spent+1
                engine.repo._write(db,record)
                engine.repo._queue(db,record,'shopping-review-v1-independent-audit')
                latest=repo.get(owner,identity,db)
                repo.enqueue(db,latest,'INVESTIGATE',['shopping-review-v1-independent-audit',saved['candidate_id']],candidate_id=saved['candidate_id'])
            drain(('INVESTIGATE','RANK'))
    finally:
        records=[]
        for candidate in freeze['candidates']:
            detail=service.detail(owner,identity,candidate['candidate_id'])
            record=detail['investigation']
            records.append({'candidate_id':candidate['candidate_id'],'investigation':record})
            if record:
                write(folder/(candidate['candidate_id']+'-trace.json'),worker.engine({}).repo.trace(record['case_id']))
        write(folder/'records.json',records)
        report=compare(service,owner,identity,[c['candidate_id'] for c in freeze['candidates']])
        write(folder/'comparison.json',report)
        requests=[r for r in repo.requests(owner,identity) if r['config'].get('candidate_id') in ids]
        write(folder/'requests.json',requests)
        write(folder/'summary.json',{'finished_at':now(),'scope':freeze,'new_attempts':counts(approval),'global_after':counts(global_budget),
            'investigated_count':report['investigated_count'],'purchase_recommendations':report['purchase_recommendations'],
            'reviews':[{'candidate_id':r['candidate_id'],'status':(r['investigation'] or {}).get('status'),
                'last_error':(r['investigation'] or {}).get('last_error'),'review':((r['investigation'] or {}).get('result') or {}).get('review')} for r in records]})
    print(json.dumps(json.loads((folder/'summary.json').read_text()),ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--freeze',type=Path,required=True)
    parser.add_argument('--approved-eight-calls',action='store_true',required=True)
    parser.add_argument('--revalidate-known-review',action='store_true')
    parser.add_argument('--repair-after-review',action='store_true')
    parser.add_argument('--approved-final-review-reallocation',action='store_true')
    args=parser.parse_args()
    (final_review if args.approved_final_review_reallocation else repair_revision if args.repair_after_review else revalidate if args.revalidate_known_review else run)(args.root,args.output,args.freeze)
