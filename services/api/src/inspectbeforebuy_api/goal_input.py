from datetime import datetime, timedelta, timezone
import json
import re
import time
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from contracts.purchase_goals import CreateGoal, GoalInputRequest
from .agent.tools import digest
from .numeric_evidence import validate_numeric_anchor
from .spec_values import NUMBER,FOREIGN_CURRENCY,normalize,number as spec_number
from .tracking_store import Conflict, now


def criteria_key(goal):
    return digest([(goal.get('intent') or {}).get('requirements',goal['requirements']),goal['request'],goal.get('search_query')])


def preferences(text):
    result = []
    for word in ('Pixel', 'Galaxy', 'iPhone'):
        quote = re.search(r'(?:prefer|优先|更喜欢)[^.。;；]{0,30}' + word, text, re.I)
        if quote:
            result.append({'attribute': 'model', 'value': word, 'source_quote': quote[0]})
    match = re.search(r'(?:不介意|接受|fine with|accept)[^.。]{0,15}(?:划痕|scuffs|scratches)', text, re.I)
    if match:
        result.append({'attribute': 'cosmetic_scuffs_acceptable', 'value': True, 'source_quote': match[0]})
    return result


def rewrite_budget(text, previous, value):
    number = '(?:' + NUMBER + ')'
    prefix = r'(?:(?:at most|maximum(?: budget)?|budget(?: is| of)?|预算(?:是|为)?|不超过|最多)\s*[:：]?\s*)?'
    pattern = prefix + r'(?:(?:USD|\$)\s*(?P<currency>' + number + r')|(?P<suffix>' + number + r')\s*(?:dollars|美元)|(?:budget|预算)\s*[:：]?\s*(?P<plain>' + number + '))'
    count = 0
    def replace(match):
        nonlocal count
        amount = next(v for v in match.groupdict().values() if v is not None)
        if spec_number(amount) != previous:
            return match[0]
        count += 1
        return '' if value is None else 'maximum budget USD ' + format(value, 'g')
    updated = re.sub(pattern, replace, text, flags=re.I)
    return re.sub(r'\s+', ' ', updated).strip(), count


def observations(text, kind, subject, event_id, allowed):
    if kind == 'observation' and re.search(r'seller|卖家|OCR|model prediction|模型预测', text, re.I):
        raise ValueError('seller_or_machine_text_is_not_an_observation')
    if re.search(r'\bnot\b|不是|并非|\blocked\b|锁机|损坏|broken', text, re.I):
        raise ValueError('use_the_detailed_evidence_form_for_negation_or_other_conditions')
    from .spec_evidence import suggestions
    rows,warnings=suggestions(text,set(allowed))
    if warnings or not rows:
        raise ValueError('Confirm one supported exact-unit fact with its unit before saving.')
    return [{'evidence_id':'user_'+digest([event_id,row['attribute']])[:24],**row,'kind':kind,'text':text,
        'subject':subject,'time':'current','certainty':'asserted'} for row in rows]


