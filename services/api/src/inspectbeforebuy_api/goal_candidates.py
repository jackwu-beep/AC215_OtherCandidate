import re


def display_item(candidate):
    snapshot = (candidate.get('snapshot') or {}).get('item')
    from .ebay import safe_image_url, usd
    summary = candidate.get('summary') or {}
    gallery = [row['imageUrl'] for row in [summary.get('image')] + (summary.get('additionalImages') or [])
        if isinstance(row, dict) and safe_image_url(row.get('imageUrl'))]
    if snapshot:
        return {**snapshot,'gallery':snapshot.get('gallery') or gallery}
    shipping = summary.get('shippingOptions') or []
    costs = [usd(row.get('shippingCost')) for row in shipping]
    cost = costs[0] if costs and all(c is not None and c == costs[0] for c in costs) else None
    return {'gallery':gallery, 'condition':summary.get('condition',''), 'listing_facts':{
        'item_price':usd(summary.get('price')), 'shipping_price':cost}, 'title':candidate['title']}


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
    aliases={'model':('model',),'storage_gb':('storage capacity','ssd capacity','hard drive capacity'),
        'memory_gb':('ram size','installed ram','memory'),'shutter_count':('shutter count','shutter actuations'),
        'lens_mount':('lens mount','mount'),'cpu_model':('processor','processor model','cpu')}
    normalize=lambda value:re.sub(r'[^a-z0-9]','',value.lower())
    for key, names in aliases.items():
        values = [r['value'] for r in aspects if normalize(str(r.get('name',''))) in {normalize(n) for n in names} and isinstance(r.get('value'), str)]
        if len(set(values)) == 1 and not facts.get(key):
            if key.endswith('_gb'):
                match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(GB|TB)\s*', values[0], re.I)
                facts[key] = float(match[1])*(1024 if match[2].lower()=='tb' else 1) if match else None
            elif key=='shutter_count':
                match=re.fullmatch(r'\s*([\d,]+)\s*(?:actuations|shots)?\s*',values[0],re.I)
                facts[key]=int(match[1].replace(',','')) if match else None
            else:
                facts[key] = values[0]
    if not facts.get('item_price') and isinstance(summary.get('price'), dict):
        from .ebay import usd
        facts['item_price'] = usd(summary['price'])
    from .goal_listing_assessment import listing_claims
    for key, claim in listing_claims(candidate).items():
        facts[key] = claim['value']
    return facts


def priority(goal, candidate):
    facts = advertised(candidate)
    requirements = (goal.get('intent') or {}).get('requirements') or goal.get('requirements', [])
    prices = [r for r in requirements if r['attribute']=='total_price_usd']
    total = snapshot_total(candidate.get('snapshot') or {})
    price = facts.get('item_price') or {}
    minimum = total if total is not None else price.get('amount_minor') if price.get('currency') == 'USD' else None
    from .goal_checkout import checked_quote
    checkout = candidate.get('checkout_total') if goal.get('budget_scope') == 'all_in' and checked_quote(goal, candidate) else None
    if checkout:
        minimum = checkout['amount_minor']
    from contracts.conditions import matches,exceeds_upper
    exact=bool(checkout) or goal.get('budget_scope')=='before_tax' and total is not None
    over=minimum is not None and any(matches(minimum/100,r) is False if exact else exceeds_upper(minimum/100,r) for r in prices)
    mismatch, preferred = 0, 0
    reasons = []
    for row in requirements:
        value = facts.get(row['attribute'])
        if value is None or row['attribute'] == 'total_price_usd':
            continue
        from contracts.conditions import matches
        matched = matches(value,row)
        mismatch += int(matched is False)
        reasons.append('Advertised ' + row['attribute'] + ' ' + str(value) + (' matches' if matched else ' differs from') + ' your requirement; actual-unit verification remains separate.')
    for row in goal.get('soft_preferences', []):
        value = facts.get(row.get('attribute'))
        if value is not None and str(row.get('value', '')).casefold() in str(value).casefold():
            preferred += 1
            reasons.append('Advertised ' + row['attribute'] + ' matches your stated preference.')
    models = [] if goal.get('search_query') else [m for m in (goal.get('plan') or {}).get('model_options', []) if m.lower() not in ('phone', 'camera', 'computer', 'used phone')]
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
