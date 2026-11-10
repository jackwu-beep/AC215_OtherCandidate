from urllib.parse import urlsplit
import json
import math
import re
import unicodedata


def suggest_query(request):
    text = unicodedata.normalize('NFKC', request).strip()
    text = re.sub(r'^(?:i\s+(?:want|need|would like)\s+(?:to\s+buy\s+)?|(?:我)?(?:想要?|需要|要)(?:买|购买)?\s*)', '', text, flags=re.I)
    text = re.sub(r'(?:at least|at most|more than|less than|至少|不低于|不超过|大于|小于|[<>≥≤]=?)\s*\d+(?:\.\d+)?\s*(?:GB|TB)(?![A-Za-z])|\d+(?:\.\d+)?\s*(?:GB|TB)\s*(?:or more|or less|以上|以下|\+)', '', text, flags=re.I)
    text = re.split(r'[;；。\n]|(?<!\d)[,，]|\.(?:\s|$)', text, maxsplit=1)[0]
    text = re.split(r'\s+(?:for|with|within|at least|at most|under|maximum|budget|battery|shutter|before tax|including tax)\b|预算|电池|快门|(?:不超过|最多|至少)\s*\d', text, maxsplit=1, flags=re.I)[0]
    return re.sub(r'\s+', ' ', text).strip(' .,:，：')[:300]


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
    'total_price_usd': 'Total price', 'carrier_unlocked': 'Carrier unlocked','memory_gb':'RAM',
    'cpu_model':'Processor','video_memory_gb':'Graphics memory','lens_mount':'Lens mount','lens_included':'Lens included','condition':'Condition','model':'Model'}


def display_label(attribute):
    return LABELS.get(attribute, attribute.replace('_', ' ').capitalize())


def analysis_error_message(code):
    return {
        'architecture_provider_budget_exhausted': 'This local test reached its model allowance. Saved evidence is retained. The test allowance must be available before investigation can continue.',
        'daily_goal_model_budget_exhausted': 'The daily model allowance has been reached. Saved evidence is retained; investigation needs available daily allowance to continue.',
        'goal_model_budget_exhausted': 'This purchase goal reached its model allowance. Saved evidence is retained; increase the goal allowance to continue.',
        'seller_message_text_limit': 'A saved seller question exceeded the message limit. Continue the saved investigation to rebuild a concise draft; your evidence is retained.',
        'seller_question_batch_too_long': 'These checks need separate short seller questions. Your requirements and evidence are retained.',
    }.get(code, 'The latest analysis needs another pass before a conclusion can be accepted. Saved evidence is retained.')


def evidence_value(text, requirement):
    value = text.strip()
    attribute, target = requirement['attribute'], requirement.get('target')
    if isinstance(target, bool) and value.lower() in ('yes', 'no', 'true', 'false'):
        return value.lower() in ('yes', 'true')
    is_numeric=type(target) in (int,float) or requirement.get('operator')=='between'
    if is_numeric:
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
    if is_numeric:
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
        item = candidate.get('display_item') or (candidate.get('snapshot') or {}).get('item', {})
        claim = (candidate.get('listing_assessment') or {}).get('claims', {}).get(attribute, {})
        if claim.get('state') == 'CONFLICT':
            return 'Conflicting listing details', 'Confirm exact variant'
        value = claim.get('value', item.get('listing_facts', {}).get(attribute))
        if value is None:
            values = {row['value'] for row in item.get('aspects',[]) if isinstance(row.get('value'),str)
                and re.sub(r'[^a-z0-9]','',str(row.get('name','')).casefold()) == attribute.replace('_','')}
            if len(values)==1:
                value=next(iter(values))
        if value is not None:
            source = 'Listing claim'
    if value is None:
        return 'Not confirmed', 'Evidence needed'
    if isinstance(value, bool):
        return ('Yes' if value else 'No'), source
    suffix = '%' if attribute.endswith('_pct') else ' GB' if attribute.endswith('_gb') else (' ' + unit if unit else '')
    return (format(value, ',g') if type(value) in (int, float) else str(value)) + suffix, source


