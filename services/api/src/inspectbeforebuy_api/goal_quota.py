from datetime import datetime, timedelta, timezone
import json
import os


def daily_remaining(db, owner, clock):
    day = datetime.fromtimestamp(clock, timezone.utc).date().isoformat()
    rows = db.execute('SELECT g.owner_id,r.payload FROM purchase_goal_requests r JOIN purchase_goals g ON g.id=r.goal_id').fetchall()
    owners = [user for user, raw in rows if json.loads(raw)['reserved_at'].startswith(day)]
    return max(0, min(int(os.getenv('IBB_GOAL_USER_DAILY_REQUESTS','72')) - owners.count(owner),
        int(os.getenv('IBB_GOAL_GLOBAL_DAILY_REQUESTS','1000')) - len(owners)))


def resume_daily(repo, db, goal, clock):
    owner, identity = goal['owner_id'], goal['goal_id']
    step = goal.get('daily_quota_step')
    if step and step['requirements_revision'] != goal['requirements_revision']:
        goal.pop('daily_quota_step',None)
        step = None
    waiting = []
    for raw, in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=?',(identity,)):
        candidate = json.loads(raw)
        if (not candidate.get('case_id') or candidate['requirements_revision'] != goal['requirements_revision']
                or candidate['status'] != 'BUDGET_EXHAUSTED' or (candidate.get('user_feedback') or {}).get('decision') == 'reject'):
            continue
        row = db.execute('SELECT payload FROM research_cases WHERE id=?',(candidate['case_id'],)).fetchone()
        record = json.loads(row[0]) if row else {}
        if (record.get('last_error') == 'daily_goal_model_budget_exhausted' and record.get('lifecycle') == 'OPEN'
                and not record.get('paused') and record.get('purchase_goal_owner') == owner and record.get('purchase_goal_id') == identity
                and record.get('purchase_goal_requirements_revision') == goal['requirements_revision']):
            waiting.append(candidate)
    if not step and not waiting:
        goal.pop('quota_wait',None)
        return
    if db.execute("SELECT 1 FROM purchase_goal_jobs WHERE goal_id=? AND requirements_revision=? AND kind IN ('PLAN','REFINE','DETAIL','INVESTIGATE') AND status IN ('QUEUED','RUNNING')",(identity,goal['requirements_revision'])).fetchone():
        return
    requests = db.execute('SELECT status,payload FROM purchase_goal_requests WHERE goal_id=?',(identity,)).fetchall()
    if len(requests) >= goal['limits']['model_requests']:
        goal.pop('quota_wait',None)
        goal.update(phase='NEEDS_ATTENTION',last_error='goal_model_budget_exhausted')
        return
    if any(status in ('STARTED','UNKNOWN','LATE_RESULT') for status, _ in requests):
        goal.pop('quota_wait',None)
        goal.update(phase='NEEDS_ATTENTION',last_error='goal_prior_model_outcome_unknown')
        return
    available = daily_remaining(db,owner,clock)
    if not available:
        reset = datetime.fromtimestamp(clock,timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0) + timedelta(days=1)
        goal['quota_wait'] = {'reason':'daily_goal_model_budget_exhausted','resume_after':reset.isoformat(),'automatic':True}
        goal.update(phase='WAITING',last_error=None)
        return
    resumed = False
    if step:
        pending = db.execute("SELECT 1 FROM purchase_goal_jobs WHERE goal_id=? AND kind=? AND status IN ('QUEUED','RUNNING')",(identity,step['kind'])).fetchone()
        if not pending:
            epoch = goal.get('daily_resume_count',0) + 1
            repo.enqueue(db,goal,step['kind'],['daily-resume',epoch],payload={k:v for k,v in step['payload'].items() if k!='_queued_at'})
            goal['daily_resume_count'] = epoch
            resumed = True
        goal.pop('daily_quota_step',None)
    remaining = min(available,goal['limits']['parallel_investigations'])
    for candidate in waiting:
        if not remaining:
            break
        case_id = candidate['case_id']
        if db.execute("SELECT 1 FROM research_requests WHERE run_id=? AND status IN ('STARTED','UNKNOWN','LATE_RESULT')",(case_id,)).fetchone():
            continue
        if db.execute("SELECT 1 FROM purchase_goal_jobs WHERE candidate_id=? AND kind='INVESTIGATE' AND status IN ('QUEUED','RUNNING')",(candidate['candidate_id'],)).fetchone():
            continue
        try:
            age = clock - datetime.fromisoformat(candidate['snapshot']['fetched_at'].replace('Z','+00:00')).timestamp()
            stale = age < 0 or age >= 3600
        except (KeyError,ValueError,TypeError,AttributeError):
            stale = True
        if stale and goal['detail_count'] >= goal['limits']['candidate_details']:
            goal.update(phase='NEEDS_ATTENTION',last_error='goal_detail_budget_exhausted')
            repo.notice(db,goal,'daily_refresh_allowance:'+candidate['candidate_id'],'The saved listing needs fresh facts before analysis can resume. Its detail allowance is exhausted.')
            continue
        epoch = candidate.get('daily_resume_count',0) + 1
        candidate.update(daily_resume_count=epoch,result_invalidated=True,version=candidate['version']+1)
        if stale:
            candidate.update(daily_resume_pending=True,status='REFRESH_QUEUED')
        db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),candidate['candidate_id']))
        if stale:
            goal['detail_count'] += 1
        repo.enqueue(db,goal,'DETAIL' if stale else 'INVESTIGATE',['daily-resume',candidate['candidate_id'],epoch],
            candidate_id=candidate['candidate_id'],payload={} if stale else {'resume_case':True})
        remaining -= 1
        resumed = True
    goal.pop('quota_wait',None)
    if resumed:
        goal.update(phase='INVESTIGATING',last_error=None)
