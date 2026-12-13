import copy
import json
import re

from .agent.tools import digest

# Seller questions are reserved for key information: buyer requirements (importance=required) that still have no
# usable evidence. One question may bind every such requirement that fits one short message. A planning round
# carries at most ROUND_ACTION_LIMIT actions and a case keeps at most PENDING_TASK_LIMIT unsent or awaiting tasks.
ROUND_ACTION_LIMIT = 3
PENDING_TASK_LIMIT = 3
CONTROLLER_QUESTION_ORIGIN = 'controller_buyer_requirements'
SELLER_MESSAGE_LIMIT = 300   # final seller message including greeting
QUESTION_BODY_BUDGET = 200   # raw question text before greeting; matches the Question contract
UNITS = {'_pct': '%', '_gb': ' GB', '_tb': ' TB', '_mm': ' mm', '_mp': ' MP', '_usd': ' USD'}


def compact_condition(condition):
    """Short label for one buyer condition: 'battery health ≥ 90%', 'storage ≥ 256 GB', 'carrier unlocked'."""
    from contracts.conditions import describe, numeric
    attribute = condition['attribute']
    unit = next((u for suffix, u in UNITS.items() if attribute.endswith(suffix)), '')
    label = attribute
    for suffix in UNITS:
        label = label.removesuffix(suffix)
    label = label.replace('_', ' ')
    operator = condition.get('operator', 'known')
    target = condition.get('target')
    if operator == 'known' or target is None and condition.get('expected_boolean') is None:
        return label
    if target is None:
        target = condition.get('expected_boolean')
    if isinstance(target, bool):
        return label if target else 'not ' + label
    if operator == 'eq' and not numeric(target):
        return label + ' ' + str(target)
    return label + ' ' + describe(condition).replace(' (inclusive)', '') + unit


def missing_evidence_question(findings):
    labels = [compact_condition(f) for f in findings]
    if any(f['attribute'] == 'battery_health_pct' for f in findings):
        labels = [l + ' (Battery Health screenshot)' if l.startswith('battery health') else l for l in labels]
    return "Please confirm for the exact unit you'd ship: " + ', '.join(labels) + '. Current screenshots or records would help.'


def batch_missing_questions(missing, *, pending_tasks, planned_actions, budget=QUESTION_BODY_BUDGET):
    """Fill one seller question with as many open buyer requirements as fit the character budget, in requirement
    order, then the next. Returns (actions, deferred_findings, reasons); deferred gaps are reported, never dropped."""
    chunks, current = [], []
    for finding in missing:
        if current and len(missing_evidence_question(current + [finding])) > budget:
            chunks.append(current)
            current = []
        current.append(finding)
    if current:
        chunks.append(current)
    task_room = max(0, PENDING_TASK_LIMIT - len(pending_tasks))
    action_room = max(0, ROUND_ACTION_LIMIT - len(planned_actions))
    slots = min(len(chunks), task_room, action_room)
    reasons = ['message_length_budget'] if len(chunks) > 1 else []
    if slots < len(chunks):
        if task_room <= slots:
            reasons.append('pending_task_limit')
        if action_room <= slots:
            reasons.append('round_action_limit')
    actions = [{'tool': 'prepare_seller_question', 'params': {'check_ids': [f['check_id'] for f in chunk],
        'question': missing_evidence_question(chunk)}} for chunk in chunks[:slots]]
    deferred = [f for chunk in chunks[slots:] for f in chunk]
    return actions, deferred, reasons


def key_check_ids(record, findings, check_ids):
    """Keep only the checks a seller question may still be about: buyer-required, applicable, not declined and
    without a supported MET/UNMET finding. Anything else is not key information and must not be asked."""
    kept = []
    for identity in check_ids:
        check = record['checks'].get(identity)
        finding = findings.get(identity, {})
        if (check and check['importance'] == 'required' and check['applicability'] == 'APPLICABLE'
                and check['attribute'] not in record['context'].get('declined_attributes', [])
                and not (finding.get('requirement_status') in ('MET', 'UNMET') and finding.get('evidence_status') == 'SUPPORTED')):
            kept.append(identity)
    return kept


def grounded_question(record, checks, question, findings):
    from .goal_listing_assessment import METADATA
    resolved = {f['attribute'] for f in findings.values() if f.get('attribute') in METADATA
        and f.get('requirement_status')=='MET' and f.get('evidence_status')=='SUPPORTED'}
    patterns = {'storage_gb': r'\bstorage\b|\b\d+\s*(?:GB|TB)\b|存储|储存|容量',
        'memory_gb': r'\bRAM\b|\bmemory\b|内存', 'model': r'\bmodel\b|型号',
        'video_memory_gb':r'\bVRAM\b|\b(?:video|graphics)\s+memory\b|显存', 'lens_included':r'\blens\b|镜头',
        'cpu_model': r'\bCPU\b|\bprocessor\b|处理器', 'lens_mount': r'\bmount\b|卡口', 'condition': r'\bcondition\b|成色'}
    if not any(re.search(patterns[a],question,re.I) for a in resolved):
        return question
    text = missing_evidence_question([{**check, 'attribute': check['attribute'], 'operator': check.get('operator', 'known'),
        'target': check.get('target'), 'expected_boolean': check.get('expected_boolean')} for check in checks])
    if not any(c['evidence_kind'] == 'observation' for c in checks):
        text = text.replace(' Current screenshots or records would help.', '')
    return text


