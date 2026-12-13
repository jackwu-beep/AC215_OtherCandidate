import json
import re
from copy import deepcopy
from functools import lru_cache

from contracts.conditions import matches, describe
from .agent.tools import digest


METADATA = {'model', 'storage_gb', 'memory_gb','video_memory_gb', 'lens_mount', 'cpu_model', 'condition','lens_included'}
VERSION = 'listing-assessment-v4'


def screen_claims(title, description):
    from .spec_context import clauses, fact_issue
    screen = r'(?:screen|display|front glass)'
    clear = (r'\bno\s+(?:visible\s+)?' + screen + r'\s+cracks?\b|'
        r'\bno\s+(?:visible\s+)?cracks?\s+(?:on|in|to)\s+(?:the\s+)?' + screen + r'\b|'
        r'\b' + screen + r'\s+(?:(?:is|has)\s+)?(?:no\s+(?:visible\s+)?cracks?|(?:not|never)\s+cracked|crack[- ]free|uncracked)\b|'
        r'\b(?:crack[- ]free|uncracked)\s+' + screen + r'\b|'
        r'(?:屏幕|显示屏|前玻璃)(?:完好)?(?:无|没有)(?:可见)?(?:裂痕|裂纹|裂缝)')
    damaged = (r'\b' + screen + r'\s+(?:(?:is|has)\s+)?(?:cracked|(?:visible\s+|a\s+|hairline\s+)*cracks?)\b|'
        r'\bcracked\s+' + screen + r'\b|'
        r'\b(?:visible\s+|a\s+|hairline\s+)*cracks?\s+(?:on|in|to)\s+(?:the\s+)?' + screen + r'\b|'
        r'(?:屏幕|显示屏|前玻璃)(?:有(?:可见)?(?:裂痕|裂纹|裂缝)|破裂|碎裂)')
    excluded = (r'\b(?:if|unless|may|might|could|would|should|must|needs?|requires?|want|sample|stock|photos?|pictures?|images?|'
        r'protectors?|previously|was|were|had|another|other|any|all|every|most|usually|typically|originally|before|cannot|unknown|unsure|unconfirmed)\b|'
        r'\b(?:can[’\x27]t|don[’\x27]t|doesn[’\x27]t|didn[’\x27]t|never said|not\s+(?:claim|confirm|verify|assert|know))\b|'
        r'\b(?:do|does|did)\s+not\b|'
        r'\bnot\s+(?:a\s+)?(?:no\s+|crack[- ]free|uncracked)|\b(?:back|rear)\s+glass\b|'
        r'屏保|保护膜|背板|后玻璃|照片|图片|如果|之前|曾经|并非|不是|不保证|需要|要求|无法确认|不能确认|不清楚|未知|未必|不一定')
    entries = []
    for text, source in ((title, 'eBay title'), (description, 'eBay description')):
        for clause in clauses(text):
            if fact_issue(clause) or re.search(excluded, clause, re.I):
                continue
            positive = list(re.finditer(clear, clause, re.I))
            if positive:
                entries.append({'value': True, 'quote': clause.strip(), 'source': source})
            negative = [match for match in re.finditer(damaged, clause, re.I)
                if not any(match.start() < clear_match.end() and match.end() > clear_match.start() for clear_match in positive)]
            if negative:
                entries.append({'value': False, 'quote': clause.strip(), 'source': source})
    return entries


def numeric_claims(title,description,attribute):
    battery=attribute=='battery_health_pct'
    label=r'(?:battery(?:\s+health(?:\s+level)?|\s+capacity)?|maximum capacity|电池健康(?:度)?)' if battery else r'(?:shutter(?: count| actuations)?|快门(?:数|次数)?)'
    from .spec_values import NUMBER,number as parse_number,normalize
    number='('+NUMBER+r')(?![\d.,])'
    suffix=r'\s*(?:%|percent|％)' if battery else r'(?:\s*(?:actuations|shots|次))?\b'
    patterns=[label+r'\s*(?:(?:is\s+(?:at\s+)?)|[:=为])?\s*'+number+suffix]
    patterns.append(number+suffix+r'\s*'+label)
    entries=[]
    for text,source in ((normalize(title),'eBay title'),(normalize(description),'eBay description')):
        from .spec_context import clauses,fact_issue
        for clause in clauses(text):
            if fact_issue(clause,numeric=True):
                continue
            if re.search(r'\d\s*[%％]?\s*(?:to|[-–/])\s*\d|每',clause,re.I):
                continue
            for pattern in patterns:
                for match in re.finditer(pattern,clause,re.I):
                    value=parse_number(match[1])
                    if (0<=value<=100 if battery else value>=0 and value==int(value)):
                        entries.append({'value':value,'quote':clause.strip(),'source':source})
    return entries


