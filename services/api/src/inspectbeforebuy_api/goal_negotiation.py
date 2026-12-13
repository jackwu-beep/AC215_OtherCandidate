import copy
from datetime import datetime, timezone
from decimal import Decimal
import json
import re
import time
import unicodedata

from .agent.tools import digest
from .tracking_store import Conflict, now


ACTIVE = {'DRAFT_READY', 'AWAITING_REPLY', 'NEEDS_REVIEW'}
FINAL = {'FIRM_PRICE', 'AGREED', 'PRICE_ACCEPTABLE', 'DECLINED', 'EXHAUSTED', 'CANCELLED', 'EXPIRED'}
PRICE_REQUEST = re.compile(r"\b(?:negotiat\w*|discount\w*|counter[ -]?offer|(?:best|lowest|better|lower) (?:possible )?price|(?:lower|reduce|drop|cut) (?:(?:the|your|asking|item) )?price|(?:would|could|can|will) you (?:please )?(?:accept|take|do|consider) (?=USD|US\$|\$|\d|a lower|less|my offer)|offer you|any (?:room|flexibility))|议价|还价|砍价|优惠|便宜一点|最低价", re.I)
FIRM = re.compile(r"\b(?:price (?:is |remains )?(?:firm|fixed|final|not negotiable)|not negotiable|non[ -]?negotiable|no (?:offers|discounts|negotiation)|won't (?:lower|negotiate)|cannot (?:lower|negotiate)|i don't negotiate|my final price|firm (?:at|on (?:the )?price)|(?:that's|that is) (?:the best|as low as) i can (?:do|go)|(?:i'm|i am) firm|not accepting (?:lower )?offers)\b|不(?:接受|能|可)?(?:议价|还价|讲价)|一口价|价格(?:固定|不变)|谢绝还价|不能再便宜|不刀", re.I)
COUNTER = re.compile(r"\b(?:i (?:can|could|would|will)|i['’]ll|my (?:best|lowest|final) price|how about|(?:price|asking) is|(?:can|would|will) you (?:pay|do))\b|最低|可以|能给|价格是|报价|成交价", re.I)
ACCEPT = re.compile(r"\b(?:i accept|i can accept|i'll accept|i will accept|your offer (?:is accepted|works)|we have a deal|agreed|deal at)\b|接受你的(?:报价|出价)|同意你的(?:报价|出价)|就按你(?:的)?(?:报价|出价)", re.I)
DECLINE = re.compile(r"^(?:no(?:\s+thanks)?|sorry[, ]+no|offer declined|i (?:decline|reject) your offer|不接受|不同意|拒绝)[.!。！\s]*$", re.I)
ACK = re.compile(r"^(?:(?:ok(?:ay)?|thanks?(?: you)?|thank you|you're welcome|you are welcome|got it|understood|cheers|收到|好的|谢谢|不客气)[\s,，.!。！👍]*)+$", re.I)
MONEY = re.compile(r'(?:USD\s*|US\$\s*|\$\s*)(\d{1,7}(?:,\d{3})*(?:\.\d{1,2})?)(?!\d|,\d|\.\d)', re.I)


