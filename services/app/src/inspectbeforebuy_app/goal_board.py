REASONS = {
    'wifi_only': 'Wi-Fi only · I need cellular service',
    'missing_sim_tray': 'Missing SIM tray · I do not want to repair it',
    'random_unit': 'I want to know which device I will receive',
    'custom': 'Other · write my reason',
    'not_for_me': 'Not for me · skip the reason',
}


def presentation(goal, candidate, record=None):
    record = record or {}
    result = record.get('result') or candidate.get('result') or {}
    feedback = candidate.get('user_feedback') or {}
    summary = candidate.get('decision_summary') or {}
    recommended = candidate['candidate_id'] in goal['recommendations']
    position = goal['recommendations'].index(candidate['candidate_id']) + 1 if recommended else None
    rejected = feedback.get('decision') == 'reject' or bool(summary.get('exclusion')) or bool(result.get('suitability') == 'UNSUITABLE'
        and candidate.get('result_fresh') and not candidate.get('result_invalidated'))
    tasks = [t for t in record.get('pending_tasks', []) if t['status'] in ('PENDING', 'AWAITING_REPLY')]
    label = 'Rejected by you' if feedback.get('decision') == 'reject' else 'Does not meet your requirements' if rejected else '#' + str(position) + ' · Ready to compare' if recommended else 'Evidence needed' if candidate.get('case_id') else 'Worth investigating'
    facts = (candidate.get('snapshot') or {}).get('item', {}).get('listing_facts', {})
    price, shipping = facts.get('item_price') or {}, facts.get('shipping_price') or {}
    price_value = '$' + format(price['amount_minor'] / 100, ',.2f') if price.get('currency') == 'USD' else 'Unconfirmed'
    price_note = '+ shipping unknown' if shipping.get('currency') != 'USD' else 'shipping included' if shipping['amount_minor'] == 0 else '+ $' + format(shipping['amount_minor'] / 100, ',.2f') + ' shipping'
    values = {'storage_gb': (str(facts['storage_gb']) + ' GB', 'Listing claim') if facts.get('storage_gb') else ('Unknown', 'Ask seller'),
        'battery_health_pct': ('Unknown', 'Ask seller for screenshot')}
    inactive = {i for e in record.get('evidence', []) for i in e.get('supersedes', [])}
    for attribute in values:
        eligible = [e for e in record.get('evidence', []) if e['attribute'] == attribute and e['evidence_id'] not in inactive
            and e['subject'] == record.get('product', {}).get('subject') and e['time'] == 'current' and e['certainty'] == 'asserted' and type(e.get('value')) in (int, float)]
        if eligible and len({e['value'] for e in eligible}) == 1:
            value = eligible[0]['value']
            observed = any(e['kind'] == 'observation' for e in eligible)
            values[attribute] = (format(value, 'g') + ('%' if attribute == 'battery_health_pct' else ' GB'), 'Recorded unit evidence' if observed else 'Seller claim')
    findings = [{'attribute': f['attribute'].replace('_', ' '), 'status': f['requirement_status'], 'source_ids': f.get('evidence_ids', [])} for f in result.get('findings', [])]
    return {'label': label, 'recommended': recommended and not rejected, 'rejected': rejected, 'risks': summary.get('risks', []),
        'reason': summary.get('exclusion') or candidate.get('exclusion_reason'), 'price': price_value, 'price_note': price_note,
        'storage': values['storage_gb'], 'battery': values['battery_health_pct'], 'findings': findings, 'tasks': tasks}
