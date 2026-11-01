from collections import Counter
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import time


def rows(path, table, columns):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            return []
        return db.execute('SELECT ' + columns + ' FROM ' + table).fetchall()


def summarize(root, *, budget_path=None, case_id=None):
    path = Path(root) / 'tracking.sqlite3'
    cases = [json.loads(r[0]) for r in rows(path, 'research_cases', 'payload')]
    if case_id:
        cases = [c for c in cases if c['case_id'] == case_id]
    identities = {c['case_id'] for c in cases}
    jobs = [(status, json.loads(body)) for identity, status, body in rows(path, 'research_jobs', 'case_id,status,payload') if identity in identities]
    native = [(identity, key, status, json.loads(body)) for identity, key, status, body in
        rows(path, 'research_requests', 'run_id,request_key,status,payload') if identity in identities]
    calls = [tool for identity, tool in rows(path, 'research_audit', 'run_id,tool') if identity in identities]
    sessions = [status for identity, status in rows(path, 'research_message_sessions', 'id,status') if identity in identities]
    outbox = [status for identity, status in rows(path, 'research_outbox', 'case_id,status') if identity in identities]
    inbox = [status for identity, status in rows(path, 'research_inbox', 'case_id,status') if identity in identities]
    expired = sum(status == 'RUNNING' and lease <= time.time() for identity, status, lease in
        rows(path, 'research_jobs', 'case_id,status,lease_until') if identity in identities)
    budget = []
    unattributed = 0
    if budget_path:
        for status, body in rows(budget_path, 'provider_requests', 'status,payload'):
            value = json.loads(body)
            owner = value.get('correlation', {}).get('case_id')
            if case_id and owner != case_id:
                unattributed += owner is None
                continue
            budget.append({'status': status, **value})
    metered = budget if budget_path else [{**(r[3].get('output') or {}), 'status': r[2]} for r in native]
    live = [r for r in metered if r.get('origin') == 'live_provider' and r.get('dispatched') is True]
    totals, unknown = {}, {}
    for key in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
        valid = [r.get('usage', {}).get(key) for r in live if isinstance(r.get('usage'), dict)]
        valid = [v for v in valid if type(v) is int and v >= 0]
        totals[key], unknown[key] = sum(valid), len(live) - len(valid)
    durations = []
    for status, job in jobs:
        if job.get('started_at') and job.get('finished_at'):
            elapsed = (datetime.fromisoformat(job['finished_at']) - datetime.fromisoformat(job['started_at'])).total_seconds() * 1000
            if elapsed >= 0:
                durations.append(elapsed)
    return {'schema_version': 'agent-monitoring-v1', 'scope': 'single_case' if case_id else 'workspace',
        'cases': len(cases), 'case_statuses': dict(Counter(c['status'] for c in cases)),
        'lifecycles': dict(Counter(c['lifecycle'] for c in cases)), 'jobs': dict(Counter(s for s, _ in jobs)),
        'message_sessions': dict(Counter(sessions)), 'outbox': dict(Counter(outbox)), 'inbox': dict(Counter(inbox)),
        'expired_job_leases': expired,
        'job_processing_ms': {'samples': len(durations), 'mean': sum(durations) / len(durations) if durations else None,
            'max': max(durations) if durations else None},
        'model_receipts': len(native), 'fixture_completions': sum((r[3].get('output') or {}).get('provider') == 'fixture' for r in native),
        'response_revalidations': calls.count('received_response_revalidated'), 'tool_cache_hits': calls.count('tool_cache_hit'),
        'budget_reservations': len(budget) if budget_path else None, 'budget_unattributed_rows': unattributed,
        'confirmed_live_dispatches': len(live), 'dispatch_origin_unknown': sum(r.get('origin') is None or 'dispatched' not in r for r in metered),
        'known_token_subtotals': totals, 'unknown_token_fields': unknown,
        'accounting_source': 'provider_budget' if budget_path else 'native_receipts',
        'billing_verified': False}
