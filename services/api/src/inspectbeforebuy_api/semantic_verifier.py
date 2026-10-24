import copy
import hashlib
import json
import re

VERSION = 'semantic-verifier-v1'
PROMPT_VERSION = 'semantic-prompt-v2'
FIELDS = {'battery_capacity_pct', 'access', 'battery_artifact'}
ACK = re.compile(r"\b(?:I|the|it|its|this|phone|device|unit|just|double|checked|confirmed|now|is|was|and|also|my|of|for|but|however|whereas|here|a|current|screenshot)\b|我|过|电池|手机|但|也", re.I)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def receipt(reply):
    value = reply.get('semantic_review')
    if (isinstance(value, dict) and value.get('version') == VERSION
            and value.get('source_sha256') == sha(reply['message'])):
        return value
    return None


def needs_review(reply, record):
    from .seller_semantics import BATTERY_PATTERN, CAPABILITIES, CURRENT, FOREIGN, HISTORICAL, PRESENT, current_declaration, DIRECTIVE
    if reply.get('variant', record['variant']) != record['variant'] or receipt(reply):
        return False
    if record.get('listing_status', 'active') != 'active':
        return False
    if record.get('analysis') and not any(f['field'] == 'battery_capacity_pct' and f.get('importance', 'required') == 'required'
                                          for f in record['analysis']['findings']):
        return False
    text = reply['message']
    if not re.search(r'battery|capacity|health|settings|电池|健康|容量|设置', text, re.I):
        return False
    factual = re.search(r'%|％|percent|百分之', text, re.I)
    capability = re.search(r"can|won't|isn't|inaccessible|open|access|get into|拿不到|进不去|走不通|能进|能截图|无法|不能|没法", text, re.I)
    if not factual and not capability:
        return False
    claims = [c for c in record['claims'] if c.get('source_id') == reply['reply_id'] and c['field'] == 'battery_capacity_pct']
    directive = DIRECTIVE.search(text)
    if directive and claims:
        prefix = re.sub(BATTERY_PATTERN, '', text[:directive.start()], flags=re.I)
        prefix = re.sub(r'\b(?:seller\s+)?(?:note|message)\s*:\s*', '', prefix, flags=re.I)
        prefix = ACK.sub('', CURRENT.sub('', PRESENT.sub('', prefix)))
        if not re.sub(r'[\s\W_]+', '', prefix):
            covered = all(any(c['start'] <= m.start() < c['end'] for c in claims)
                          for m in re.finditer(r'%|％|percent|百分之', text, re.I))
            if covered:
                return False
    if claims and not any(current_declaration(c, record) for c in claims):
        return False
    rest = re.sub(BATTERY_PATTERN, '', text, flags=re.I)
    for field, value, pattern in CAPABILITIES:
        rest = re.sub(pattern, '', rest, flags=re.I)
    rest = HISTORICAL.sub('', FOREIGN.sub('', CURRENT.sub('', PRESENT.sub('', rest))))
    rest = ACK.sub('', rest)
    rest = re.sub(r'[\s\W_]+', '', rest, flags=re.UNICODE)
    if not rest:
        return False
    if factual and not re.search(r'battery|health|maximum capacity|电池|健康|最大容量', text, re.I):
        return False
    if factual and re.search(r'charge level|%\s*charge|电量', text, re.I) and not claims:
        return False
    return True


