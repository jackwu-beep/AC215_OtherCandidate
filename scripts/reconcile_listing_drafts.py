import argparse
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from contracts.investigation import PlannerDecision
from inspectbeforebuy_api.goal_listing_assessment import seed_evidence
from inspectbeforebuy_api.investigator import Investigator, assess
from inspectbeforebuy_api.purchase_goal_store import GoalRepository
from inspectbeforebuy_api.tracking_store import Store


def reconcile(root, goal_id):
    store = Store(root)
    repo = GoalRepository(store)
    engine = Investigator(store)
    with store.connect() as db:
        row = db.execute('SELECT owner_id FROM purchase_goals WHERE id=?', (goal_id,)).fetchone()
        if not row:
            raise ValueError('goal_not_found')
        owner = row[0]
        active = db.execute("SELECT 1 FROM purchase_goal_jobs WHERE goal_id=? AND status='RUNNING'", (goal_id,)).fetchone()
        if active:
            raise ValueError('stop_workers_before_reconciling_drafts')
    goal = repo.get(owner, goal_id)
    result = []
    for candidate in repo.candidates(owner, goal_id):
        if not candidate.get('case_id'):
            continue
        record = engine.repo.get(candidate['case_id'])
        if record['status'] != 'WAITING' or record.get('purchase_goal_requirements_revision') != goal['requirements_revision']:
            continue
        received = [r for r in engine.repo.trace(record['case_id'])['model_requests']
            if r.get('config', {}).get('role') == 'planner' and r.get('output', {}).get('data')]
        if not received:
            continue
        actions = [a for a in received[-1]['output']['data'].get('actions', []) if a['tool'] == 'prepare_seller_question']
        key = 'listing-draft-reconciliation-v4:' + str(record['revision'])
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            record['listing_evidence_ids'] = [e['evidence_id'] for e in seed_evidence(candidate)]
            engine.repo._write(db, record)
            engine.repo._queue(db, record, key)
        job = engine.repo.claim('listing-draft-reconciliation', only_case=record['case_id'])
        if not job:
            continue
        record = engine.repo.get(record['case_id'])
        decision = PlannerDecision.model_validate({'schema_version':'investigation-plan-v1', 'checks':[], 'assertions':[],
            'assumptions':[], 'actions':actions, 'disposition':'WAIT', 'reason':'Reconcile stored unsent questions against current supported checks'})
        engine.apply_received_decision(job, record, decision)
        record.update(result={**assess(record), 'as_of_input':record['input_fingerprint']}, result_fresh=True, status='WAITING')
        engine.repo.audit(job,'listing_drafts_reconciled',{'stored_request_key':received[-1]['request_key']},
            {'new_model_calls':0,'seller_messages_sent':0,'pending_task_ids':[t['task_id'] for t in record['pending_tasks']]},'SUCCEEDED')
        if not engine.repo.save(job,record,done=True):
            raise ValueError('draft_reconciliation_lost_lease')
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            candidate.update(result=copy.deepcopy(record['result']),case_revision=record['revision'])
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),candidate['candidate_id']))
        result.append({'candidate_id':candidate['candidate_id'],'pending_tasks':len(record['pending_tasks']),
            'findings':[(f['attribute'],f['requirement_status']) for f in record['result']['findings']]})
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--goal-id', required=True)
    args = parser.parse_args()
    print(json.dumps(reconcile(args.root,args.goal_id),ensure_ascii=False))
