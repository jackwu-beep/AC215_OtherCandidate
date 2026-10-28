VERDICTS = {'SUITABLE': 'Meets your checks', 'UNSUITABLE': 'Does not meet your checks',
            'INSUFFICIENTLY_VERIFIED': 'Need more evidence'}


def presentation(record, run, messaging=None):
    messaging = messaging or {}
    if not run:
        return {'recommendation': 'Assessment not started', 'next_step': 'Start assessment', 'task': None, 'fresh': False, 'reasons': []}
    if run['lifecycle'] != 'OPEN':
        return {'recommendation': {'PURCHASED': 'Purchased', 'DECLINED': 'Not buying', 'CANCELLED': 'Cancelled'}[run['lifecycle']],
            'next_step': 'Task complete', 'task': None, 'fresh': False, 'reasons': []}
    fresh = bool(run.get('result_fresh') and run.get('current_result') and run['phase'] not in ('QUEUED', 'RUNNING', 'NEEDS_RETRY'))
    if not fresh:
        return {'recommendation': 'Rechecking new evidence' if run.get('current_result') else 'Checking your requirements',
            'next_step': 'Retry checks' if run['phase'] == 'NEEDS_RETRY' else 'Automatic assessment in progress',
            'task': None, 'fresh': False, 'reasons': []}
    result = run['current_result']
    automatic = messaging.get('mode') in ('mock', 'live') and messaging.get('status') == 'ACTIVE' and not messaging.get('send_approval_required')
    tasks = [t for t in run['pending_tasks'] if t['owner'] == 'buyer' and not (automatic and t['kind'] == 'manual_send')]
    priority = {'manual_send': 0, 'screen_review': 1, 'purchase_decision': 2}
    task = min(tasks, key=lambda t: priority.get(t['kind'], 9)) if tasks else None
    if task:
        next_step = {'manual_send': 'Connect messaging or send question', 'screen_review': 'Review the screen photo',
            'purchase_decision': 'Record your decision'}.get(task['kind'], task['title'])
        if task['kind'] == 'manual_send' and messaging.get('last_error') == 'message_outcome_unknown':
            next_step = 'Check whether eBay received the question'
        elif task['kind'] == 'manual_send' and messaging.get('send_approval_required'):
            next_step = 'Approve another seller question'
        elif task['kind'] == 'manual_send' and messaging.get('buyer_connected'):
            next_step = 'Review and enable seller messages'
    elif any(t['kind'] == 'manual_send' for t in run['pending_tasks']) and automatic:
        next_step = 'Agent is contacting the seller' if messaging.get('mode') == 'live' else 'Agent is contacting the simulated seller'
    elif any(t['kind'] == 'investigation_review' for t in run['pending_tasks']):
        next_step = 'Investigation paused; remaining options need review'
    else:
        next_step = 'Waiting for seller' if 'seller' in run.get('waiting_parties', []) else 'Automatic checks in progress'
    reasons = sorted(result.get('findings', []), key=lambda f: (not f.get('material_conflict'),
        f['requirement_status'] != 'UNMET', f['requirement_status'] != 'UNKNOWN', f.get('importance') == 'optional'))[:2]
    recommendation = VERDICTS[result['suitability']]
    if result['suitability'] == 'UNSUITABLE' and result.get('resolution', {}).get('state') == 'CONTINUE':
        recommendation = 'Selected unit falls short; checking alternatives'
    return {'recommendation': recommendation, 'next_step': next_step, 'task': task, 'fresh': True,
        'reasons': reasons, 'automatic': automatic, 'additional_tasks': max(0, len(tasks) - 1),
        'investigation_paused': any(t['kind'] == 'investigation_review' for t in run['pending_tasks'])}


def money(value):
    if not isinstance(value, dict) or type(value.get('amount_minor')) is not int:
        return 'Not provided'
    return ('$' if value.get('currency') == 'USD' else value.get('currency', '') + ' ') + f"{value['amount_minor'] / 100:,.2f}"


def finding_reason(finding):
    label = finding.get('label', finding['field'].replace('_', ' '))
    if finding.get('material_conflict') or finding['evidence_status'] == 'CONFLICTING':
        return label + ': seller statement and image evidence disagree.'
    if finding['requirement_status'] == 'UNMET' or finding.get('declared_failure'):
        return label + ': falls short of your requirement.'
    if finding['requirement_status'] == 'UNKNOWN':
        return label + ': still needs evidence or a required review.'
    if finding['field'] == 'battery_capacity_pct':
        return 'Battery health meets your minimum and has the required evidence support.'
    if finding['field'] == 'visible_crack':
        return 'The required front-screen review is complete.'
    return label + ': supported by the required evidence.'