def natural_seller_questions(checks):
    directions = {'eq':'exactly','gte':'at least','lte':'at most','gt':'more than','lt':'less than'}
    questions = []
    for check in checks:
        attribute, target = check['attribute'], check.get('target')
        if target is None:
            target = check.get('expected_boolean')
        if attribute == 'carrier_unlocked' and isinstance(target,bool):
            text = 'Is it unlocked for use with any carrier?' if target else 'Is it locked to a carrier?'
        elif attribute == 'activation_lock_disabled' and isinstance(target,bool):
            text = 'Has Activation Lock been removed?' if target else 'Is Activation Lock still enabled?'
        else:
            label = {'cpu_model':'processor','lens_included':'included lens'}.get(attribute,attribute)
            unit = next((u.strip() for suffix,u in UNITS.items() if attribute.endswith(suffix)), '')
            for suffix in UNITS:
                label = label.removesuffix(suffix)
            label = label.replace('_',' ')
            value = lambda v: format(v,'g') + (' ' if unit not in ('','%') else '') + unit
            if check.get('operator') == 'between':
                comparison = 'between ' + value(target[0]) + ' and ' + value(target[1])
            elif type(target) in (int,float):
                comparison = directions.get(check.get('operator'),'exactly') + ' ' + value(target)
            else:
                comparison = None
            if attribute == 'battery_health_pct' and comparison:
                text = 'Is its battery health ' + comparison + '?'
            elif attribute in ('storage_gb','memory_gb') and comparison:
                text = 'Does it have ' + comparison + (' of total storage?' if attribute == 'storage_gb' else ' of RAM?')
            elif comparison:
                text = 'Is its ' + label + ' ' + comparison + '?'
            elif isinstance(target,bool):
                text = 'Can you confirm ' + label + ('?' if target else ' is not present?')
            elif target is not None:
                text = 'Is its ' + label + ' ' + str(target) + '?'
            else:
                text = 'Could you confirm its ' + label + '?'
        questions.append(text)
    screenshots = []
    if any(c['attribute'] == 'battery_health_pct' for c in checks):
        screenshots.append('Battery Health')
    if any(c['attribute'] == 'carrier_unlocked' for c in checks):
        screenshots.append('Carrier Lock')
    evidence = ('Please send current screenshots of ' + ' and '.join(screenshots) + ' for that unit.' if screenshots
        else 'Please send a current screenshot or record for that unit.')
    body = ' '.join(questions)
    return "For the exact unit you'd ship, " + body[:1].lower() + body[1:] + ' ' + evidence


def invalid_seller_drafts(record):
    from .seller_message import validate_seller_message
    invalid = []
    for task in record['pending_tasks']:
        if task['kind'] != 'seller_contact' or task['status'] != 'PENDING':
            continue
        try:
            validate_seller_message(task['text'], limit=SELLER_MESSAGE_LIMIT)
        except ValueError:
            invalid.append(task)
    return invalid


def seller_question_message(record, checks, question, findings):
    from .goal_review import battery_question
    from .seller_message import polish_seller_message
    goal = bool(record.get('purchase_goal_id'))
    question = grounded_question(record, checks, question, findings) if goal else question
    question = battery_question(record, checks, question)
    from .goal_negotiation import closes_price, PRICE_REQUEST
    if (goal or closes_price(record)) and PRICE_REQUEST.search(question):
        question = natural_seller_questions(checks)
        if any(c['attribute'] == 'total_price_usd' for c in checks):
            question = 'Please confirm the current item price and shipping cost. ' + ' '.join(
                natural_seller_questions([c]) for c in checks if c['attribute'] != 'total_price_usd')
    limit = SELLER_MESSAGE_LIMIT if goal else 2000
    natural = natural_seller_questions(checks)
    compact=natural.replace("For the exact unit you'd ship, ",'',1)
    screens=[name for attr,name in [('battery_health_pct','Battery Health'),('carrier_unlocked','Carrier Lock')] if any(c['attribute']==attr for c in checks)]
    proof='Please send '+' and '.join(screens)+' screenshots.' if screens else 'Please send current proof for that unit.'
    shorter=re.sub(r'Please send (?:a )?current screenshot.*$',proof,compact)
    alternatives = [question, natural, compact,shorter]
    for attempt, body in enumerate(alternatives):
        if attempt == 0 and body.startswith("Please confirm for the exact unit you'd ship:"):
            continue
        try:
            text = polish_seller_message(body, item_name=record['product'].get('model') or None, limit=limit)
            return text, {'method': 'natural_language_rewrite', 'attempts': attempt,
                'original_length': len(question), 'final_length': len(text)} if attempt else None
        except ValueError as error:
            if str(error) not in ('seller_message_text_limit','seller_message_internal_field','seller_message_draft_format'):
                raise
    raise ValueError('seller_question_batch_too_long')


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