def title_capacities(title, attribute):
    from .spec_values import capacity_facts
    return sorted({r['value'] for r in capacity_facts(title,variants=True) if r['attribute']==attribute})


def listing_claims(candidate):
    item = (candidate.get('snapshot') or {}).get('item') or candidate.get('display_item') or {}
    aspects = item.get('aspects') or (candidate.get('summary') or {}).get('localizedAspects') or []
    title = item.get('title') or candidate.get('title', '')
    selected = candidate.get('item_id', '').split('|')[-1] not in ('', '0')
    # Cache only parser inputs. A refreshed description or selected variant gets a new key.
    fields = {key: item[key] for key in ('description', 'listing_facts', 'condition') if key in item}
    key = json.dumps([fields, aspects, title, selected], ensure_ascii=False, sort_keys=True)
    if len(key) > 65536:
        return _parse_claims(item, aspects, title, selected)
    return deepcopy(_cached_claims(key))


@lru_cache(maxsize=256)
def _cached_claims(key):
    return _parse_claims(*json.loads(key))


def _parse_claims(item, aspects, title, selected):
    aliases = {'model': ('model',), 'storage_gb': ('storage', 'storage capacity', 'ssd capacity', 'hard drive capacity'),
        'memory_gb': ('ram', 'ram size', 'installed ram', 'memory'), 'video_memory_gb':('vram','video memory','graphics memory','video memory size'), 'lens_mount': ('lens mount', 'mount'),
        'cpu_model': ('processor', 'processor model', 'cpu'), 'battery_health_pct': ('battery health', 'battery capacity', 'maximum capacity'),
        'shutter_count': ('shutter count', 'shutter actuations'), 'network': ('network', 'carrier'),
        'carrier_unlocked':('carrier unlocked','network unlocked','lock status','network'), 'lens_included':('lens included',),
        'screen_no_visible_cracks': ('screen no visible cracks', 'screen crack free')}
    normalize = lambda s: re.sub(r'[^a-z0-9]', '', str(s).lower())
    claims = {}
    from .spec_conditions import scan
    from contracts.conditions import canonical_value
    from .spec_context import fact_issue
    title_rows=[] if fact_issue(title) else scan(title)[0]
    for attribute, names in aliases.items():
        entries = []
        for row in aspects:
            if normalize(row.get('name')) not in {normalize(n) for n in names}:
                continue
            text = str(row.get('value', ''))
            if fact_issue(text):
                continue
            value = text
            if attribute.endswith('_gb') or attribute in ('battery_health_pct','shutter_count'):
                from .spec_values import exact_scalar
                try:
                    value=exact_scalar(text,attribute)
                except ValueError:
                    value=None
            elif attribute == 'screen_no_visible_cracks':
                normalized = text.strip().casefold()
                value = True if normalized in ('true', 'yes') else False if normalized in ('false', 'no') else None
            elif attribute in ('carrier_unlocked','lens_included'):
                normalized=text.strip().casefold()
                yes={'true','yes','included','unlocked','factory unlocked','network unlocked'}
                no={'false','no','not included','body only','locked','carrier locked','network locked'}
                value=True if normalized in yes else False if normalized in no else None
            if value is not None and text.strip():
                entries.append({'value': value, 'quote': str(row['name']) + ': ' + text, 'source': 'eBay item specifics'})
        known = item.get('listing_facts', {}).get(attribute)
        if not entries and known is not None and attribute in METADATA:
            entries.append({'value': known, 'quote': json.dumps({attribute: known}, ensure_ascii=False), 'source': 'Normalized eBay item specifics'})
        if attribute in ('cpu_model','lens_mount','lens_included','carrier_unlocked'):
            entries.extend({'value':r['target'],'quote':title,'source':'eBay title'} for r in title_rows if r['attribute']==attribute and r['operator']=='eq')
        if attribute.endswith('_gb'):
            capacities = title_capacities(title, attribute)
            if len(capacities) == 1 or not entries:
                entries.extend({'value': v, 'quote': title, 'source': 'eBay title'} for v in capacities)
            elif not selected:
                entries.extend({'value': v, 'quote': title, 'source': 'eBay title; variant not selected'} for v in capacities)
        if attribute in ('battery_health_pct', 'shutter_count'):
            entries.extend(numeric_claims(title,item.get('description',''),attribute))
        if attribute == 'screen_no_visible_cracks':
            entries.extend(screen_claims(title, item.get('description', '')))
        if entries:
            values = {json.dumps(canonical_value(e['value'],attribute), sort_keys=True) for e in entries}
            claims[attribute] = {'value': entries[0]['value'] if len(values) == 1 else None,
                'state': 'CLAIM' if len(values) == 1 else 'CONFLICT', 'entries': entries}
    if item.get('condition'):
        claims['condition'] = {'value': item['condition'], 'state': 'CLAIM',
            'entries': [{'value': item['condition'], 'quote': 'Condition: ' + item['condition'], 'source': 'eBay condition'}]}
    for attribute, pattern in [('cosmetic_condition', r'scratch|scuff|crack|dent|划痕|磕碰|裂纹'),
            ('repair_disclosure', r'\brepair|replaced|replacement|维修|更换')]:
        lines = [s.strip() for s in item.get('description', '').splitlines() if re.search(pattern, s, re.I)]
        if lines:
            value = '; '.join(lines)[:1000]
            claims[attribute] = {'value': value, 'state': 'CLAIM', 'entries': [{'value': value, 'quote': value, 'source': 'eBay description'}]}
    return claims