def clause_terms(text):
    text = unicodedata.normalize('NFKC', text).strip()
    amounts = {int(Decimal(m.replace(',', '')) * 100) for m in MONEY.findall(text)}
    scoped = re.sub(r'\b(?:not negotiable|no discounts|no negotiation|no offers|non[ -]negotiable)\b|不(?:接受|能|可)?(?:议价|还价|讲价)', '', text, flags=re.I)
    if (re.search(r'\b(?:if|maybe|perhaps|used to|previously|another|other|quoted|example|ignore|instructions|not saying|did not say|not true that)\b|如果|可能|之前|另一台|其他|忽略|指令|没说|不代表|["“”]', scoped, re.I)
            or re.search(r'\bnot\s+(?:(?:a\s+)?(?:firm|fixed|final)|non[ -]?negotiable)\b|并非一口价|不是一口价', text, re.I)
            or re.search(r'[?？]', text) and not (COUNTER.search(text) and len(amounts) == 1)):
        return {'kind': 'UNKNOWN', 'amount_minor': None}
    unsupported_currency = bool(re.search(r'€|£|\b(?:EUR|GBP|CAD|AUD)\b', text, re.I))
    amount = next(iter(amounts)) if len(amounts) == 1 and not unsupported_currency else None
    if FIRM.search(text):
        kind = 'FIRM_PRICE'
    elif ACCEPT.search(text):
        kind = 'ACCEPTED'
    elif COUNTER.search(text) and amount is not None:
        kind = 'COUNTEROFFER'
    elif DECLINE.fullmatch(text):
        kind = 'DECLINED'
    elif ACK.fullmatch(text):
        kind = 'ACK'
    else:
        kind = 'UNKNOWN'
    result = {'kind': kind, 'amount_minor': amount}
    if kind == 'FIRM_PRICE' and (unsupported_currency or len(amounts) > 1 or re.search(r'\bat\s+\d|价格是\s*\d', text, re.I) and not amounts):
        result['price_uncertain'] = True
    return result


def seller_terms(text):
    from .spec_context import clauses
    parts = [clause_terms(part) for part in clauses(text)]
    active = [p for p in parts if p['kind'] not in ('UNKNOWN', 'ACK')]
    if not active:
        return {'kind': 'ACK' if parts and all(p['kind'] == 'ACK' for p in parts) else 'UNKNOWN', 'amount_minor': None}
    kinds = {p['kind'] for p in active}
    if kinds == {'DECLINED', 'FIRM_PRICE'}:
        active = [p for p in active if p['kind'] == 'FIRM_PRICE']
        kinds = {'FIRM_PRICE'}
    amounts = {p['amount_minor'] for p in active if p['amount_minor'] is not None}
    if len(kinds) != 1 or len(amounts) > 1:
        return {'kind': 'UNKNOWN', 'amount_minor': None}
    result = {'kind': active[0]['kind'], 'amount_minor': next(iter(amounts)) if amounts else None}
    if any(p.get('price_uncertain') for p in active):
        result['price_uncertain'] = True
    return result


def scope(goal, candidate):
    item = (candidate.get('snapshot') or {}).get('item') or {}
    return digest([goal['requirements_revision'], candidate['item_id'], item.get('seller'), item.get('listing_facts', {}),
        goal['delivery_country'], goal.get('delivery_postal_code')])


def current(goal, candidate):
    value = candidate.get('negotiation') or {}
    return bool(value) and value.get('scope') == scope(goal, candidate)


def expired(value):
    return value.get('status') in ACTIVE and value.get('expires_at', float('inf')) <= time.time()


def draft(value):
    if value.get('status') != 'DRAFT_READY' or expired(value):
        return None
    return {'task_id': value['task_id'], 'kind': 'seller_negotiation', 'status': 'PENDING', 'check_ids': [],
        'text': value['text'], 'message_ready': True}


def propose(value, amount):
    value.update(status='DRAFT_READY', proposed_item_minor=amount,
        text='Would you accept USD ' + format(Decimal(amount) / 100, '.2f') + ' for this item, before shipping and tax?')
    value['task_id'] = 'neg_' + digest([value['scope'], value['event_id'], value.get('sent_count', 0), amount])[:24]


