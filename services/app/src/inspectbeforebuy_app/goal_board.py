from urllib.parse import urlsplit
import json
import math
import re


def image_source(gallery):
    for value in gallery:
        if not isinstance(value, str):
            continue
        try:
            parsed = urlsplit(value)
        except ValueError:
            continue
        if parsed.scheme == 'https' and parsed.hostname:
            return value
    return None


LABELS = {'storage_gb': 'Storage', 'battery_health_pct': 'Battery health', 'shutter_count': 'Shutter count',
    'total_price_usd': 'Total price', 'carrier_unlocked': 'Carrier unlocked'}


def display_label(attribute):
    return LABELS.get(attribute, attribute.replace('_', ' ').capitalize())


def evidence_value(text, requirement):
    value = text.strip()
    attribute, target = requirement['attribute'], requirement.get('target')
    if isinstance(target, bool) and value.lower() in ('yes', 'no', 'true', 'false'):
        return value.lower() in ('yes', 'true')
    if type(target) in (int, float):
        suffix = '%' if attribute.endswith('_pct') else 'GB' if attribute.endswith('_gb') else ''
        if suffix and value.lower().endswith(suffix.lower()):
            value = value[:-len(suffix)].strip()
        if re.fullmatch(r'-?\d{1,3}(?:,\d{3})+(?:\.\d+)?', value):
            value = value.replace(',', '')
    try:
        parsed = json.loads(value)
    except ValueError:
        parsed = value
    if parsed is None or isinstance(parsed, (list, dict)) or not value:
        raise ValueError('Enter one value for this requirement.')
    if type(target) in (int, float):
        if type(parsed) not in (int, float) or not math.isfinite(parsed):
            raise ValueError('Enter a finite number for this requirement.')
        if attribute.endswith('_pct') and not 0 <= parsed <= 100:
            raise ValueError('A percentage must be between 0 and 100.')
        if attribute.endswith('_count') and (parsed < 0 or parsed != int(parsed)):
            raise ValueError('A count must be a non-negative whole number.')
        if attribute.endswith('_gb') and parsed <= 0 or attribute == 'total_price_usd' and parsed < 0:
            raise ValueError('Enter a valid positive amount.')
    elif isinstance(target, bool) and not isinstance(parsed, bool):
        raise ValueError('Use yes or no for this requirement.')
    elif isinstance(target, str) and not isinstance(parsed, str):
        raise ValueError('Enter text for this requirement.')
    return parsed


def current_value(candidate, record, attribute, unit=''):
    inactive = {i for e in record.get('evidence', []) for i in e.get('supersedes', [])}
    entries = [e for e in record.get('evidence', []) if e['attribute'] == attribute and e['evidence_id'] not in inactive
        and e['subject'] == record.get('product', {}).get('subject') and e['time'] == 'current' and e['certainty'] == 'asserted' and e.get('value') is not None]
    values = {(type(e['value']).__name__, str(e['value'])) for e in entries}
    source = 'Not confirmed'
    value = None
    if len(values) == 1:
        value = entries[0]['value']
        source = 'Unit evidence' if any(e['kind'] == 'observation' for e in entries) else 'Seller claim'
    elif entries:
        return 'Conflicting evidence', 'Review before deciding'
    else:
        value = (candidate.get('snapshot') or {}).get('item', {}).get('listing_facts', {}).get(attribute)
        if value is not None:
            source = 'Listing claim'
    if value is None:
        return 'Not confirmed', 'Evidence needed'
    if isinstance(value, bool):
        return ('Yes' if value else 'No'), source
    suffix = '%' if attribute.endswith('_pct') else ' GB' if attribute.endswith('_gb') else (' ' + unit if unit else '')
    return (format(value, ',g') if type(value) in (int, float) else str(value)) + suffix, source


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
    findings = [{'attribute': display_label(f['attribute']), 'status': f['requirement_status'], 'source_ids': f.get('evidence_ids', [])} for f in result.get('findings', [])]
    requirements = (goal.get('intent') or {}).get('requirements', goal.get('requirements', []))
    facts = [{'label': display_label(req['attribute']), 'attribute': req['attribute'],
        'value': current_value(candidate, record, req['attribute'], req.get('unit', ''))} for req in requirements if req['attribute'] != 'total_price_usd']
    if goal.get('demo_scenario'):
        for row in facts:
            if row['value'][1] == 'Unit evidence':
                row['value'] = (row['value'][0], 'Simulated demo evidence')
    risks = summary.get('risks', [])
    missing = [display_label(f['attribute']) for f in result.get('findings', []) if f.get('requirement_status') != 'MET']
    if not result.get('findings'):
        missing = [row['label'] for row in facts if row['value'][1] != 'Unit evidence']
    attention = ' · '.join(row['label'] for row in risks) if risks else 'Requirements and evidence reviewed' if recommended and not rejected else 'Needs evidence: ' + ', '.join(missing) if missing else 'Review the listing and outstanding checks'
    return {'label': label, 'recommended': recommended and not rejected, 'rejected': rejected, 'risks': summary.get('risks', []),
        'reason': summary.get('exclusion') or candidate.get('exclusion_reason'), 'price': price_value, 'price_note': price_note,
        'storage': values['storage_gb'], 'battery': values['battery_health_pct'], 'findings': findings, 'tasks': tasks,
        'facts': facts, 'attention': attention}