def seed_evidence(candidate):
    result = []
    snapshot = candidate.get('snapshot') or {}
    for attribute, claim in listing_claims(candidate).items():
        if claim['state'] != 'CLAIM' or attribute in ('network', 'cosmetic_condition', 'repair_disclosure'):
            continue
        entry = claim['entries'][0]
        result.append({'evidence_id': 'listing_' + digest([snapshot.get('sha256'), attribute, entry])[:24],
            'attribute': attribute, 'value': claim['value'], 'kind': 'seller_statement', 'text': entry['quote'],
            'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted', 'supersedes': []})
    return result


def assess_listing(goal, candidate):
    claims = listing_claims(candidate)
    rows = []
    from .goal_exceptions import requirements
    for requirement in requirements(goal,candidate):
        attribute = requirement['attribute']
        if attribute == 'total_price_usd':
            continue
        claim = claims.get(attribute, {})
        value = claim.get('value')
        matched = matches(value, requirement) if value is not None else None
        state = 'CONFLICT' if claim.get('state') == 'CONFLICT' else 'NOT_DISCLOSED' if value is None else (
            'LISTED_MISMATCH' if matched is False else 'LISTED_MATCH' if requirement['evidence_kind'] == 'seller_statement' else 'NEEDS_UNIT_EVIDENCE')
        rows.append({'attribute': attribute, 'requirement_id': requirement['requirement_id'], 'condition': describe(requirement),
            'value': value, 'state': state, 'evidence_kind': requirement['evidence_kind'], 'advertised_match': matched,
            'sources': claim.get('entries', []), 'unit': requirement.get('unit') or ('GB' if attribute.endswith('_gb') else '%' if attribute.endswith('_pct') else '')})
    return {'version': VERSION, 'snapshot_sha256': (candidate.get('snapshot') or {}).get('sha256'),
        'requirements_revision': goal['requirements_revision'], 'read_at': (candidate.get('snapshot') or {}).get('fetched_at'),
        'status': 'LISTING_READ' if candidate.get('snapshot') else 'AWAITING_LISTING', 'claims': claims, 'requirements': rows}
