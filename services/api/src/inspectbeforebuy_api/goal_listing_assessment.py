import json
import re

from contracts.conditions import matches, describe
from .agent.tools import digest


METADATA = {'model', 'storage_gb', 'memory_gb', 'lens_mount', 'cpu_model', 'condition'}
VERSION = 'listing-assessment-v1'


def numeric_claims(title,description,attribute):
    battery=attribute=='battery_health_pct'
    label=r'(?:battery(?:\s+health(?:\s+level)?|\s+capacity)?|maximum capacity|电池健康(?:度)?)' if battery else r'(?:shutter(?: count| actuations)?|快门(?:数|次数)?)'
    number=r'(\d[\d,]*(?:\.\d+)?)'
    suffix=r'\s*(?:%|percent|％)' if battery else r'(?:\s*(?:actuations|shots|次))?\b'
    patterns=[label+r'\s*(?:(?:is\s+(?:at\s+)?)|[:=为])?\s*'+number+suffix]
    if battery:patterns.append(number+suffix+r'\s*'+label)
    entries=[]
    for text,source in ((title,'eBay title'),(description,'eBay description')):
        for clause in re.split(r'[\n;。；]|(?<=[.!?])\s+',text):
            if re.search(r'minimum|at least|at most|up to|guarantee|between|around|approx|\bover\b|\bor\b|[<>≥≤]|\d\s*[%％]?\s*(?:to|[-–/])\s*\d|%\s*\+|example|other unit|old phone|\bnot\b|\bno\b|每|至少|以上|以下|示例|另一台|保证',clause,re.I):
                continue
            for pattern in patterns:
                for match in re.finditer(pattern,clause,re.I):
                    value=float(match[1].replace(',',''))
                    if not battery or 0<=value<=100:
                        entries.append({'value':value,'quote':clause.strip(),'source':source})
    return entries


def title_capacities(title, attribute):
    values = set()
    for m in re.finditer(r'(\d+(?:\.\d+)?)\s*(GB|TB)\b', title, re.I):
        before = title[:m.start()]
        prefix = re.search(r'(?:RAM|memory|内存)\s*$', before, re.I) and not re.search(r'\d+\s*GB\s*(?:RAM|memory|内存)\s*$', before, re.I)
        ram = bool(prefix or re.match(r'\s*(?:RAM|memory|内存)\b', title[m.end():], re.I))
        if ram == (attribute == 'memory_gb'):
            values.add(float(m[1]) * (1024 if m[2].lower() == 'tb' else 1))
    if attribute == 'storage_gb':
        for m in re.finditer(r'((?:\d+\s*[/|]\s*)+\d+)\s*GB\b', title, re.I):
            values.update(float(v) for v in re.findall(r'\d+', m[1]))
    return sorted(values)


def listing_claims(candidate):
    item = (candidate.get('snapshot') or {}).get('item') or candidate.get('display_item') or {}
    aspects = item.get('aspects') or (candidate.get('summary') or {}).get('localizedAspects') or []
    title = item.get('title') or candidate.get('title', '')
    selected = candidate.get('item_id', '').split('|')[-1] not in ('', '0')
    aliases = {'model': ('model',), 'storage_gb': ('storage', 'storage capacity', 'ssd capacity', 'hard drive capacity'),
        'memory_gb': ('ram', 'ram size', 'installed ram', 'memory'), 'lens_mount': ('lens mount', 'mount'),
        'cpu_model': ('processor', 'processor model', 'cpu'), 'battery_health_pct': ('battery health', 'battery capacity', 'maximum capacity'),
        'shutter_count': ('shutter count', 'shutter actuations'), 'network': ('network', 'carrier')}
    normalize = lambda s: re.sub(r'[^a-z0-9]', '', str(s).lower())
    claims = {}
    for attribute, names in aliases.items():
        entries = []
        for row in aspects:
            if normalize(row.get('name')) not in {normalize(n) for n in names}:
                continue
            text = str(row.get('value', ''))
            value = text
            if attribute.endswith('_gb'):
                m = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(GB|TB)\s*', text, re.I)
                value = float(m[1]) * (1024 if m[2].lower() == 'tb' else 1) if m else None
            elif attribute in ('battery_health_pct', 'shutter_count'):
                m = re.fullmatch(r'\s*([\d,]+(?:\.\d+)?)\s*(?:%|percent|actuations|shots)?\s*', text, re.I)
                value = float(m[1].replace(',', '')) if m else None
                if attribute == 'battery_health_pct' and value is not None and not 0 <= value <= 100:
                    value = None
            if value is not None and text.strip():
                entries.append({'value': value, 'quote': str(row['name']) + ': ' + text, 'source': 'eBay item specifics'})
        known = item.get('listing_facts', {}).get(attribute)
        if not entries and known is not None and attribute in METADATA:
            entries.append({'value': known, 'quote': json.dumps({attribute: known}, ensure_ascii=False), 'source': 'Normalized eBay item specifics'})
        if attribute.endswith('_gb'):
            capacities = title_capacities(title, attribute)
            if len(capacities) == 1 or not entries:
                entries.extend({'value': v, 'quote': title, 'source': 'eBay title'} for v in capacities)
            elif not selected:
                entries.extend({'value': v, 'quote': title, 'source': 'eBay title; variant not selected'} for v in capacities)
        if attribute in ('battery_health_pct', 'shutter_count'):
            entries.extend(numeric_claims(title,item.get('description',''),attribute))
        if entries:
            values = {json.dumps(e['value'], sort_keys=True) for e in entries}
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
    for requirement in (goal.get('intent') or {}).get('requirements', goal.get('requirements', [])):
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
