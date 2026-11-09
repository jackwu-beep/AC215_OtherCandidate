from collections import Counter


def progress(repo, goal, candidates):
    with repo.store.connect() as db:
        rows = db.execute("SELECT kind,status,candidate_id FROM purchase_goal_jobs WHERE goal_id=? AND requirements_revision=? AND status IN ('QUEUED','RUNNING')",
            (goal['goal_id'],goal['requirements_revision'])).fetchall()
    active = Counter(row[0] for row in rows if row[1] == 'RUNNING')
    queued = Counter(row[0] for row in rows if row[1] == 'QUEUED')
    live = not goal.get('is_simulated') and all(c.get('source_mode') == 'live_marketplace' for c in candidates)
    reason = (goal.get('supervision') or {}).get('reason')
    error = goal.get('last_error')
    if goal['lifecycle'] != 'OPEN':
        stage, text = 'STOPPED', 'This search is ' + goal['lifecycle'].lower() + '.'
    elif goal.get('quota_wait') and not active:
        stage, text = 'RATE_LIMITED', 'Daily analysis allowance reached. Saved work will resume automatically when allowance is available. Reset: ' + goal['quota_wait']['resume_after'] + '.'
    elif active:
        stage = 'SEARCHING' if active['SEARCH'] else 'READING_LISTINGS' if active['DETAIL'] else 'INVESTIGATING' if active['INVESTIGATE'] or active['REFINE'] else 'PREPARING'
        text = {'SEARCHING':'Searching eBay for matching listings…' if live else 'Searching the demo catalogue…',
            'READING_LISTINGS':'Reading listing details. Candidates appear as they arrive.',
            'INVESTIGATING':'Investigating candidates. Findings update here automatically.',
            'PREPARING':'Preparing your search…'}[stage]
    elif error == 'goal_investigation_budget_exhausted':
        stage, text = 'INVESTIGATION_LIMIT', 'The initial candidate investigation limit has been reached. Review saved findings and evidence; other candidates remain available.'
    elif error or reason in ('allowance_exhausted','worker_unavailable','provider_backoff','expired_lease'):
        stage = 'PAUSED'
        text = 'Listings are saved. Investigation is paused because analysis is not enabled.' if error == 'investigation_model_not_enabled' else (
            'Work is paused: the investigation allowance has been reached. Saved candidates remain available.' if reason == 'allowance_exhausted'
            else 'This search needs attention. Saved candidates remain available; see the issue below.')
        text = {'ebay_timeout':'eBay timed out. Saved listings remain available. Use Search again to retry.',
            'ebay_access_denied':'eBay rejected the connection. Check the marketplace connection before retrying.',
            'ebay_not_configured':'The eBay connection is not configured. Your search is saved.',
            'ebay_trial_allowance_exhausted':'The eBay test allowance has been reached. Saved listings remain available.',
            'ebay_rate_limited':'eBay is limiting requests. Your candidates are saved; retry later.'}.get(error,text)
    elif queued:
        stage, text = 'QUEUED', 'Your search is queued. Candidates and findings will appear here automatically.'
    elif goal['recommendations']:
        stage, text = 'READY', 'Reviewed options are ready to compare.'
    elif not candidates and goal.get('search_count'):
        stage, text = 'NO_RESULTS', 'No listings found in this search. Try a different search phrase.'
    elif candidates:
        stage, text = 'WAITING_FOR_EVIDENCE', 'Listings are loaded. Review outstanding evidence and seller questions.'
    else:
        stage, text = 'QUEUED', 'Preparing your search…'
    running = {row[2]:row[0] for row in rows if row[2] and row[1] == 'RUNNING'}
    waiting = {row[2]:row[0] for row in rows if row[2] and row[1] == 'QUEUED'}
    for candidate in candidates:
        candidate['active_step'] = running.get(candidate['candidate_id'])
        candidate['queued_step'] = waiting.get(candidate['candidate_id'])
    return {'stage':stage,'message':text,'busy':bool(active or queued) and stage not in ('STOPPED','PAUSED'),
        'active':dict(active),'queued':dict(queued),'discovered':len(candidates),
        'details_loaded':sum(bool(c.get('snapshot')) for c in candidates),
        'reviewed':sum(bool(c.get('result_fresh')) and not c.get('result_invalidated') for c in candidates),
        'last_progress_at':goal.get('last_progress_at'), 'error_code':error}
