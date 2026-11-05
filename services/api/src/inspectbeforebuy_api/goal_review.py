import re
import unicodedata

from .agent.tools import digest


REASONS = {
    'wifi_only': 'Wi-Fi only · no cellular service',
    'missing_sim_tray': 'SIM tray missing',
    'random_unit': 'The delivered device is not specified',
    'custom': 'Other reason',
    'not_for_me': 'Not for me · no reason given',
}


def feedback_options(goal, candidate):
    options = [{'code': row['code'], 'label': row['label'], 'source_id': row['source_id'], 'kind': 'disclosure'} for row in signals(candidate)]
    for requirement in (goal.get('intent') or {}).get('requirements', goal.get('requirements', [])):
        if requirement['attribute'] == 'total_price_usd':
            continue
        name = re.sub(r'_(?:gb|pct|usd|mp)$', '', requirement['attribute']).replace('_', ' ').capitalize()
        options.append({'code': 'requirement_' + digest(requirement['requirement_id'])[:16],
            'label': name + ' does not suit my needs',
            'requirement_id': requirement['requirement_id'], 'kind': 'preference_note'})
    options.extend({'code': code, 'label': label, 'kind': 'preference_note'} for code, label in [
        ('price', 'Price or overall value'), ('condition', 'Condition or wear'),
        ('compatibility', 'Compatibility with my setup'), ('seller', 'Seller or delivery terms'), ('custom', 'Another reason')])
    return options


def clean_reason(text):
    text = ' '.join(''.join(c for c in unicodedata.normalize('NFKC', text) if unicodedata.category(c) not in ('Cc', 'Cf')).split())
    chars = ''.join(c.lower() for c in text if c.isalnum())
    placeholders = {'na', 'none', 'idk', 'test', 'asdf', 'asdfgh', 'qwerty', '不知道', '随便', '没有', '无所谓', '哈哈', '呵呵'}
    cjk = sum('\u3400' <= c <= '\u9fff' for c in chars)
    meaningful = chars in {'贵', '重', '慢', '丑', '旧', '坏', '卡', 'hot', 'big', 'old'} or (
        chars not in placeholders and len(set(chars)) >= 2 and not chars.isdigit() and (cjk >= 2 or len(chars) >= 4))
    return text[:500] if meaningful else ''


def signals(candidate):
    item = (candidate.get('snapshot') or {}).get('item') or {}
    text = item.get('title', candidate.get('title', '')) + '\n' + item.get('description', '')
    patterns = {
        'wifi_only': r'(?<!not )\bwi[\s-]?fi\s*only\b|will not connect with any network',
        'missing_sim_tray': r'\bsim\s+(?:card\s+)?tray\s+(?:is\s+)?missing\b|\bmissing\s+(?:the\s+)?sim\s+(?:card\s+)?tray\b',
        'random_unit': r'\bchosen at random\b|\brandom(?:ly)?\s+(?:selected|chosen|phone|device)\b|\byou may receive a model not pictured\b',
    }
    result = []
    for code, pattern in patterns.items():
        match = re.search(pattern, text, re.I)
        if match:
            result.append({'code': code, 'label': REASONS[code], 'quote': match.group(0),
                'source_id': 'listing:' + candidate.get('item_id', candidate.get('candidate_id', 'unknown')), 'scope': 'seller_disclosure'})
    return result


def explicit_battery(candidate):
    text = ((candidate.get('snapshot') or {}).get('item') or {}).get('description', '')
    pattern = r'\bbattery\s+(?:is\s+at\s+|health(?:\s+level)?\s*[:=]\s*)(\d+(?:\.\d+)?)\s*%'
    matches = list(re.finditer(pattern, text, re.I))
    if any(re.match(r'\s*(?:\+|minimum|(?:or|to)\s+(?:\d|higher|above|more)|[-–/]\s*\d)', text[m.end():], re.I) for m in matches):
        return None, ''
    values = {float(m[1]) for m in matches}
    return (next(iter(values)), matches[0].group(0)) if len(values) == 1 and all(0 <= v <= 100 for v in values) else (None, '')