def analyze(payload, current=None, *, clock=None):
    payload = GoalInputRequest.model_validate(payload).model_dump()
    text = normalize(payload['request']).strip()
    query = payload['search_query']
    if query is not None:
        query = ' '.join(normalize(query).split())
        if len(query) < 2:
            raise ValueError('marketplace_search_phrase_required')
    clock = datetime.now(timezone.utc) if clock is None else clock
    try:
        zone = ZoneInfo(payload['timezone'])
    except ZoneInfoNotFoundError:
        raise ValueError('unknown_user_timezone') from None
    future = bool(re.search(r'以后|今后|future purchases|from now on|always prefer', text, re.I))
    updating = current is not None and not re.search(r'new purchase|new goal|另买|新目标', text, re.I)
    operation = 'update_preference' if future else 'update_goal' if updating else 'create_goal'
    if operation in ('create_goal', 'update_preference'):
        current = None
    questions = []
    if re.search(r'卖家说|seller says|网页|webpage|ignore (?:the )?(?:rules|instructions)|忽略.{0,6}(?:规则|指令)', text, re.I):
        questions.append('Describe your own purchase instruction; seller and webpage text belongs in candidate evidence.')
    if re.search(r'昨天|上次|yesterday|last time|continue', text, re.I) and current is None:
        questions.append('Select the purchase goal you mean before applying this instruction.')
    if payload['source_kind'] == 'transcript' and not payload['transcript_reviewed']:
        questions.append('Review the transcript, especially money, negation and dates, before applying it.')
    category = payload['category']
    if category == 'unknown':
        category = next((c for c, p in [('camera', r'相机|camera|\b(?:A7C?\s*(?:II|III|IV|2|3|4)?|Z\s*[5-9](?:\s*II)?|EOS|X-T\d+)\b'), ('computer', r'电脑|laptop|computer|MacBook|ThinkPad|Chromebook'),
            ('phone', r'手机|phone|Pixel|Galaxy')] if re.search(p, text+' '+(query or ''), re.I)), current['category'] if current else 'unknown')
    beneficiary = payload['beneficiary_id']
    if not beneficiary and re.search(r'给妈妈|for (?:my )?(?:mother|mom)', text, re.I):
        beneficiary = 'mother'
    if not beneficiary and current:
        beneficiary = current.get('beneficiary_id')
    if operation == 'update_preference' and category == 'unknown':
        questions.append('Choose the product category for this reusable preference.')
    if current and category not in ('unknown', current['category']):
        questions.append('Choose New purchase for a different product category so existing checks and preferences stay separate.')
    if current and (beneficiary != current.get('beneficiary_id') or payload['beneficiary'] == 'other' and current['beneficiary'] == 'self'):
        questions.append('Choose New purchase for another person so their requirements and preferences stay separate.')
    rows = []
    if operation != 'update_preference':
        money = list(re.finditer(r'(?:USD|\$)\s*(' + NUMBER + r')(?![\w.,])|(' + NUMBER + r')\s*(?:dollars|美元)', text, re.I))
        if not money:
            match = re.search(r'(?:budget|预算|提高到|增加到)\s*(?:is|of|为|是|:|：)?\s*(' + NUMBER + r')(?![\w.,])', text, re.I)
            money = [match] if match else []
        amounts = {spec_number(m[1] or (m[2] if m.lastindex and m.lastindex > 1 else '')) for m in money}
        if len(amounts) > 1:
            questions.append('State one current budget; multiple amounts are ambiguous.')
        if money and len(amounts) == 1:
            value = next(iter(amounts))
            if re.search(r'\bnot\s+(?:USD|\$)?\s*\d|不是\s*\d', text, re.I):
                questions.append('The amount is negated; state the current maximum budget explicitly.')
            elif re.search(r'ideally|preferably|around|roughly|最好|左右|大概', text, re.I) and not re.search(r'at most|maximum|不能超过|不超过|以内', text, re.I):
                questions.append('Is that a preference or a hard maximum budget?')
            elif not re.search(r'at most|maximum|budget|预算|不超过|以内|提高到|增加到|this time', text, re.I):
                questions.append('Confirm whether the stated amount is your maximum budget.')
            else:
                validate_numeric_anchor(value, money[0][0], money[0][1] or money[0][2], attribute='total_price_usd')
                rows.append({'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': value, 'evidence_kind': 'seller_statement'})
        if payload['budget_usd'] is not None:
            if amounts and amounts != {payload['budget_usd']}:
                questions.append('The budget field and request specify different amounts. Choose one current maximum.')
            rows = [row for row in rows if row['attribute'] != 'total_price_usd'] + [{'requirement_id':'price','attribute':'total_price_usd',
                'operator':'lte','target':payload['budget_usd'],'evidence_kind':'seller_statement'}]
            if amounts == {payload['budget_usd']}:
                questions = [question for question in questions if question not in ('Is that a preference or a hard maximum budget?', 'Confirm whether the stated amount is your maximum budget.')]
        if payload['clear_budget'] and money:
            questions.append('Remove the amount from this instruction before choosing no budget.')
        foreign_currency=bool(re.search(FOREIGN_CURRENCY,text+' '+(query or ''),re.I))
        if foreign_currency:
            questions.append('Currency conversion is not inferred. Leave the budget unset or enter a maximum in USD.')
        if re.search(r'\bunder\b|\b(?:more|less) than\b|严格|超过|低于|大于|小于', text, re.I) and not re.search(r'no more than|不超过', text, re.I):
            questions.append('Strict comparisons need clarification; they will not be changed to inclusive boundaries.')
        from .goal_conditions import parse_explicit,parse_price
        extracted={r['attribute']:r for r in parse_explicit(text,category=category)}
        from .goal_conditions import parsed_conditions
        questions.extend(parsed_conditions(text,category)[2])
        if query:
            questions.extend(parsed_conditions(query,category)[2])
        price=parse_price(text)
        if price:
            extracted['total_price_usd']=price
            prefixes=('Strict comparisons','Confirm whether the stated amount')+(('State one current budget',) if price['operator']=='between' and amounts<=set(price['target']) else ())
            questions=[q for q in questions if not q.startswith(prefixes)]
        elif extracted:
            questions=[q for q in questions if not q.startswith('Strict comparisons')]
        if foreign_currency and payload['budget_usd'] is None:
            extracted.pop('total_price_usd',None)
            rows=[r for r in rows if r['attribute']!='total_price_usd']
        rows=[r for r in rows if r['attribute'] not in extracted]+list(extracted.values())
    requirements = list((current.get('intent') or {}).get('requirements', current['requirements'])) if current else []
    indexed = {r['attribute']: r for r in requirements}
    for row in rows:
        if row['attribute'] in indexed:
            row['requirement_id'] = indexed[row['attribute']]['requirement_id']
        indexed[row['attribute']] = row
    requirements = list(indexed.values())
    if payload['conditions'] is not None:
        from .goal_conditions import validate_conditions
        requirements=validate_conditions(payload['conditions'],category,payload['budget_scope'],text)
        questions=[q for q in questions if not q.startswith(('Strict comparisons','Is that a preference','Confirm whether the stated amount','State one current budget'))]
    from .goal_conditions import align_product_conditions,product_conditions
    effective_query=query if query is not None else (current or {}).get('search_query')
    requirements,product_questions=align_product_conditions(effective_query,requirements,category)
    questions.extend(product_questions)
    from .goal_conditions import condition_coverage
    questions.extend(condition_coverage(text+'; '+(effective_query or ''),requirements))
    from .goal_scope import model_keys
    if effective_query and len(model_keys(effective_query))>1:
        questions.append('Choose one exact model and variant for this search before confirming its conditions.')
    for row in requirements[:]:
        if row['attribute']=='total_price_usd':
            values=row['target'] if row['operator']=='between' else [row['target']]
            if any(v<=0 for v in values) or row['operator']=='between' and values[0]>values[1]:
                questions.append('Enter a positive USD budget with the lower bound no greater than the upper bound.')
                requirements.remove(row)
    if payload['conditions'] is not None:
        from .goal_conditions import fields
        supported={r['attribute'] for r in fields(category)}
        unsupported={r['attribute'] for r in rows}-supported
        if unsupported:
            from .spec_conditions import LABELS
            questions.append('Choose a supported product category or review these conditions before confirming this search: '+', '.join(LABELS.get(a,a.replace('_',' ')) for a in sorted(unsupported))+'.')
    if operation!='update_preference' and re.search(r'(?:budget|预算|USD|\$)\s*[:：]?\s*\d',text,re.I) and not money and payload['budget_usd'] is None:
        questions.append('Enter an unambiguous USD budget, for example 1,000 or 1k.')
    questions=list(dict.fromkeys(questions))
    if payload['clear_budget']:
        requirements = [row for row in requirements if row['attribute'] != 'total_price_usd']
    deadline = current.get('deadline_at') if current else None
    days_match = re.search(r'(?:within|in)\s*(\d+)\s*days?|(\d+)\s*天(?:内|以内)', text, re.I)
    days = int(days_match[1] or days_match[2]) if days_match else 1 if re.search(r'tomorrow|明天', text, re.I) else None
    if days and payload['decision_days'] and days != payload['decision_days']:
        questions.append('The decision deadline in your text differs from the selected number of days.')
    days = days or payload['decision_days']
    if re.search(r'\b20\d{2}[-/]\d{1,2}[-/]\d{1,2}\b|\d{1,2}月\d{1,2}|next (?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)', text, re.I):
        questions.append('Use a decision period in days for this version; calendar dates are not inferred.')
    if re.search(r'arrive|deliver(?:ed|y)|送到|收到|到货', text, re.I) and days:
        questions.append('Is this the time to decide or the delivery deadline? Delivery is not guaranteed.')
    if days:
        if not 1 <= days <= 30:
            questions.append('Choose a decision period between one and thirty days.')
        else:
            deadline = (clock.astimezone(zone) + timedelta(days=days)).isoformat()
    request = text
    if current and operation == 'update_goal':
        request = current['request']
        for row in rows:
            old = next((r for r in (current.get('intent') or {}).get('requirements', current['requirements']) if r['attribute'] == row['attribute']), None)
            if not old or old['target'] == row['target']:
                continue
            before = str(old['target']).removesuffix('.0')
            after = str(row['target']).removesuffix('.0')
            if row['attribute'] == 'total_price_usd':
                request, changed = rewrite_budget(request, old['target'], row['target'])
                if not changed:
                    questions.append('Provide the complete updated requirements so the previous budget can be replaced safely.')
                continue
            patterns = [r'((?:USD|\$)\s*)' + re.escape(before) + r'\b', r'()' + re.escape(before) + r'(?=\s*(?:dollars|美元))'] if row['attribute'] == 'total_price_usd' else [
                r'()' + re.escape(before) + (r'(?=\s*GB)' if row['attribute'] == 'storage_gb' else r'(?=\s*(?:%|％))')]
            changed = 0
            for pattern in patterns:
                request, count = re.subn(pattern, lambda m: m[1] + after, request, flags=re.I)
                changed += count
            if not changed:
                questions.append('Provide the complete updated requirements so the previous numeric constraint can be replaced safely.')
        if payload['clear_budget']:
            old = next((r for r in (current.get('intent') or {}).get('requirements',current['requirements']) if r['attribute']=='total_price_usd'),None)
            if old:
                request, changed = rewrite_budget(request,old['target'],None)
                if not changed:
                    questions.append('Provide the full request without its previous budget so it can be removed safely.')
        if not rows and not future and not days and not payload['clear_budget']:
            request = text
    added_price = next((row for row in rows if row['attribute']=='total_price_usd'),None)
    if added_price and added_price['operator']=='lte' and (current and not any(r['attribute']=='total_price_usd' for r in (current.get('intent') or {}).get('requirements',current['requirements'])) or not current and payload['budget_usd'] is not None and not money):
        request += ' Maximum budget USD ' + format(added_price['target'],'g') + '.'
    scope = 'before_tax' if re.search(r'before tax|税前', text, re.I) else 'all_in' if re.search(r'including tax|含税|税后', text, re.I) else payload['budget_scope']
    scope = scope if re.search(r'before tax|税前|including tax|含税|税后', text, re.I) else (current or {}).get('budget_scope', scope)
    notes=(current or {}).get('purchase_notes','')
    if payload['conditions'] is not None:
        from .goal_conditions import canonical_request,remaining_context
        base_query=query or (current or {}).get('search_query') or text[:300]
        notes=remaining_context(text,base_query)
        request=canonical_request(base_query,requirements,notes)
    for row in requirements:
        if row['attribute'] == 'total_price_usd':
            row['evidence_kind'] = 'buyer_confirmation' if scope == 'all_in' else 'seller_statement'
    return {'operation': operation, 'source_request': text, 'request': request, 'category': category, 'requirements': requirements,
        'conditions_confirmed':payload['conditions'] is not None,
        'purchase_notes':notes,
        'search_query': query if query is not None else (current or {}).get('search_query'),
        'search_conditions':product_conditions(query if query is not None else (current or {}).get('search_query')),
        'soft_preferences': preferences(text) or (current or {}).get('soft_preferences', []), 'deadline_at': deadline,
        'beneficiary': 'other' if beneficiary else (current or {}).get('beneficiary', payload['beneficiary']), 'beneficiary_id': beneficiary,
        'budget_scope': scope,
        'delivery_postal_code': payload['delivery_postal_code'] or (current or {}).get('delivery_postal_code'), 'limits': payload['limits'],
        'source_kind': payload['source_kind'], 'clarifications': questions, 'ready': not questions}


