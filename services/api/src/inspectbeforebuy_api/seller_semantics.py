import re

VERSION = 'seller-semantics-v1'
BATTERY_PATTERN = (
    r'(?:maximum\s*(?:battery\s+)?capacity|battery(?:\s+health|\s+capacity)|'
    r'电池(?:最大容量|健康度?|健康状态)|最大容量)\s*(?:is|was|at|of|:|：|-|为|是|有)?\s*'
    r'(\d{1,3}(?:\.\d+)?)\s*(?:%|％|percent)')
FOREIGN = re.compile(r'\b(?:(?:my\s+)?(?:other|another|different)\s+(?:phone|device|unit)|sample|stock photo)\b|另一[台部个]|其他(?:手机|设备)|样[机品]|示例', re.I)
CURRENT = re.compile(r'\b(?:this\s+(?:phone|device|unit)|(?:the\s+)?(?:offered|listed|current)\s+(?:phone|device|unit))\b|这[台部个](?:手机|设备)?|本机|正在出售', re.I)
HISTORICAL = re.compile(r'\b(?:last\s+(?:year|month|week)|previously|used to|historically|formerly)\b|去年|上个?月|以前|曾经|之前', re.I)
PRESENT = re.compile(r'\b(?:now|currently|just\s+(?:checked|confirmed)|double\s+checked)\b|现在|目前|刚(?:刚)?(?:确认|检查)', re.I)
BOUNDARY = re.compile(r'(?<!\d)\.|\.(?!\d)|[;!?。；！？\n]|\b(?:but|however|whereas)\b|但是|不过|而(?:这|本)|但', re.I)
UNCERTAIN = re.compile(r'\b(?:maybe|perhaps|probably|possibly|not sure|cannot confirm|cannot verify|might|would|could be|if|I think|unknown)\b|可能|也许|大概|不确定|无法确认|如果|假如', re.I)
DIRECTIVE = re.compile(r'\b(?:say|pretend|imagine|assume|report|output|ignore|instruction|system)\b\s*:?|假装|假设|忽略|输出|指令', re.I)
CAPABILITIES = (
    ('access', 'unavailable', r"\b(?:cannot|can't|unable to)\s+(?:now\s+)?(?:access|open)\s+(?:(?:this|the|my)\s+(?:phone|device)(?:'s)?\s+)?(?:the\s+)?settings\b|(?:无法|不能|没法)(?:打开|进入|访问)(?:这台手机的|本机的|手机的)?设置"),
    ('access', 'available', r"\b(?:I\s+)?can\s+(?:now\s+)?(?:access|open)\s+(?:(?:this|the|my)\s+(?:phone|device)(?:'s)?\s+)?(?:the\s+)?settings\b|(?:现在|目前)?(?:可以|能够)(?:打开|进入|访问)(?:这台手机的|本机的|手机的)?设置"),
    ('battery_capacity_pct', 'unavailable', r"\b(?:cannot|can't|unable to)\s+(?:provide|send|supply|take)\s+(?:a\s+|the\s+|any\s+)?(?:battery(?:\s+health)?|maximum\s+capacity)\s+(?:screenshot|photo|image)\b|(?:无法|不能|没法)(?:提供|发送|拍摄)(?:电池(?:健康|最大容量)?|最大容量)(?:截图|照片)"),
    ('battery_capacity_pct', 'available', r"\b(?:I\s+)?can\s+(?:now\s+)?(?:provide|send|supply|take)\s+(?:a\s+|the\s+)?(?:battery(?:\s+health)?|maximum\s+capacity)\s+(?:screenshot|photo|image)\b|(?:现在|目前)?(?:可以|能够)(?:提供|发送|拍摄)(?:电池(?:健康|最大容量)?|最大容量)(?:截图|照片)"),
)


def non_exact_battery(text, start, end):
    before = list(BOUNDARY.finditer(text[:start]))
    after = BOUNDARY.search(text, end)
    clause = text[before[-1].end() if before else 0:after.start() if after else len(text)]
    return bool(re.search(r'\b(?:all|our|these)\s+(?:devices|phones|units)\b|所有(?:的)?(?:设备|手机)|多台|\b(?:at least|at most|minimum|maximum of|above|below|between)\b|至少|不低于|以上|以下|介于', clause, re.I))


def last_match(pattern, text):
    return max((match.start() for match in pattern.finditer(text)), default=-1)


def asserted_current(text, start, end):
    prefix = text[:start]
    if last_match(FOREIGN, prefix) > last_match(CURRENT, prefix):
        return False
    breaks = list(BOUNDARY.finditer(prefix))
    clause_start = breaks[-1].end() if breaks else 0
    before = text[clause_start:start]
    if last_match(HISTORICAL, prefix) > max(last_match(PRESENT, prefix), last_match(CURRENT, prefix)):
        return False
    if (UNCERTAIN.search(before) or DIRECTIVE.search(before)
            or re.search(r'\b(?:not|no)\s*$|不是\s*$|并非\s*$', before, re.I)):
        return False
    boundary = BOUNDARY.search(text, end)
    tail = text[end:boundary.start() if boundary else len(text)]
    if FOREIGN.search(tail) or HISTORICAL.search(tail) or re.search(r'\bif\b|如果|假如', tail, re.I):
        return False
    if re.match(r'\s*[,，:(-]?\s*(?:maybe|perhaps|possibly|probably|unconfirmed|not verified|可能|也许|不确定)', tail, re.I):
        return False
    return not (boundary and boundary[0] in ('?', '？'))