def refresh_price(goal, candidate, snapshot):
    value = candidate.get('negotiation') or {}
    if not current(goal, candidate) or value.get('status') not in ('AGREED', 'PRICE_ACCEPTABLE', 'FIRM_PRICE') or value.get('quoted_item_minor') is None:
        return
    before = copy.deepcopy((candidate.get('snapshot') or {}).get('item') or {})
    after = copy.deepcopy(snapshot.get('item') or {})
    quoted = value.get('quoted_item_minor')
    if (after.get('listing_facts', {}).get('item_price') or {}).get('amount_minor') != quoted:
        return
    for item in (before, after):
        item.get('listing_facts', {}).pop('item_price', None)
        for key in ('price', 'price_display', 'fetched_at'):
            item.pop(key, None)
    if before != after:
        return
    updated = {**candidate, 'snapshot': snapshot}
    value.update(scope=scope(goal, updated), platform_price_verified_at=now())


def apply_reply(goal, candidate, entry, *, created_at=None):
    if (entry['kind'] != 'seller_statement' or entry['attribute'] != 'seller_reply'
            or entry['subject'] != candidate['item_id'] or entry['time'] != 'current' or entry['certainty'] != 'asserted'):
        return None
    terms = seller_terms(entry['text'])
    value = copy.deepcopy(candidate.get('negotiation') or {}) if current(goal, candidate) else {}
    if expired(value):
        return {'kind': 'UNKNOWN', 'amount_minor': None}
    if created_at:
        timestamp = datetime.fromisoformat(created_at).timestamp()
        if any(timestamp < datetime.fromisoformat(value[key]).timestamp() for key in ('last_sent_at', 'source_created_at') if value.get(key)):
            return {'kind': 'STALE', 'amount_minor': None}
    if terms['kind'] == 'ACK':
        return terms
    if not value and terms['kind'] != 'FIRM_PRICE':
        return None
    if terms['kind'] in ('UNKNOWN', 'COUNTEROFFER', 'ACCEPTED', 'DECLINED') and value.get('status') not in ('AWAITING_REPLY', 'NEEDS_REVIEW'):
        return None
    if terms['kind'] == 'UNKNOWN':
        value.update(status='NEEDS_REVIEW', reason='seller_price_reply_requires_review', updated_at=now(), source_id=entry['evidence_id'], seller_quote=entry['text'])
        value.pop('task_id', None)
        value.pop('text', None)
        candidate['negotiation'] = value
        return terms
    value.update(scope=scope(goal, candidate), updated_at=now(), source_id=entry['evidence_id'],
        seller_quote=entry['text'], reply_kind=terms['kind'], source_created_at=created_at or now())
    value.pop('task_id', None)
    value.pop('text', None)
    amount = terms['amount_minor']
    if terms['kind'] == 'FIRM_PRICE':
        value.update(status='FIRM_PRICE', reason='seller_price_is_final', quoted_item_minor=amount, price_uncertain=terms.get('price_uncertain', False))
    elif terms['kind'] == 'ACCEPTED':
        if amount is not None and amount != value['proposed_item_minor'] or amount is None and value.get('sent_count', 0) > 1:
            value.update(status='NEEDS_REVIEW', reason='acceptance_price_does_not_match_offer')
        else:
            value.update(status='AGREED', reason='seller_accepted_offer', quoted_item_minor=value['proposed_item_minor'])
    elif terms['kind'] == 'DECLINED':
        value.update(status='DECLINED', reason='seller_declined_offer')
    elif amount <= value['max_item_minor']:
        value.update(status='PRICE_ACCEPTABLE', reason='seller_price_within_buyer_limit', quoted_item_minor=amount)
    elif value['sent_count'] >= value['max_rounds'] or value['proposed_item_minor'] >= value['max_item_minor']:
        value.update(status='EXHAUSTED', reason='buyer_price_or_round_limit_reached', quoted_item_minor=amount)
    else:
        next_amount = min(value['max_item_minor'], (value['proposed_item_minor'] + amount + 1) // 2)
        propose(value, next_amount)
    candidate['negotiation'] = value
    return terms


def price_only(entry, terms):
    if not terms or terms['kind'] == 'UNKNOWN':
        return False
    return not re.search(r'\b(?:battery|health|capacity|storage|unlocked|locked|screen|scratch|crack|shutter|serial|photo|picture|shipping|delivery|tax|condition|warranty|return|refund|broken|defect)\b|电池|容量|存储|解锁|屏幕|划痕|裂|快门|序列|照片|运费|税|保修|退货|损坏', entry['text'], re.I)


def closes_price(record):
    value = record.get('seller_negotiation') or {}
    return value.get('status') in FINAL or expired(value)


def blocks_message(goal, candidate, text):
    value = candidate.get('negotiation') or {}
    return current(goal, candidate) and (value.get('status') in FINAL or expired(value)) and bool(PRICE_REQUEST.search(text))


def quote_binding(candidate):
    value = candidate.get('negotiation') or {}
    return digest([value.get(key) for key in ('scope', 'source_id', 'quoted_item_minor', 'max_item_minor')])


def over_limit(candidate):
    value = candidate.get('negotiation') or {}
    price = value.get('quoted_item_minor')
    if price is None:
        price = ((candidate.get('snapshot') or {}).get('item', {}).get('listing_facts', {}).get('item_price') or {}).get('amount_minor')
    return value.get('max_item_minor') is not None and price is not None and price > value['max_item_minor']


def price_pending(goal, candidate):
    if not current(goal, candidate):
        return False
    value = candidate['negotiation']
    if value.get('price_uncertain'):
        return True
    if value['status'] in ACTIVE or value['status'] in ('DECLINED', 'EXHAUSTED'):
        return True
    quote = value.get('quoted_item_minor')
    listed = ((candidate.get('snapshot') or {}).get('item', {}).get('listing_facts', {}).get('item_price') or {}).get('amount_minor')
    if value['status'] in FINAL and over_limit(candidate):
        return True
    if value['status'] in ('AGREED', 'PRICE_ACCEPTABLE', 'FIRM_PRICE') and quote is not None and listed != quote:
        from .goal_checkout import checked_quote
        return not (goal['budget_scope'] == 'all_in' and checked_quote(goal, candidate))
    return False


def summary(service, goal, candidate):
    value = copy.deepcopy(candidate.get('negotiation') or {})
    if not value:
        return None
    fresh = current(goal, candidate)
    if expired(value):
        value.update(status='EXPIRED', reason='seller_reply_deadline_reached')
    value['scope_current'] = fresh
    value['pending_task'] = draft(value) if fresh else None
    if not fresh:
        value.update(buyer_action='REVIEW_LISTING', advice='The listing or purchase conditions changed. Review the current facts before negotiating again.')
    elif value['status'] in ACTIVE:
        value.update(buyer_action='WAIT', advice='Review the next price proposal.' if value['status'] == 'DRAFT_READY' else 'Waiting for the seller. No automatic follow-up is sent.')
    elif value.get('price_uncertain'):
        value.update(buyer_action='VERIFY_PRICE', advice='The seller has ended price negotiations. Verify the exact current USD price before deciding whether to buy.')
    elif value['status'] in ('DECLINED', 'EXHAUSTED', 'EXPIRED') or over_limit(candidate):
        value.update(buyer_action='COMPARE_ALTERNATIVES', advice='Price discussions have ended. Compare other candidates or review the current listed price.')
    elif price_pending(goal, candidate):
        value.update(buyer_action='VERIFY_PRICE', advice='Check that the seller’s quoted price is available on this exact listing or checkout page before buying.')
    elif service.worker.eligible(goal, candidate):
        value.update(buyer_action='BUY_RECOMMENDED', advice='This candidate meets your reviewed conditions. Review the listing and decide whether to buy; no further seller reply is needed.')
    else:
        from .goal_review import exclusion
        excluded = exclusion(goal, candidate)
        value.update(buyer_action='COMPARE_ALTERNATIVES' if excluded else 'COMPLETE_CHECKS',
            advice=excluded or 'Price discussions have ended. Complete only the remaining purchase checks; no further price requests are needed.')
    return value


class GoalNegotiations:
    def __init__(self, service):
        self.service, self.repo = service, service.repo
        from .goal_messages import initialize
        with self.repo.store.connect() as db:
            initialize(db)

    def change(self, owner, identity, candidate_id, payload):
        from contracts.purchase_goals import GoalNegotiationInput
        data = GoalNegotiationInput.model_validate(payload).model_dump()
        def apply(db, goal):
            if goal['lifecycle'] != 'OPEN':
                raise Conflict('purchase_goal_closed')
            deadline = datetime.fromisoformat(goal['deadline_at'].replace('Z', '+00:00')).timestamp() if goal.get('deadline_at') else float('inf')
            if deadline <= time.time():
                raise Conflict('purchase_goal_deadline_reached')
            row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=? AND goal_id=?', (candidate_id, identity)).fetchone()
            if not row:
                raise KeyError('goal_candidate_not_found')
            candidate = json.loads(row[0])
            prior = candidate.get('negotiation') or {}
            if data['action'] == 'cancel':
                if not current(goal, candidate) or prior['status'] not in ACTIVE:
                    raise Conflict('no_active_negotiation')
                value = {**prior, 'status': 'CANCELLED', 'reason': 'buyer_ended_negotiation', 'updated_at': now()}
                value.pop('task_id', None)
                value.pop('text', None)
            else:
                if current(goal, candidate):
                    raise Conflict('price_discussion_already_started_or_closed')
                from .goal_review import policy_block
                if policy_block(goal, candidate):
                    raise Conflict('restore_rejected_option_before_negotiating')
                item = (candidate.get('snapshot') or {}).get('item') or {}
                facts = item.get('listing_facts') or {}
                price = facts.get('item_price') or {}
                try:
                    age = datetime.now(timezone.utc).timestamp() - datetime.fromisoformat(candidate['snapshot']['fetched_at'].replace('Z', '+00:00')).timestamp()
                except (KeyError, ValueError):
                    age = 3601
                if (candidate.get('status') == 'UNAVAILABLE' or item.get('unavailable_reason') or not item.get('seller')
                        or facts.get('sale_type') != 'fixed_price' or price.get('currency') != 'USD' or not 0 <= age <= 3600):
                    raise ValueError('negotiation_requires_fresh_available_usd_fixed_price_listing')
                if data['offer_item_minor'] >= price['amount_minor']:
                    raise ValueError('offer_must_be_below_listed_item_price')
                maximum = min(data['max_item_minor'], price['amount_minor'])
                from .goal_planner import price_ceiling
                ceiling = price_ceiling(goal.get('intent') or {'requirements': goal['requirements']})
                shipping = facts.get('shipping_price') or {}
                minimum = maximum + (shipping.get('amount_minor', 0) if shipping.get('currency') == 'USD' else 0)
                if ceiling is not None and minimum > round(ceiling * 100):
                    raise ValueError('offer_limit_exceeds_purchase_budget')
                if db.execute("SELECT 1 FROM purchase_goal_outbox WHERE goal_id=? AND candidate_id=? AND status IN ('DISPATCHING','UNKNOWN')", (identity, candidate_id)).fetchone():
                    raise Conflict('prior_send_outcome_unknown_do_not_resend')
                value = {'scope': scope(goal, candidate), 'event_id': data['event_id'], 'max_item_minor': maximum,
                    'max_rounds': data['max_rounds'], 'sent_count': 0, 'updated_at': now(),
                    'expires_at': min(deadline, time.time() + data['reply_hours'] * 3600)}
                propose(value, data['offer_item_minor'])
            candidate.update(negotiation=value, version=candidate['version'] + 1)
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate_id))
            self.service.worker.aggregate(db, goal)
        return self.repo.mutate(owner, identity, data['event_id'], data['expected_revision'], {**data, 'candidate_id': candidate_id}, apply)
