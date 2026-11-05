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
    try:
        age = clock - datetime.fromisoformat(quote['checked_at']).timestamp()
        return (quote['delivery_scope'] == digest([goal['delivery_country'], goal.get('delivery_postal_code')]) and quote['snapshot'] == digest(candidate['snapshot']['item'])
            and candidate.get('price_evidence_scopes', {}).get(quote['evidence_id']) == 'all_in' and 0 <= age <= 3600)
    except (KeyError, ValueError, TypeError):
        return False


def checkout_metadata(goal, candidate, amount_minor, evidence_id):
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
    if amount_minor < (minimum if minimum is not None else price['amount_minor']):
        raise ValueError('checkout_total_below_known_item_and_shipping_price')
    return {'amount_minor': amount_minor, 'evidence_id': evidence_id, 'requirements_revision': goal['requirements_revision'],
        'delivery_scope': digest([goal['delivery_country'], goal.get('delivery_postal_code')]),
        'snapshot': digest(snapshot['item']), 'checked_at': datetime.now(timezone.utc).isoformat(), 'scope': 'all_in'}