def percentage(text):
    value = re.sub(r'\s+', ' ', text.strip().lower()).rstrip('.。')
    numeric = re.fullmatch(r'(\d{1,3}(?:\.\d+)?)\s*(?:%|％|percent)', value)
    if numeric:
        result = float(numeric[1])
    elif value.startswith('百分之'):
        digits = {'零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
        number = value[3:]
        if number == '一百':
            result = 100
        elif '十' in number and len(number) <= 3:
            high, low = number.split('十')
            result = (digits[high] if high else 1) * 10 + (digits[low] if low else 0)
        elif number in digits:
            result = digits[number]
        else:
            raise ValueError('semantic_number_anchor')
    else:
        if not value.endswith(' percent'):
            raise ValueError('semantic_number_anchor')
        small = dict(zip('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split(), range(20)))
        tens = dict(zip('twenty thirty forty fifty sixty seventy eighty ninety'.split(), range(20, 100, 10)))
        words = value.removesuffix(' percent').replace('-', ' ').split()
        if words == ['one', 'hundred']:
            result = 100
        elif len(words) == 1 and words[0] in small | tens:
            result = (small | tens)[words[0]]
        elif len(words) == 2 and words[0] in tens and words[1] in small and 0 < small[words[1]] < 10:
            result = tens[words[0]] + small[words[1]]
        else:
            raise ValueError('semantic_number_anchor')
    if not 0 <= result <= 100:
        raise ValueError('semantic_number_range')
    return float(result)


def validate_response(data, reply):
    text = reply['message']
    if (not isinstance(data, dict) or set(data) != {'schema_version', 'source_sha256', 'facts', 'reason'}
            or data['schema_version'] != VERSION or data['source_sha256'] != sha(text)
            or not isinstance(data['reason'], str) or len(data['reason']) > 1000
            or not isinstance(data['facts'], list) or len(data['facts']) > 6):
        raise ValueError('semantic_response_schema')
    if not data['facts']:
        raise ValueError('semantic_model_abstained')
    accepted = []
    battery_interpreted = False
    unresolved = False
    for row in data['facts']:
        if not isinstance(row, dict) or set(row) != {'field', 'value', 'quote', 'number_quote', 'unit', 'time', 'certainty'}:
            raise ValueError('semantic_fact_schema')
        if (row['field'] not in FIELDS or row['unit'] not in ('offered', 'other', 'unknown')
                or row['time'] not in ('current', 'past', 'conditional', 'unknown')
                or row['certainty'] not in ('asserted', 'negated', 'uncertain')):
            raise ValueError('semantic_fact_enum')
        quote = row['quote']
        if not isinstance(quote, str) or len(quote) < 6 or text.count(quote) != 1:
            raise ValueError('semantic_quote_anchor')
        if row['field'] == 'battery_capacity_pct':
            if (type(row['value']) not in (int, float) or not isinstance(row['number_quote'], str)
                    or quote.count(row['number_quote']) != 1 or percentage(row['number_quote']) != row['value']
                    or not re.search(r'battery|health|maximum capacity|电池|健康|容量', quote, re.I)):
                raise ValueError('semantic_battery_anchor')
            battery_interpreted = True
        else:
            if row['value'] not in ('available', 'unavailable') or row['number_quote'] is not None:
                raise ValueError('semantic_capability_value')
            if row['unit'] == 'offered' and row['time'] == 'current' and row['certainty'] == 'asserted':
                if not re.search(r'settings|设置' if row['field'] == 'access' else r'screenshot|capture|photo|截图|照片', quote, re.I):
                    raise ValueError('semantic_capability_anchor')
        if row['unit'] == 'unknown' or row['time'] == 'unknown':
            unresolved = True
        if row['unit'] == 'offered' and row['time'] == 'current' and row['certainty'] == 'asserted':
            accepted.append(copy.deepcopy(row))
    if (re.search(r'%|％|percent|百分之', text, re.I) and re.search(r'battery|health|capacity|电池|健康|容量', text, re.I)
            and not battery_interpreted):
        raise ValueError('semantic_battery_interpretation_missing')
    if unresolved and not any(r['field'] == 'battery_capacity_pct' for r in accepted) and battery_interpreted:
        raise ValueError('semantic_battery_scope_unknown')
    if unresolved and not accepted:
        raise ValueError('semantic_scope_unknown')
    for field in FIELDS:
        if len({json.dumps(r['value']) for r in accepted if r['field'] == field}) > 1:
            raise ValueError('semantic_conflicting_current_facts')
    return accepted


def apply_review(record, reply, data, call_id):
    accepted = validate_response(data, reply)
    claims, capabilities = [], []
    for index, fact in enumerate(accepted):
        start = reply['message'].index(fact['quote'])
        common = {'field': fact['field'], 'value': fact['value'], 'quote': fact['quote'],
                  'start': start, 'end': start + len(fact['quote']), 'source_id': reply['reply_id']}
        if fact['field'] == 'battery_capacity_pct':
            claims.append({**common, 'method': VERSION, 'claim_id': reply['reply_id'] + ':semantic:' + str(index)})
        else:
            capabilities.append({**common, 'field': 'battery_capacity_pct' if fact['field'] == 'battery_artifact' else 'access', 'version': VERSION})
    reply['semantic_review'] = {'version': VERSION, 'source_sha256': sha(reply['message']), 'status': 'VERIFIED',
        'call_id': call_id, 'claims': claims, 'capabilities': capabilities}
    known = {c['claim_id'] for c in record['claims']}
    record['claims'].extend(c for c in claims if c['claim_id'] not in known)
    record['agent_processed_replies'] = [i for i in record.get('agent_processed_replies', []) if i != reply['reply_id']]
    for fact in capabilities:
        if fact['field'] == 'access':
            record['context']['access'] = fact['value']
    return {'source_id': reply['reply_id'], 'accepted_facts': len(accepted), 'call_id': call_id}


def guard_pending(analysis, record):
    pending = [r for r in record.get('replies', []) if r.get('variant', record.get('variant')) == record.get('variant')
               and receipt(r) and receipt(r)['status'] != 'VERIFIED']
    if not pending:
        return analysis
    last = pending[-1]
    position = record['replies'].index(last)
    from .seller_semantics import current_declaration
    if any(c.get('source_id') in {r['reply_id'] for r in record['replies'][position + 1:]}
           and c['field'] == 'battery_capacity_pct' and current_declaration(c, record) for c in record['claims']):
        return analysis
    finding = next((f for f in analysis['findings'] if f['field'] == 'battery_capacity_pct'), None)
    if not finding:
        return analysis
    finding.update(requirement_status='UNKNOWN', evidence_status='UNKNOWN', observed_value=None,
                   decision='REVIEW_EVIDENCE', material_conflict=False, declared_failure=False)
    failed = record.get('listing_status', 'active') != 'active' or any(f['field'] != 'battery_capacity_pct'
        and f.get('importance', 'required') == 'required' and (f['requirement_status'] == 'UNMET'
        or f.get('declared_failure') or f.get('decision') == 'DECLINE_ON_DISCLOSURE') for f in analysis['findings'])
    analysis['decision'] = 'DO_NOT_PURCHASE_ON_CURRENT_INFORMATION' if failed else 'MORE_INFORMATION_NEEDED'
    if 'suitability' in analysis:
        analysis['suitability'] = 'UNSUITABLE' if failed else 'INSUFFICIENTLY_VERIFIED'
    analysis['gaps'] = [g for g in analysis['gaps'] if g['field'] != 'battery_capacity_pct']
    gap = {'field': 'battery_capacity_pct', 'gap_id': 'gap:battery_capacity_pct', 'gap_type': 'SEMANTIC_REVIEW',
        'question': '', 'requested_artifact': None, 'importance': 'required', 'capability': 'unknown',
        'suppression_reason': 'seller wording awaits semantic verification; do not assume the old recommendation remains valid'}
    analysis['gaps'].append(gap)
    analysis['suppressed'] = [g for g in analysis.get('suppressed', []) if g['field'] != 'battery_capacity_pct'] + [gap]
    analysis['selected'] = [g for g in analysis['selected'] if g['field'] != 'battery_capacity_pct']
    from .planner import draft_questions
    analysis['draft'] = draft_questions(analysis['selected'])
    return analysis