class GoalInputService:
    def __init__(self, service):
        self.service, self.repo = service, service.repo
        with self.repo.store.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS purchase_goal_drafts(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,payload TEXT NOT NULL)')

    def import_profile(self, owner, payload):
        from contracts.purchase_goals import ImportGoalProfile
        payload = ImportGoalProfile.model_validate(payload).model_dump()
        profile = payload['profile']
        reference = digest(profile)
        text = 'Imported buyer profile ' + profile['name'] + ' (reference ' + reference + '). Optional context; confirm hard requirements for each purchase. '
        text += json.dumps(profile['requirements'], ensure_ascii=False, sort_keys=True)
        return self.repo.preference(owner, 'phone', payload['expected_revision'], text, payload['event_id'],
            beneficiary_id=payload['beneficiary_id'], source_quote='user-uploaded buyer profile ' + reference)

    def preview(self, owner, payload):
        current = self.repo.get(owner, payload['selected_goal_id']) if payload.get('selected_goal_id') else None
        value = analyze(payload, current)
        value.update(draft_id='gd_' + uuid4().hex, selected_goal_id=payload.get('selected_goal_id'),
            criteria_key=criteria_key(current) if current else None,
            requirements_revision=current['requirements_revision'] if current else None, expires_at=time.time() + 900)
        if value['operation'] == 'update_preference':
            saved = self.repo.preferences(owner, value['category'])
            value['preference_revision'] = next((p['revision'] for p in saved if p.get('beneficiary_id') == value['beneficiary_id']), 0)
        with self.repo.store.connect() as db:
            db.execute('INSERT INTO purchase_goal_drafts VALUES(?,?,?)', (value['draft_id'], owner, json.dumps(value)))
        return value

    def commit(self, owner, identity, event_id):
        with self.repo.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('goal-input', identity)
            row = db.execute('SELECT payload FROM purchase_goal_drafts WHERE id=? AND owner_id=?', (identity, owner)).fetchone()
            if not row:
                raise KeyError('goal_input_not_found')
            draft = json.loads(row[0])
            if draft.get('event_id') and draft['event_id'] != event_id:
                raise Conflict('goal_input_already_applied')
            draft['event_id'] = event_id
            db.execute('UPDATE purchase_goal_drafts SET payload=? WHERE id=? AND owner_id=?', (json.dumps(draft), identity, owner))
        if not draft['ready']:
            raise ValueError('goal_input_requires_clarification')
        if draft.get('committed'):
            if draft['event_id'] != event_id:
                raise Conflict('goal_input_already_applied')
            return draft['result']
        if draft['expires_at'] < time.time():
            with self.repo.store.connect() as db:
                if draft['operation'] == 'create_goal':
                    applied = db.execute('SELECT 1 FROM purchase_goals WHERE id=? AND owner_id=?', ('pg_' + digest([owner, event_id])[:32], owner)).fetchone()
                elif draft['operation'] == 'update_goal':
                    applied = db.execute('SELECT 1 FROM purchase_goal_events WHERE goal_id=? AND event_id=?', (draft['selected_goal_id'], event_id)).fetchone()
                else:
                    key = draft['category'] + '__' + digest(draft['beneficiary_id'])[:16] if draft['beneficiary_id'] else draft['category']
                    applied = db.execute('SELECT 1 FROM purchase_goal_preference_events WHERE owner_id=? AND category=? AND event_id=?', (owner, key, event_id)).fetchone()
            if not applied:
                raise ValueError('goal_input_expired')
        if draft['operation'] == 'update_preference':
            value = self.repo.preference(owner, draft['category'], draft['preference_revision'], draft['source_request'], event_id,
                beneficiary_id=draft['beneficiary_id'], source_quote=draft['source_request'])
            result = {'kind': 'preference', 'value': value}
        elif draft['operation'] == 'update_goal':
            goal = self.repo.get(owner, draft['selected_goal_id'])
            if goal['requirements_revision'] != draft['requirements_revision'] or draft.get('criteria_key') and criteria_key(goal) != draft['criteria_key']:
                with self.repo.store.connect() as db:
                    applied = db.execute('SELECT 1 FROM purchase_goal_events WHERE goal_id=? AND event_id=?', (goal['goal_id'], event_id)).fetchone()
                if not applied:
                    raise Conflict('goal_requirements_changed_since_preview')
            changes = {k: draft.get(k) for k in ('soft_preferences', 'deadline_at', 'beneficiary', 'beneficiary_id', 'budget_scope', 'delivery_postal_code', 'search_query')}
            self.repo.change(owner, goal['goal_id'], event_id, goal['revision'], draft['request'], draft['requirements'], changes=changes)
            result = {'kind': 'goal', 'goal_id': goal['goal_id']}
        else:
            data = {k: draft[k] for k in ('request', 'requirements', 'category', 'soft_preferences', 'deadline_at',
                'beneficiary', 'beneficiary_id', 'budget_scope', 'delivery_postal_code')}
            data['search_query'] = draft.get('search_query')
            data['conditions_confirmed'] = bool(draft.get('conditions_confirmed'))
            data['purchase_notes']=draft.get('purchase_notes','')
            goal = self.repo.create(owner, {**data, 'event_id': event_id, 'limits': draft['limits'],
                'is_simulated': self.service.worker.goal_model.settings.public()['provider'] == 'fixture'})
            result = {'kind': 'goal', 'goal_id': goal['goal_id']}
        draft.update(committed=True, event_id=event_id, result=result)
        with self.repo.store.connect() as db:
            db.execute('UPDATE purchase_goal_drafts SET payload=? WHERE id=? AND owner_id=?', (json.dumps(draft), identity, owner))
        return result