def evidence_rows(goal, candidate, record):
    record = record or {}
    assessment = candidate.get('listing_assessment') or {}
    requirements = (goal.get('intent') or {}).get('requirements', goal.get('requirements', []))
    listing = {r['attribute']: r for r in assessment.get('requirements', [])}
    findings = (record.get('result') or candidate.get('result') or {}).get('findings', [])
    if candidate.get('result_invalidated'):
        findings = []
    attributes = list(dict.fromkeys([r['attribute'] for r in requirements] + [f['attribute'] for f in findings]))
    rows = []
    for attribute in attributes:
        requirement = next((r for r in requirements if r['attribute'] == attribute), {})
        finding = next((f for f in findings if f['attribute'] == attribute), {})
        declared = listing.get(attribute, {})
        value, source = current_value(candidate, record, attribute, requirement.get('unit', ''))
        if finding.get('requirement_status') == 'MET':
            status, next_step = 'Meets condition', 'No follow-up needed for this check'
        elif finding.get('requirement_status') == 'UNMET':
            status, next_step = 'Does not meet', 'Choose another listing or edit your condition'
        elif declared.get('state') == 'LISTED_MATCH':
            status, next_step = 'Matches listing', 'Already stated; no repeat question needed'
        elif declared.get('state') == 'LISTED_MISMATCH':
            status, next_step = 'Listed value differs', 'Review the discrepancy'
        elif declared.get('state') == 'CONFLICT':
            status, next_step = 'Conflicting details', 'Confirm the exact offered variant'
        elif value not in ('Not confirmed', 'Conflicting evidence', 'Conflicting listing details'):
            status, next_step = 'Claim found; proof needed', 'Request current evidence for the exact unit'
        else:
            status, next_step = 'Not disclosed', 'Ask seller for exact-unit evidence'
        if requirement.get('evidence_kind') == 'observation' and value != 'Not confirmed' and source in ('Unit evidence', 'Recorded unit evidence') and not finding:
            status, next_step = 'Unit evidence recorded', 'Awaiting reassessment'
        entries = assessment.get('claims', {}).get(attribute, {}).get('entries', [])
        origin = ', '.join(dict.fromkeys(e['source'] for e in entries)) if source == 'Listing claim' else source
        rows.append({'Check': display_label(attribute) + (' ' + declared['condition'] + (' ' + declared['unit'] if declared.get('unit') else '') if declared else ''),
            'Found': value, 'Source': origin if value != 'Not confirmed' else 'Not in captured listing', 'Status': status, 'Next step': next_step})
    for attribute in ('network', 'cosmetic_condition', 'repair_disclosure'):
        claim = assessment.get('claims', {}).get(attribute, {})
        if claim.get('value') is not None:
            rows.append({'Check': display_label(attribute), 'Found': str(claim['value']), 'Source': 'eBay listing',
                'Status': 'Seller disclosure', 'Next step': 'Review before deciding'})
    return rows


