import copy
from datetime import datetime, timezone
import time

from .agent.tools import digest
from .goal_candidates import snapshot_total


def case_intent(goal):
    return copy.deepcopy(goal['intent'])


def checked_quote(goal, candidate, *, clock=None):
    quote = candidate.get('checkout_total') or {}
    clock = time.time() if clock is None else clock
    from .goal_negotiation import current, quote_binding
    negotiation = candidate.get('negotiation') or {}
    listed = ((candidate.get('snapshot') or {}).get('item', {}).get('listing_facts', {}).get('item_price') or {}).get('amount_minor')
    if (current(goal, candidate) and negotiation.get('status') in ('AGREED', 'PRICE_ACCEPTABLE', 'FIRM_PRICE') and negotiation.get('quoted_item_minor') is not None
            and negotiation.get('quoted_item_minor') != listed and quote.get('negotiation_quote') != quote_binding(candidate)):
        return False
    try:
        age = clock - datetime.fromisoformat(quote['checked_at']).timestamp()
        return (quote['delivery_scope'] == digest([goal['delivery_country'], goal.get('delivery_postal_code')]) and quote['snapshot'] == digest(candidate['snapshot']['item'])
            and candidate.get('price_evidence_scopes', {}).get(quote['evidence_id']) == 'all_in' and 0 <= age <= 3600)
    except (KeyError, ValueError, TypeError):
        return False


def checkout_metadata(goal, candidate, amount_minor, evidence_id, *, item_minor=None):
    requirements = (goal.get('intent') or {}).get('requirements', goal['requirements'])
    if any(r['attribute'] == 'total_price_usd' and r['evidence_kind'] != 'buyer_confirmation' for r in requirements):
        raise ValueError('review_requirements_to_use_buyer_confirmed_checkout_total')
    snapshot = candidate.get('snapshot') or {}
    facts = snapshot.get('item', {}).get('listing_facts', {})
    price = facts.get('item_price') or {}
    try:
        age = time.time() - datetime.fromisoformat(snapshot['fetched_at'].replace('Z', '+00:00')).timestamp()
    except (KeyError, ValueError):
        age = 3601
    if (goal['budget_scope'] != 'all_in' or facts.get('sale_type') != 'fixed_price' or price.get('currency') != 'USD'
            or snapshot.get('item', {}).get('unavailable_reason') or not 0 <= age <= 3600):
        raise ValueError('checkout_requires_fresh_available_usd_fixed_price_listing')
    minimum = snapshot_total(snapshot)
    from .goal_negotiation import current, quote_binding
    negotiation = candidate.get('negotiation') or {}
    binding = None
    if current(goal, candidate) and negotiation.get('status') in ('AGREED', 'PRICE_ACCEPTABLE', 'FIRM_PRICE') and negotiation.get('quoted_item_minor'):
        quoted_item = negotiation['quoted_item_minor']
        if quoted_item != price['amount_minor'] and item_minor != quoted_item:
            raise ValueError('confirm_checkout_item_price_matches_seller_quote')
        if item_minor is not None and item_minor != quoted_item:
            raise ValueError('confirm_checkout_item_price_matches_seller_quote')
        binding = quote_binding(candidate)
        shipping = facts.get('shipping_price') or {}
        minimum = quoted_item + (shipping['amount_minor'] if shipping.get('currency') == 'USD' else 0)
    if amount_minor < (minimum if minimum is not None else price['amount_minor']):
        raise ValueError('checkout_total_below_known_item_and_shipping_price')
    return {'amount_minor': amount_minor, 'evidence_id': evidence_id, 'requirements_revision': goal['requirements_revision'],
        'delivery_scope': digest([goal['delivery_country'], goal.get('delivery_postal_code')]),
        'snapshot': digest(snapshot['item']), 'checked_at': datetime.now(timezone.utc).isoformat(), 'scope': 'all_in',
        'item_minor': item_minor, 'negotiation_quote': binding}