def evidence_wait_signature(record, check_ids):
    ids = [i for i in check_ids if i in record['checks'] and record['checks'][i]['evidence_kind'] == 'observation']
    if not ids:
        return None
    attributes = {record['checks'][i]['attribute'] for i in ids}
    scoped = {**record, 'evidence': [e for e in record['evidence'] if e['kind'] == 'observation'
        and e['attribute'] in attributes and e['subject'] == record['product']['subject']]}
    processing = [e for e in record['evidence'] if e['attribute'] == 'image_review_required'
        and e['subject'] == record['product']['subject']]
    return digest([question_signature(scoped, 'seller_contact', ids), processing])


def pending_check_ids(delivery):
    if delivery['status'] in ('DISPATCHING', 'UNKNOWN'):
        return set(delivery['check_ids'])
    if delivery['status'] != 'SENT':
        return set()
    waiting = set(delivery.get('awaiting_evidence_check_ids', []))
    if not delivery['replied'] and delivery['awaiting_current']:
        waiting.update(set(delivery['check_ids']) - set(delivery.get('evidence_wait_check_ids', [])))
    return waiting


def consolidate_pending_questions(record,findings,*,linked_task_ids=()):
    """Merge unsent seller drafts for the current input into one draft per connected group.

    Drafts are linked when their checks overlap. Drafts listed in ``linked_task_ids`` (controller buyer-requirement
    questions) are linked to each other and to an earlier unsent controller draft as well, so one seller message
    carries every open buyer requirement; a linked group only covers the checks its drafts already bind, an overlap
    group also pulls in every still-unknown buyer-required check."""
    pending=[t for t in record['pending_tasks'] if t['kind']=='seller_contact' and t['status']=='PENDING'
        and t.get('input_fingerprint')==record['input_fingerprint']]
    linked_ids=set(linked_task_ids)
    batch=lambda t:t['task_id'] in linked_ids or t.get('origin')==CONTROLLER_QUESTION_ORIGIN
    changed=[]
    while pending:
        group=[pending.pop(0)]
        ids=set(group[0]['check_ids'])
        while True:
            linked=[t for t in pending if ids & set(t['check_ids']) or linked_ids and batch(t) and any(batch(g) for g in group)]
            if not linked:break
            group.extend(linked)
            ids.update(i for t in linked for i in t['check_ids'])
            pending=[t for t in pending if t not in linked]
        if len(group)<2:continue
        controller=bool(linked_ids) and all(batch(t) for t in group)
        if not controller:
            ids.update(i for i,c in record['checks'].items() if c['importance']=='required'
                and c['applicability']=='APPLICABLE' and findings.get(i,{}).get('requirement_status','UNKNOWN')=='UNKNOWN')
        checks=[c for i,c in record['checks'].items() if i in ids]
        if controller:
            text=missing_evidence_question([findings.get(c['check_id'],c) for c in checks])
        else:
            questions=' '.join(c['question'] for c in checks)
            text="For the exact unit you'd supply: "+questions+' Current screenshots or records would help.'
            text=grounded_question(record,checks,text,findings)
        try:
            text, repair = seller_question_message(record, checks, text, findings)
        except ValueError:
            continue
        if len(text)>SELLER_MESSAGE_LIMIT:continue
        ids=[c['check_id'] for c in checks]
        identity='task_'+digest([record['case_id'],'seller_contact',sorted(ids),record['input_fingerprint'],text])[:24]
        replacement={'task_id':identity,'kind':'seller_contact','check_ids':ids,'text':text,'status':'PENDING',
            'input_fingerprint':record['input_fingerprint'],'memory_signature':question_signature(record,'seller_contact',ids),
            'requires_explicit_send_approval':True,'choices':[],
            'origin':CONTROLLER_QUESTION_ORIGIN if controller else 'controller_consolidated_unsent_questions',
            'source_task_ids':[t['task_id'] for t in group]}
        if repair:
            replacement['text_recovery'] = repair
        record.setdefault('task_history',[]).extend({**t,'status':'STALE','prior_status':'PENDING',
            'reason':'controller_question_batch_consolidated' if controller else 'overlapping_unsent_questions_consolidated',
            'replaced_by':identity} for t in group)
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
        ids = saved.get('check_ids', [])
        proof = saved.get('evidence_wait_signature')
        waiting = bool(proof and proof == evidence_wait_signature(record, ids))
        observed = [i for i in ids if proof and i in record['checks'] and record['checks'][i]['evidence_kind'] == 'observation']
        result.append({'delivery_id': identity, 'status': status, 'memory_signature': signature, 'check_ids': saved.get('check_ids', []),
            'evidence_wait_check_ids': observed, 'awaiting_evidence_check_ids': observed if waiting else [],
            'awaiting_current': bool(signature and signature == question_signature(record, 'seller_contact', ids)),
            'replied': any(r.get('outbox_id') == identity for r in replies)})
    return result