def presentation(goal, candidate, record=None):
    record = record or candidate.get('investigation_summary') or {}
    result = record.get('result') or candidate.get('result') or {}
    if candidate.get('result_invalidated') or 'requirements_revision' in goal and candidate.get('requirements_revision',goal['requirements_revision'])!=goal['requirements_revision']:
        result={}
    feedback = candidate.get('user_feedback') or {}
    summary = candidate.get('decision_summary') or {}
    recommended = candidate['candidate_id'] in goal['recommendations']
    position = goal['recommendations'].index(candidate['candidate_id']) + 1 if recommended else None
    rejected = feedback.get('decision') == 'reject' or bool(summary.get('exclusion')) or bool(result.get('suitability') == 'UNSUITABLE'
        and candidate.get('result_fresh') and not candidate.get('result_invalidated'))
    tasks = [t for t in record.get('pending_tasks', []) if t['status'] in ('PENDING', 'AWAITING_REPLY')]
    unavailable = (candidate.get('snapshot') or {}).get('item',{}).get('unavailable_reason')
    near=bool(candidate.get('near_match_options')) and feedback.get('decision')!='reject' and not unavailable
    if near:rejected=False
    states = {'ANALYSIS_FAILED':'Analysis needs attention', 'MODEL_UNAVAILABLE':'Analysis unavailable',
        'BUDGET_EXHAUSTED':'Analysis allowance reached', 'NEEDS_REVIEW':'Review needed',
        'RESPONSE_INCOMPLETE':'Analysis incomplete', 'ANALYSIS_PAUSED':'Investigation paused'}
    label = 'Listing unavailable' if unavailable else 'Rejected by you' if feedback.get('decision') == 'reject' else 'Does not meet your requirements' if rejected else '#' + str(position) + ' · Ready to compare' if recommended else (
        'Tracking paused' if goal.get('lifecycle') == 'PAUSED' else
        'Tracking stopped' if goal.get('lifecycle') in ('CANCELLED','EXPIRED','DECLINED','PURCHASED') else
        'Investigating…' if candidate.get('active_step') == 'INVESTIGATE' else 'Reading listing…' if candidate.get('active_step') == 'DETAIL' else
        'Could not load listing' if candidate.get('status') == 'DETAIL_FAILED' else 'Listing unavailable' if candidate.get('status') == 'UNAVAILABLE' else
        'Investigation queued' if candidate.get('queued_step') == 'INVESTIGATE' or candidate.get('status') in ('INVESTIGATING','QUEUED','RESEARCHING','NEEDS_CONTINUATION') else
        states[candidate['status']] if candidate.get('status') in states else
        'Waiting for seller' if any(t.get('status') == 'AWAITING_REPLY' for t in record.get('pending_tasks', [])) else
        'Evidence needed' if candidate.get('case_id') else 'Listing checked' if candidate.get('snapshot') else 'Found on eBay' if candidate.get('source_mode') == 'live_marketplace' else 'Worth investigating')
    if near:label='Near match · needs your approval'
    elif candidate.get('accepted_exceptions'):label='Ready with your accepted exception' if recommended else 'Exception accepted · evidence needed'
    facts = (candidate.get('display_item') or (candidate.get('snapshot') or {}).get('item', {})).get('listing_facts', {})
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
        known = {r['attribute'] for r in (candidate.get('listing_assessment') or {}).get('requirements', []) if r['state']=='LISTED_MATCH'}
        missing = [row['label'] for row in facts if row['attribute'] not in known and row['value'][1] != 'Unit evidence']
    attention = ' · '.join(row['label'] for row in risks) if risks else 'Requirements and evidence reviewed' if recommended and not rejected else 'Needs evidence: ' + ', '.join(missing) if missing else 'Review the listing and outstanding checks'
    failed=[display_label(f['attribute']) for f in result.get('findings',[]) if f.get('requirement_status')=='UNMET']
    if failed:
        attention='Does not meet: '+', '.join(failed)
    seller_checks = {check for task in tasks if task.get('kind')=='seller_contact' for check in task.get('check_ids',[])}
    questions = [display_label(f['attribute']) for f in result.get('findings',[]) if f.get('check_id') in seller_checks]
    if questions and not risks and not rejected:
        attention = 'Ask seller: ' + ' · '.join(questions[:3])
    if candidate.get('status') == 'ANALYSIS_PAUSED':
        attention = 'Listing loaded · analysis is not enabled yet' if candidate.get('analysis_reason') == 'model_not_enabled' else 'Listing loaded · investigation is paused'
    elif candidate.get('status') in states:
        reason = candidate.get('failure_reason') or record.get('last_error') or candidate.get('analysis_reason')
        attention = analysis_error_message(reason) if reason else states[candidate['status']]
    match = candidate.get('scope_match') or {}
    if match.get('status') == 'UNCERTAIN':
        attention = match['reason']
    elif rejected and summary.get('exclusion'):
        attention = summary['exclusion']
    return {'label': label, 'recommended': recommended and not rejected, 'rejected': rejected, 'risks': summary.get('risks', []),
        'reason': summary.get('exclusion') or candidate.get('exclusion_reason'), 'price': price_value, 'price_note': price_note,
        'storage': values['storage_gb'], 'battery': values['battery_health_pct'], 'findings': findings, 'tasks': tasks,
        'facts': facts, 'attention': attention}