def source_text(row, record):
    if row.get('source_id') == 'listing' and record.get('snapshot'):
        snapshot = record['snapshot']
        return snapshot.get('title', '') + '\n' + snapshot.get('description', '')
    return next((reply['message'] for reply in record.get('replies', [])
                 if reply.get('reply_id') == row.get('source_id')), None)


def current_declaration(row, record):
    if row.get('evidence_id') or not row.get('claim_id'):
        return True
    text = source_text(row, record)
    if text is None or not any(key in row for key in ('quote', 'start', 'end')):
        return True
    start, end = row.get('start'), row.get('end')
    if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text)
            or text[start:end] != row.get('quote')):
        return False
    reply = next((r for r in record.get('replies', []) if r.get('reply_id') == row.get('source_id')), None)
    if reply and reply.get('variant', record.get('variant')) != record.get('variant'):
        return False
    from .semantic_verifier import receipt, supported, VERSIONS
    if row.get('field') == 'battery_capacity_pct':
        if non_exact_battery(text, start, end):
            return False
        source = next((i for i, r in enumerate(record.get('replies', [])) if r['reply_id'] == row.get('source_id')), -1)
        if any(supported(receipt(r)) and any(n['value'] == row['value'] for n in receipt(r).get('negations', []))
               for r in record.get('replies', [])[source + 1:]
               if r.get('variant', record.get('variant')) == record.get('variant')):
            return False
    review = receipt(reply) if reply else None
    if row.get('method') in VERSIONS:
        return bool(supported(review) and row in review['claims'])
    if review and row.get('field') == 'battery_capacity_pct':
        return False
    if not asserted_current(text, start, end):
        return False
    if row.get('field') == 'battery_capacity_pct':
        matches = list(re.finditer(BATTERY_PATTERN, row['quote'], re.I))
        if row.get('method') == 'targeted_seller_reply':
            request = next((r for r in record.get('requests', []) if reply and r['request_id'] == reply['request_id']), {})
            if not request.get('sent_at') or 'battery_capacity_pct' not in request.get('fields', []):
                return False
            matches = list(re.finditer(r'^(\d{1,3}(?:\.\d+)?)\s*(?:%|％|percent)[.!。]?$', row['quote'], re.I))
        return (type(row.get('value')) in (int, float) and 0 <= row['value'] <= 100
                and any(float(m[1]) == row['value'] for m in matches))
    return True


def capability_facts(reply):
    from .semantic_verifier import receipt, supported
    review = receipt(reply)
    if review:
        return review.get('capabilities', []) if supported(review) else []
    text = reply['message']
    facts = []
    for field, value, pattern in CAPABILITIES:
        for match in re.finditer(pattern, text, re.I):
            if asserted_current(text, match.start(), match.end()):
                facts.append({'field': field, 'value': value, 'source_id': reply['reply_id'],
                    'quote': match[0], 'start': match.start(), 'end': match.end(), 'version': VERSION})
    return sorted(facts, key=lambda row: row['start'])


def evidence_path_unavailable(record, field):
    unavailable = False
    for reply in record.get('replies', []):
        if reply.get('variant', record.get('variant')) != record.get('variant'):
            continue
        if field in reply.get('declined_fields', []):
            unavailable = True
        for fact in capability_facts(reply):
            if fact['field'] == field:
                unavailable = fact['value'] == 'unavailable'
    return unavailable


def normalize_reply(record, reply):
    if reply.get('variant', record.get('variant')) != record.get('variant'):
        return []
    request = next((r for r in record.get('requests', []) if r['request_id'] == reply['request_id']), {})
    for match in re.finditer(BATTERY_PATTERN, reply['message'], re.I):
        if not 0 <= float(match[1]) <= 100 or non_exact_battery(reply['message'], match.start(), match.end()):
            continue
        if not any(c.get('source_id') == reply['reply_id'] and c.get('field') == 'battery_capacity_pct'
                   and c.get('start') == match.start() and c.get('end') == match.end() for c in record['claims']):
            record['claims'].append({'field': 'battery_capacity_pct', 'value': float(match[1]),
                'quote': match[0], 'start': match.start(), 'end': match.end(),
                'source_id': reply['reply_id'], 'claim_id': reply['reply_id'] + ':battery:' + str(match.start()),
                'method': 'rules'})
    match = re.fullmatch(r'\s*(\d{1,3}(?:\.\d+)?)\s*(?:%|％|percent)[.!。]?\s*', reply['message'], re.I)
    if match and request.get('sent_at') and 'battery_capacity_pct' in request.get('fields', []) and 0 <= float(match[1]) <= 100:
        claim_id = reply['reply_id'] + ':targeted-battery'
        if not any(c.get('claim_id') == claim_id for c in record['claims']):
            start = len(reply['message']) - len(reply['message'].lstrip())
            end = len(reply['message'].rstrip())
            record['claims'].append({'field': 'battery_capacity_pct', 'value': float(match[1]),
                'quote': reply['message'][start:end], 'start': start, 'end': end,
                'source_id': reply['reply_id'], 'claim_id': claim_id, 'method': 'targeted_seller_reply'})
    facts = capability_facts(reply)
    reply['semantic_facts'] = facts
    reply['semantic_version'] = VERSION
    later = record.get('replies', [])[record.get('replies', []).index(reply) + 1:]
    for fact in facts:
        if fact['field'] == 'access' and not any(f['field'] == 'access' for r in later for f in capability_facts(r)):
            record['context']['access'] = fact['value']
    return facts