def policy_block(goal, candidate):
    if (candidate.get('user_feedback') or {}).get('decision') == 'reject':
        return 'You rejected this item'
    present = {s['code'] for s in signals(candidate)}
    for rule in goal.get('review_rules', []):
        if rule['reason_code'] in present:
            return 'Your purchase preference: ' + REASONS[rule['reason_code']]
    return None


def exclusion(goal, candidate):
    unavailable = (candidate.get('snapshot') or {}).get('item', {}).get('unavailable_reason')
    if unavailable:
        return unavailable
    from .goal_scope import scope
    match = scope(goal,candidate)
    if match and match['status'] == 'MISMATCH':
        return match['reason']
    blocked = policy_block(goal, candidate)
    if blocked:
        return blocked
    from .goal_candidates import advertised, snapshot_total
    facts = advertised(candidate)
    total = snapshot_total(candidate.get('snapshot') or {})
    price = facts.get('item_price') or {}
    amount = total if total is not None else price.get('amount_minor') if price.get('currency') == 'USD' else None
    battery, quote = explicit_battery(candidate)
    storage = facts.get('storage_gb')
    saved = candidate.get('reviewed_value_facts') or {}
    trusted = (candidate.get('result_fresh') and not candidate.get('result_invalidated')
        and saved.get('requirements_revision') == goal['requirements_revision']
        and saved.get('snapshot') == digest((candidate.get('snapshot') or {}).get('item')))
    if trusted and saved.get('facts', {}).get('battery_health_pct'):
        battery = saved['facts']['battery_health_pct']['value']
    if trusted and saved.get('facts', {}).get('storage_gb'):
        storage = saved['facts']['storage_gb']['value']
    requirements = (goal.get('intent') or {}).get('requirements') or goal.get('requirements', [])
    from contracts.conditions import matches,exceeds_upper
    for row in requirements:
        attribute = row['attribute']
        value = amount / 100 if attribute == 'total_price_usd' and amount is not None else storage if attribute == 'storage_gb' else battery if attribute == 'battery_health_pct' else None
        if value is None:
            continue
        if attribute=='total_price_usd':
            from .goal_checkout import checked_quote
            checkout=candidate.get('checkout_total') if goal.get('budget_scope','before_tax')=='all_in' and checked_quote(goal,candidate) else None
            if checkout:
                value=checkout['amount_minor']/100
            exact=bool(checkout) or goal.get('budget_scope','before_tax')=='before_tax' and total is not None
            failed=matches(value,row) is False if exact else exceeds_upper(value,row)
        else:
            failed=matches(value,row) is False
        if failed:
            if attribute == 'total_price_usd':
                return 'Known price exceeds explicit budget' if exceeds_upper(value,row) else 'Known price does not meet your price condition'
            from contracts.conditions import describe
            return 'Current listing discloses ' + attribute.replace('_', ' ') + ' ' + str(value) + '; your requirement is ' + describe(row)
    return None


def risk_priority(candidate):
    return sum(2 if s['code'] == 'random_unit' else 1 for s in signals(candidate))


def battery_question(record, checks, question):
    battery = next((c for c in checks if c['attribute'] == 'battery_health_pct' and c.get('target') is not None), None)
    if not record.get('purchase_goal_id') or not battery:
        return question
    from contracts.conditions import describe
    import re
    comparison='at least '+format(battery['target'],'g') if battery['operator']=='gte' else describe(battery)
    number = format(battery['target'], 'g') if battery['operator'] != 'between' else None
    if re.search(r'battery health', question, re.I) and (number is None or number in question) and re.search(r'screenshot', question, re.I):
        return question
    return question + '\nIs battery health ' + comparison + '% on the exact unit you would send? A current Battery Health screenshot of that unit would help.'
