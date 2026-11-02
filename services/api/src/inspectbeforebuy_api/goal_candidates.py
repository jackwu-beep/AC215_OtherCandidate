import re


def snapshot_total(snapshot):
    facts = snapshot.get('item', {}).get('listing_facts', {})
    item, shipping = facts.get('item_price'), facts.get('shipping_price')
    if not item or not shipping or item.get('currency') != 'USD' or shipping.get('currency') != 'USD':
        return None
    if facts.get('sale_type') != 'fixed_price':
        return None
    return item['amount_minor'] + shipping['amount_minor']


def advertised(candidate):
    item = (candidate.get('snapshot') or {}).get('item') or {}
    summary = candidate.get('summary') or {}
    facts = dict(item.get('listing_facts') or {})
    aspects = item.get('aspects') or summary.get('localizedAspects') or []
    for key, name in [('model', 'model'), ('storage_gb', 'storage capacity')]:
        values = [r['value'] for r in aspects if str(r.get('name', '')).lower() == name and isinstance(r.get('value'), str)]
        if len(set(values)) == 1 and not facts.get(key):
            if key == 'storage_gb':
                match = re.fullmatch(r'\s*(\d+)\s*GB\s*', values[0], re.I)
                facts[key] = int(match[1]) if match else None
            else:
                facts[key] = values[0]
    if not facts.get('item_price') and isinstance(summary.get('price'), dict):
        from .ebay import usd
        facts['item_price'] = usd(summary['price'])
    return facts


def priority(goal, candidate):
    facts = advertised(candidate)
    requirements = (goal.get('intent') or {}).get('requirements') or goal.get('requirements', [])
    ceiling = min((r['target'] for r in requirements if r['attribute'] == 'total_price_usd' and r['operator'] == 'lte'), default=None)
    total = snapshot_total(candidate.get('snapshot') or {})
    price = facts.get('item_price') or {}
    minimum = total if total is not None else price.get('amount_minor') if price.get('currency') == 'USD' else None
    from .goal_checkout import checked_quote
    checkout = candidate.get('checkout_total') if goal.get('budget_scope') == 'all_in' and checked_quote(goal, candidate) else None
    if checkout:
        minimum = checkout['amount_minor']
    over = ceiling is not None and minimum is not None and minimum > round(ceiling * 100)
    mismatch, preferred = 0, 0
    reasons = []
    for row in requirements:
        value = facts.get(row['attribute'])
        if value is None or row['attribute'] == 'total_price_usd':
            continue
        matches = value == row['target'] if row['operator'] == 'eq' else value is not None if row['operator'] == 'known' else (
            type(value) in (int, float) and type(row['target']) in (int, float) and (value >= row['target'] if row['operator'] == 'gte' else value <= row['target']))
        mismatch += int(not matches)
        reasons.append('Advertised ' + row['attribute'] + ' ' + str(value) + (' matches' if matches else ' differs from') + ' your requirement; actual-unit verification remains separate.')
    for row in goal.get('soft_preferences', []):
        value = facts.get(row.get('attribute'))
        if value is not None and str(row.get('value', '')).casefold() in str(value).casefold():
            preferred += 1
            reasons.append('Advertised ' + row['attribute'] + ' matches your stated preference.')
    models = [m for m in (goal.get('plan') or {}).get('model_options', []) if m.lower() not in ('phone', 'camera', 'computer', 'used phone')]
    model_match = not models or not facts.get('model') or any(m.casefold() in str(facts['model']).casefold() for m in models)
    if checkout:
        reasons.append('Buyer-confirmed checkout total: USD ' + format(checkout['amount_minor'] / 100, '.2f') + ' including shipping and tax; qualification requires fresh review.')
    elif minimum is None:
        reasons.append('Price is unknown; retain for a bounded investigation.')
    elif total is None:
        reasons.append('Item price is known; delivered total remains unconfirmed.')
    else:
        reasons.append('Comparable listed item plus shipping: USD ' + format(total / 100, '.2f') + ' before tax.')
    reasons.append('Evidence completeness is not used as a value score.')
    from .goal_value import comparison_key
    value_key, value_details = comparison_key(goal, candidate)
    from .goal_review import risk_priority
    key = (int(over), mismatch, int(not model_match), -preferred, risk_priority(candidate), *value_key, int(minimum is None), minimum or 0)
    return key, reasons, {'advertised_model': facts.get('model'), 'advertised_storage_gb': facts.get('storage_gb'),
        'item_plus_shipping_minor': total, 'checkout_total_minor': checkout['amount_minor'] if checkout else None,
        'currency': 'USD', 'tax_included': bool(checkout), 'actual_unit_verified': False, 'value_priorities': value_details}
