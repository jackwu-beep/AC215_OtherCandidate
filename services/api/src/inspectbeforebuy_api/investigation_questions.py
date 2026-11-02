import copy
import json

from .agent.tools import digest


def question_signature(record, kind, check_ids):
    checks = [record['checks'][i] for i in check_ids if i in record['checks']]
    if len(checks) != len(check_ids):
        return None
    attributes = {c['attribute'] for c in checks}
    inactive = {i for e in record['evidence'] for i in e.get('supersedes', [])}
    evidence = [e for e in record['evidence'] if e['attribute'] in attributes and e['evidence_id'] not in inactive]
    criteria = [{k: c.get(k) for k in ('attribute', 'operator', 'target', 'expected_boolean', 'evidence_kind')}
        for c in checks]
    return digest([record['product']['subject'], kind, sorted(criteria, key=lambda c: c['attribute']),
        sorted(evidence, key=lambda e: e['evidence_id']),
        [r for r in record['intent']['requirements'] if r['attribute'] in attributes],
        {k: sorted(set(v) & attributes) for k, v in record['context'].items() if k.startswith('declined')}])


def archive_questions(record):
    history = record.setdefault('task_history', [])
    for task in record['pending_tasks']:
        key = [task['task_id'], record['revision'], 'input_changed']
        if any(t.get('archive_key') == key for t in history):
            continue
        history.append({**copy.deepcopy(task), 'prior_status': task['status'], 'status': 'HISTORICAL',
            'memory_signature': task.get('memory_signature') or question_signature(record, task['kind'], task['check_ids']),
            'archive_key': key, 'reason': 'input_changed'})


def unchanged_wait(record, task):
    return (task.get('prior_status', task['status']) == 'AWAITING_REPLY' and bool(task.get('memory_signature'))
        and task['memory_signature'] == question_signature(record, task['kind'], task['check_ids']))


def deliveries(db, record):
    if not record.get('purchase_goal_id'):
        return []
    query = "SELECT name FROM sqlite_master WHERE type='table' AND name='purchase_goal_outbox'" if db.dialect == 'sqlite' else "SELECT table_name FROM information_schema.tables WHERE table_schema=current_schema() AND table_name='purchase_goal_outbox'"
    if not db.execute(query).fetchone():
        return []
    replies = [json.loads(r[0]) for r in db.execute("SELECT payload FROM purchase_goal_inbox WHERE owner_id=? AND goal_id=? AND status='APPLIED'",
        (record['purchase_goal_owner'], record['purchase_goal_id']))]
    rows = db.execute('SELECT o.id,o.status,o.payload FROM purchase_goal_outbox o JOIN purchase_goal_candidates c ON c.id=o.candidate_id WHERE o.owner_id=? AND o.goal_id=? AND c.case_id=? ORDER BY o.rowid',
        (record['purchase_goal_owner'], record['purchase_goal_id'], record['case_id']))
    result = []
    for identity, status, raw in rows:
        saved = json.loads(raw)
        signature = saved.get('memory_signature')
        result.append({'delivery_id': identity, 'status': status, 'memory_signature': signature,
            'awaiting_current': bool(signature and signature == question_signature(record, 'seller_contact', saved.get('check_ids', []))),
            'replied': any(r.get('outbox_id') == identity for r in replies)})
    return result
