def answers(record, check):
    identities = set(check.get('related_evidence_ids', check.get('evidence_ids', [])))
    labels = {'manufacturer_spec': 'Manufacturer specification', 'seller_statement': 'Seller statement',
        'observation': 'Observation', 'buyer_confirmation': 'Your observation', 'platform_policy': 'Platform policy'}
    result = []
    for row in [*record.get('evidence', []), *record.get('assertions', [])]:
        if row.get('attribute') != check.get('attribute') or (row.get('evidence_id') or row.get('source_id')) not in identities or row.get('value') is None:
            continue
        value = ('Yes' if row['value'] else 'No') if type(row['value']) is bool else str(row['value'])
        text = labels.get(row['kind'], 'Source') + ': ' + value
        if text not in result:
            result.append(text)
    return result


def presentation(record):
    result = record.get('result') or {}
    fresh = record.get('result_fresh', False)
    label = {'SUITABLE': 'Meets the reviewed requirements', 'UNSUITABLE': 'Does not meet your requirements',
        'INSUFFICIENTLY_VERIFIED': 'Need more evidence'}
    if record.get('paused'):
        recommendation = 'Investigation paused'
    elif record['status'] == 'MODEL_UNAVAILABLE':
        recommendation = 'Intelligent investigation is not completed'
    elif record['status'] == 'RESPONSE_INCOMPLETE':
        recommendation = 'Analysis did not finish; your evidence is saved'
    elif record['status'] == 'EXHAUSTED':
        recommendation = 'No verified qualifying unit; seller paths exhausted'
    elif not fresh:
        recommendation = 'Investigation needs attention' if record['status'] in ('NEEDS_REVIEW', 'BUDGET_EXHAUSTED', 'NEEDS_CONTINUATION') else 'Checking the available information'
    else:
        recommendation = label.get(result.get('suitability'), 'Need more evidence')
    tasks = record.get('pending_tasks', [])
    first = next((t for t in tasks if t['status'] == 'PENDING'), None) if fresh and record['lifecycle'] == 'OPEN' else None
    preview = next((t for t in tasks if t['kind'] == 'seller_contact' and t['status'] == 'PENDING'
        and record.get('input_fingerprint') and t.get('input_fingerprint') == record['input_fingerprint']), None) if (
            not fresh and record['lifecycle'] == 'OPEN' and record['status'] in ('BUDGET_EXHAUSTED', 'NEEDS_CONTINUATION')) else None
    next_step = ('Your decision is saved' if record['lifecycle'] != 'OPEN' else
        'Resume when ready' if record.get('paused') else
        'Investigation service is not enabled' if record['status'] == 'MODEL_UNAVAILABLE' else
        ('Retry analysis within the remaining allowance' if record.get('response_retry_remaining', 0) else
         'Analysis allowance reached; your task remains saved') if record['status'] == 'RESPONSE_INCOMPLETE' else
        'Consider another listing or revise your requirements' if record['status'] == 'EXHAUSTED' else
        'Review why the investigation stopped' if record['status'] in ('NEEDS_REVIEW', 'BUDGET_EXHAUSTED') else
        'Continue the investigation' if record['status'] == 'NEEDS_CONTINUATION' else
        'Review the seller question' if first and first['kind'] == 'seller_contact' else
        'Complete one required check' if first else
        'Waiting for the seller' if any(t['status'] == 'AWAITING_REPLY' for t in tasks) else
        'Review the remaining unknowns' if fresh else 'Waiting for investigation to complete')
    return {'recommendation': recommendation, 'next_step': next_step, 'task': first, 'draft_preview': preview,
        'purchase_allowed': fresh and result.get('suitability') == 'SUITABLE' and result.get('coverage_reviewed') is True
            and record['lifecycle'] == 'OPEN',
        'reasons': [{**c, 'answers': answers(record, c)} for c in record['checks'].values() if c.get('importance') != 'preferred'
            and c.get('requirement_status') != 'MET'][:3]}
