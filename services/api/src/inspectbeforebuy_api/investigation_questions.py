import copy
import json
import re

from .agent.tools import digest


def grounded_question(record, checks, question, findings):
    from .goal_listing_assessment import METADATA
    resolved = {f['attribute'] for f in findings.values() if f.get('attribute') in METADATA
        and f.get('requirement_status')=='MET' and f.get('evidence_status')=='SUPPORTED'}
    patterns = {'storage_gb': r'\bstorage\b|\b\d+\s*(?:GB|TB)\b|存储|储存|容量',
        'memory_gb': r'\bRAM\b|\bmemory\b|内存', 'model': r'\bmodel\b|型号',
        'cpu_model': r'\bCPU\b|\bprocessor\b|处理器', 'lens_mount': r'\bmount\b|卡口', 'condition': r'\bcondition\b|成色'}
    if not any(re.search(patterns[a],question,re.I) for a in resolved):
        return question
    from contracts.conditions import describe
    clauses = []
    for check in checks:
        label = check['attribute'].replace('_gb','').replace('_pct','').replace('_',' ')
        if check.get('operator','known')!='known':
            suffix = ' GB' if check['attribute'].endswith('_gb') else '%' if check['attribute'].endswith('_pct') else ''
            label += ' ' + describe(check) + suffix
        elif check.get('expected_boolean') is not None:
            label += ' = ' + ('yes' if check['expected_boolean'] else 'no')
        clauses.append(label)
    text = 'For the exact unit you would ship, please confirm ' + '; '.join(clauses) + '.'
    if any(c['evidence_kind']=='observation' for c in checks):
        text += ' Please send current, readable screenshots, photos or inspection records for these checks from that unit.'
    return text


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


def consolidate_pending_questions(record,findings):
    pending=[t for t in record['pending_tasks'] if t['kind']=='seller_contact' and t['status']=='PENDING'
        and t.get('input_fingerprint')==record['input_fingerprint']]
    changed=[]
    while pending:
        group=[pending.pop(0)]
        ids=set(group[0]['check_ids'])
        while True:
            linked=[t for t in pending if ids & set(t['check_ids'])]
            if not linked:break
            group.extend(linked)
            ids.update(i for t in linked for i in t['check_ids'])
            pending=[t for t in pending if t not in linked]
        if len(group)<2:continue
        ids.update(i for i,c in record['checks'].items() if c['importance'] in ('required','material')
            and c['applicability']=='APPLICABLE' and findings.get(i,{}).get('requirement_status','UNKNOWN')=='UNKNOWN')
        checks=[c for i,c in record['checks'].items() if i in ids]
        questions=' '.join(c['question'] for c in checks)
        text='For the exact unit you would supply: '+questions+' Please send readable, current unit-specific screenshots, photos or inspection records supporting these checks.'
        text=grounded_question(record,checks,text,findings)
        if len(text)>2000:continue
        ids=[c['check_id'] for c in checks]
        identity='task_'+digest([record['case_id'],'seller_contact',sorted(ids),record['input_fingerprint'],text])[:24]
        replacement={'task_id':identity,'kind':'seller_contact','check_ids':ids,'text':text,'status':'PENDING',
            'input_fingerprint':record['input_fingerprint'],'memory_signature':question_signature(record,'seller_contact',ids),
            'requires_explicit_send_approval':True,'choices':[],'origin':'controller_consolidated_unsent_questions',
            'source_task_ids':[t['task_id'] for t in group]}
        record.setdefault('task_history',[]).extend({**t,'status':'STALE','prior_status':'PENDING',
            'reason':'overlapping_unsent_questions_consolidated','replaced_by':identity} for t in group)
        record['pending_tasks']=[t for t in record['pending_tasks'] if t not in group]+[replacement]
        changed.append(replacement)
    return changed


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
