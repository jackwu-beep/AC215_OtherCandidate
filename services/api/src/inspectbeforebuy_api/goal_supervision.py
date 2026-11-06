from datetime import datetime, timezone
import json

from .agent.tools import digest
from .tracking_store import Conflict


def stamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def summary(goal, candidates, clock, kind):
    current = [c for c in candidates if c['requirements_revision'] == goal['requirements_revision']]
    fresh = []
    for c in current:
        try:
            if c['candidate_id'] in goal['recommendations'] and 0 <= clock - stamp(c['snapshot']['fetched_at']) <= 3600:
                fresh.append(c['candidate_id'])
        except (KeyError, ValueError):
            pass
    return {'kind': kind, 'at': datetime.fromtimestamp(clock, timezone.utc).isoformat(),
        'requirements_revision': goal['requirements_revision'], 'requirements': (goal.get('intent') or {}).get('requirements', goal['requirements']),
        'recommendations': fresh,
        'alternatives': [c['candidate_id'] for c in current if c['candidate_id'] not in fresh and c['status'] not in ('REJECTED', 'UNAVAILABLE', 'OUT_OF_SCOPE')],
        'missing_evidence': [{'candidate_id': c['candidate_id'], 'status': c['status'],
            'reason': c.get('exclusion_reason') or (c.get('result') or {}).get('reason')} for c in current if c['candidate_id'] not in fresh],
        'tradeoffs': ['Budget scope: ' + goal['budget_scope'], 'Unknown facts remain unverified; requirements were not relaxed.'],
        'stop_reason': goal.get('last_error') or ('decision_deadline' if kind == 'final' else None)}


def supervise(repo, db, goal, clock, deadline):
    candidates = [json.loads(r[0]) for r in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=?', (goal['goal_id'],))]
    jobs = db.execute("SELECT id,status,lease_until,payload FROM purchase_goal_jobs WHERE goal_id=? AND status IN ('QUEUED','RUNNING')", (goal['goal_id'],)).fetchall()
    recent_worker = db.execute('SELECT 1 FROM purchase_goal_workers WHERE seen>?', (clock - 180,)).fetchone()
    abandoned = [r[0] for r in jobs if r[1] == 'QUEUED' and clock - json.loads(r[3]).get('_queued_at', stamp(goal['last_progress_at'])) >= 300]
    expired = [r[0] for r in jobs if r[1] == 'RUNNING' and r[2] <= clock]
    requests = db.execute('SELECT COUNT(*) FROM purchase_goal_requests WHERE goal_id=?', (goal['goal_id'],)).fetchone()[0]
    exhausted = []
    if requests >= goal['limits']['model_requests']:
        exhausted.append('model requests')
    viable=any((c.get('case_id') or c.get('admitted')) and (c.get('result') or {}).get('suitability')!='UNSUITABLE'
        and c['status'] not in ('REJECTED','UNAVAILABLE','OUT_OF_SCOPE') for c in candidates)
    if not jobs and not goal['recommendations'] and not viable and len(repo.admitted(db, goal)) >= goal['limits']['investigations']:
        exhausted.append('candidate investigations')
    if goal.get('quota_wait'):
        reason = 'daily_allowance_wait'
    elif goal.get('provider_retry_after', 0) > clock:
        reason = 'provider_backoff'
    elif expired:
        reason = 'expired_lease'
        repo.notice(db, goal, 'expired_leases:' + digest(expired), 'An interrupted step is ready for lease recovery. Saved request receipts prevent blind model retries.')
    elif abandoned and not recent_worker:
        reason = 'worker_unavailable'
        repo.notice(db, goal, 'worker_unavailable:' + digest(abandoned), 'Queued work has no recent worker heartbeat. Restore the worker or queue delivery; no extra analysis was requested.')
    elif exhausted:
        reason = 'allowance_exhausted'
        repo.notice(db, goal, 'allowance_exhausted:' + digest(exhausted), 'Exhausted allowance: ' + ', '.join(exhausted) + '. Review saved results or explicitly expand the allowance.')
    elif jobs:
        reason = 'work_in_progress'
    elif goal['recommendations']:
        reason = 'ready_to_decide'
    elif ((goal.get('freshness_policy') or {}).get('mode') == 'decision_window'
            and clock < goal['freshness_policy']['refresh_at']
            and any(c.get('result_fresh') and not c.get('result_invalidated') and (c.get('result') or {}).get('suitability') == 'SUITABLE' for c in candidates)):
        reason = 'waiting_for_decision_refresh'
    elif any(c['status'] in ('WAITING', 'COMPLETE', 'NEEDS_INPUT') and (c.get('result') or {}).get('suitability') != 'UNSUITABLE' for c in candidates):
        reason = 'waiting_for_evidence'
    elif goal['phase'] == 'NEEDS_INPUT':
        reason = 'waiting_for_clarification'
    else:
        reason = 'no_viable_candidate'
    previous = goal.get('supervision', {})
    next_check = previous.get('next_check_at', 0)
    if previous.get('reason') != reason or next_check <= clock:
        next_check = clock + (300 if jobs else 3600)
    goal['supervision'] = {'reason': reason, 'next_check_at': next_check}
    due = [goal['supervision']['next_check_at']]
    if reason == 'provider_backoff':
        due.append(goal['provider_retry_after'])
    if deadline:
        due.append(max(clock, deadline))
        if deadline - clock <= 86400 and goal.get('deadline_summary', {}).get('requirements_revision') != goal['requirements_revision']:
            goal['deadline_summary'] = summary(goal, candidates, clock, 'pre_deadline')
            repo.notice(db, goal, 'pre_deadline', 'Your decision deadline is approaching. A saved comparison lists current recommendations, alternatives and missing evidence.')
    policy = goal.get('freshness_policy') or {}
    if policy.get('mode') == 'decision_window' and clock < policy['refresh_at']:
        due.append(policy['refresh_at'])
    for candidate in candidates:
        if policy.get('mode') == 'decision_window' and clock < policy['refresh_at']:
            break
        if candidate.get('result_fresh') and not candidate.get('result_invalidated'):
            try:
                due.append(max(clock + 60, stamp(candidate['snapshot']['fetched_at']) + 3000))
            except (KeyError, ValueError):
                pass
    goal['supervision']['next_check_at'] = min(due)
    elapsed = clock - stamp(goal['last_progress_at'])
    if reason == 'no_viable_candidate' and not jobs and elapsed >= 3600 and goal.get('plan'):
        fingerprint = digest([goal['requirements_revision'], goal.get('strategy_revision', 1),
            goal.get('search_receipts', []), [(c['candidate_id'], c['status']) for c in candidates]])
        allowed = (requests + 3 <= goal['limits']['model_requests'] and goal['search_count'] < goal['limits']['search_requests']
            and goal['detail_count'] < goal['limits']['candidate_details'] and len(repo.admitted(db, goal)) < goal['limits']['investigations']
            and len(goal.get('strategy_history', [])) < goal['limits'].get('strategy_changes', 2))
        if allowed and goal.get('watchdog_strategy_fingerprint') != fingerprint:
            try:
                repo.replan(db, goal, 'No viable candidates remain in the searched scope', 'watchdog:' + fingerprint)
                goal['watchdog_strategy_fingerprint'] = fingerprint
                goal['supervision']['reason'] = 'bounded_strategy_change'
            except (Conflict, ValueError):
                goal['supervision']['reason'] = 'strategy_requires_user_attention'
        elif not allowed:
            repo.notice(db, goal, 'no_viable_pool', 'No viable candidate remains in the searched scope. Saved limits prevent another full search; revise the goal or explicitly change its allowance.')
