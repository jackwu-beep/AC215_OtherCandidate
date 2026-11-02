import math

from .agent.tools import digest
from .numeric_evidence import validate_numeric_anchor


def reviewed_values(record, snapshot):
    result = record.get('result') or {}
    if not record.get('result_fresh') or not result.get('coverage_reviewed') or result.get('suitability') != 'SUITABLE':
        return {}
    inactive = {i for e in record['evidence'] for i in e.get('supersedes', [])}
    ledger = {e['evidence_id']: e for e in record['evidence'] if e['evidence_id'] not in inactive}
    facts = {}
    for check in result.get('findings', []):
        if check.get('requirement_status') != 'MET' or check.get('evidence_status') != 'SUPPORTED':
            continue
        sources = [ledger[i] for i in check.get('evidence_ids', []) if i in ledger and ledger[i]['kind'] in ('observation', 'buyer_confirmation')
            and ledger[i]['subject'] == record['product']['subject'] and ledger[i]['time'] == 'current' and ledger[i]['certainty'] == 'asserted'
            and ledger[i]['attribute'] == check['attribute'] and type(ledger[i]['value']) in (int, float)]
        if sources and len({e['value'] for e in sources}) == 1 and all(math.isfinite(e['value']) for e in sources):
            value = sources[0]['value']
            if check['attribute'] == 'battery_health_pct' and not 0 <= value <= 100:
                continue
            if check['attribute'] == 'storage_gb' and value <= 0 or check['attribute'] == 'shutter_count' and value < 0:
                continue
            try:
                for source in sources:
                    validate_numeric_anchor(value, source['text'], attribute=check['attribute'])
            except ValueError:
                continue
            facts[check['attribute']] = {'value': sources[0]['value'], 'source_ids': [e['evidence_id'] for e in sources]}
    for attribute in ('storage_gb', 'battery_health_pct', 'shutter_count'):
        if attribute in facts:
            continue
        active = [e for e in [*ledger.values(), *record.get('assertions', [])] if e['attribute'] == attribute
            and e.get('subject') == record['product']['subject'] and e.get('time') == 'current'
            and e.get('certainty') == 'asserted' and e.get('value') is not None]
        sources = [e for e in active if e.get('kind') in ('observation', 'buyer_confirmation') and type(e['value']) in (int, float)]
        if not sources or len({('number', float(e['value'])) if type(e['value']) in (int, float) else (type(e['value']).__name__, str(e['value'])) for e in active}) != 1:
            continue
        value = sources[0]['value']
        if not math.isfinite(value) or attribute == 'storage_gb' and value <= 0 or attribute == 'battery_health_pct' and not 0 <= value <= 100:
            continue
        if attribute == 'shutter_count' and (value < 0 or int(value) != value):
            continue
        try:
            for source in sources:
                validate_numeric_anchor(value, source['text'], attribute=attribute)
        except ValueError:
            continue
        facts[attribute] = {'value': value, 'source_ids': [e['evidence_id'] for e in sources], 'support': 'provided_unit_observation'}
    return {'case_revision': record['revision'], 'requirements_revision': record['purchase_goal_requirements_revision'],
        'snapshot': digest(snapshot['item']), 'facts': facts}


def comparison_key(goal, candidate, *, verified=False):
    from .goal_candidates import advertised, snapshot_total
    from .goal_checkout import checked_quote
    facts = advertised(candidate)
    saved = candidate.get('reviewed_value_facts') or {}
    valid = (candidate.get('result_fresh') and not candidate.get('result_invalidated')
        and saved.get('case_revision') == candidate.get('case_revision')
        and saved.get('requirements_revision') == goal.get('requirements_revision')
        and saved.get('snapshot') == digest((candidate.get('snapshot') or {}).get('item')))
    values, details = [], []
    for rule in goal.get('value_priorities', []):
        attribute = rule['attribute']
        source_ids = []
        support = 'reviewed_unit'
        if attribute == 'total_price_usd':
            if goal['budget_scope'] == 'all_in':
                current = checked_quote(goal, candidate)
                amount = candidate['checkout_total']['amount_minor'] if current else None
                source_ids = [candidate['checkout_total']['evidence_id']] if current else []
            else:
                amount = snapshot_total(candidate.get('snapshot') or {})
                source_ids = ['listing:' + (candidate.get('item_id') or candidate.get('summary', {}).get('itemId', 'unassigned'))] if amount is not None else []
            value = amount / 100 if amount is not None else None
        elif verified:
            fact = saved.get('facts', {}).get(attribute, {}) if valid else {}
            value, source_ids = fact.get('value'), fact.get('source_ids', [])
            support = fact.get('support', 'reviewed_unit')
        else:
            value = facts.get(attribute)
            source_ids = ['listing:' + (candidate.get('item_id') or candidate.get('summary', {}).get('itemId', 'unassigned'))] if value is not None else []
        known = type(value) in (int, float) and math.isfinite(value)
        values.append((0, value if rule['direction'] == 'lower' else -value) if known else (1, 0))
        details.append({'attribute': attribute, 'direction': rule['direction'], 'value': value if known else None,
            'source_ids': source_ids, 'scope': support if verified and attribute != 'total_price_usd' else 'advertised_or_checkout',
            'unknown': not known})
    return tuple(values), details
