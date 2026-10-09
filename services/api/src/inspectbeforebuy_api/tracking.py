import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx

from .planner import FIELDS, analyze, extract
from .tracking_store import now


def refresh_analysis(record):
    record['analysis'] = analyze(record)
    if record['listing_status'] != 'active':
        record['status'] = 'LISTING_UNAVAILABLE'
    elif record['analysis']['decision'] == 'DO_NOT_PURCHASE_ON_CURRENT_INFORMATION':
        record['status'] = 'DECLARED_UNSUITABLE' if any(f['decision'] == 'DECLINE_ON_DISCLOSURE' for f in record['analysis']['findings']) else 'REQUIREMENT_UNMET'
    elif record['analysis']['draft'] and len([r for r in record['requests'] if r['sent_at']]) < 2:
        request = {'request_id': 'req_' + uuid4().hex, 'text': record['analysis']['draft'],
                   'gap_ids': [g['gap_id'] for g in record['analysis']['selected']],
                   'fields': [g['field'] for g in record['analysis']['selected']],
                   'status': 'DRAFT', 'sent_at': None, 'mode': None, 'deadline': None}
        record['requests'].append(request)
        record['status'] = 'DRAFT_READY'
    else:
        record['status'] = 'REVIEW_READY' if not record['analysis']['gaps'] else 'UNRESOLVED'
    return record


def create_record(payload, images=None):
    payload = copy.deepcopy(payload)
    payload['images'] = [{k: v for k, v in i.items() if k != 'observations'} for i in (images or [])]
    source_text = payload['title'] + '\n' + payload['description']
    claims, mode, errors = extract(source_text, 'listing', payload['use_llm'])
    context = copy.deepcopy(payload['context'])
    lower = source_text.lower()
    if any(phrase in lower for phrase in ('does not power on', 'will not power on', 'cannot power on')):
        context['power'] = 'unavailable'
    if 'sealed' in lower and 'unsealed' not in lower:
        context['sealed'] = True
    record = {'snapshot': copy.deepcopy(payload), 'snapshot_sha256': hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest(), 'goals': payload['goals'], 'context': context,
        'listing_id': payload['listing_id'], 'seller': payload['seller'], 'title': payload['title'],
        'variant': payload['variant'], 'asking_price': payload['asking_price'], 'listing_status': 'active',
        'is_simulated': payload['is_simulated'], 'use_llm': payload['use_llm'], 'extraction_mode': mode,
        'claims': claims, 'observations': [o for i in (images or []) for o in i['observations']], 'images': images or [], 'replies': [], 'requests': [],
        'errors': errors, 'timeline': [], 'guidelines': [], 'guidance_status': 'not_requested'}
    return refresh_analysis(record)


def add_guidance(record, rag_url):
    record['guidelines'] = []
    try:
        with httpx.Client(timeout=8, trust_env=False) as client:
            for gap in record['analysis']['selected'][:3]:
                response = client.post(rag_url.rstrip('/') + '/retrieve', json={'query': gap['guidance_query'], 'top_k': 3})
                response.raise_for_status()
                result = response.json()
                if result.get('evidence_scope') != 'general_guidance_only':
                    raise ValueError('invalid guideline scope')
                record['guidelines'].append({'field': gap['field'], 'index_hash': result['index_hash'], 'passages': result['results']})
        record['guidance_status'] = 'retrieved' if record['guidelines'] else 'not_needed'
    except (httpx.HTTPError, ValueError, KeyError):
        record['guidance_status'] = 'unavailable'
        record['errors'].append('RAG unavailable; no standards inferred from missing retrieval')
    return record


def mark_sent(record, payload):
    request = next((r for r in record['requests'] if r['request_id'] == payload['request_id']), None)
    if request is None or request['status'] != 'DRAFT' or record['status'] != 'DRAFT_READY':
        raise ValueError('request is absent, already sent or stale')
    if not payload['confirmation'] or payload['mode'] == 'simulation' and not record['is_simulated']:
        raise ValueError('manual confirmation required; simulation only allowed for demo data')
    request.update(status='AWAITING_REPLY', sent_at=now(), mode=payload['mode'],
                   deadline=(datetime.now(timezone.utc) + timedelta(hours=payload['deadline_hours'])).isoformat())
    record['status'] = 'AWAITING_REPLY'
    return record


def add_reply(record, payload, images, extraction):
    request = next((r for r in record['requests'] if r['request_id'] == payload['request_id']), None)
    if request is None or request['status'] not in ('AWAITING_REPLY', 'NO_REPLY'):
        raise ValueError('reply must refer to an outstanding request on this tracker')
    if not payload['message'].strip() and not images:
        raise ValueError('reply needs text or an attachment')
    if any(field not in request['fields'] for field in payload.get('declined_fields', [])):
        raise ValueError('declined field was not requested')
    reply_id = 'reply_' + payload['event_id']
    claims, mode, errors = extraction
    record['claims'].extend(claims)
    record['errors'].extend(errors)
    record['extraction_mode'] = mode
    record['replies'].append({'reply_id': reply_id, 'message': payload['message'], 'received_at': now(),
        'request_id': request['request_id'], 'conversation_id': payload['conversation_id'],
        'image_ids': [i['image_id'] for i in images], 'declined_fields': payload.get('declined_fields', [])})
    if payload['context'] is not None:
        record['context'] = payload['context']
    known = {i['image_id'] for i in record['images']}
    for image in images:
        if image['image_id'] not in known:
            record['images'].append(image)
            record['observations'].extend(image['observations'])
            known.add(image['image_id'])
        elif image['association'] == 'seller_asserted_unit':
            for existing in record['images']:
                if existing['image_id'] == image['image_id'] and existing['association'] == 'unknown':
                    existing['association'] = 'seller_asserted_unit'
                    for observation in record['observations']:
                        if observation['image_id'] == image['image_id']:
                            observation['association'] = 'seller_asserted_unit'
    for image_id in payload.get('associated_image_ids', []):
        image = next((i for i in record['images'] if i['image_id'] == image_id), None)
        if image is None or image['association'] == 'sample':
            raise ValueError('cannot associate missing or explicitly sample image with an offered unit')
        image['association'] = 'seller_asserted_unit'
        image['association_reply_id'] = reply_id
        for observation in record['observations']:
            if observation['image_id'] == image_id:
                observation['association'] = 'seller_asserted_unit'
    request['status'] = 'REPLIED'
    previous = record['analysis']['findings']
    refresh_analysis(record)
    record['last_change'] = {'before': previous, 'after': record['analysis']['findings'], 'reply_id': reply_id}
    return record


def apply_update(record, payload):
    for key in ('goals', 'context', 'variant', 'asking_price'):
        if payload.get(key) is not None:
            if key == 'variant' and payload[key] != record['variant']:
                record['claims'], record['observations'], record['images'] = [], [], []
                record['errors'].append('variant changed; previous evidence retained in history and excluded from current assessment')
            record[key] = payload[key]
    if payload.get('status'):
        record['listing_status'] = payload['status']
    for request in record['requests']:
        if request['status'] in ('DRAFT', 'AWAITING_REPLY', 'NO_REPLY'):
            request['status'] = 'STALE'
    return refresh_analysis(record)


def expire(record):
    current = datetime.now(timezone.utc)
    for request in record['requests']:
        if request['status'] == 'AWAITING_REPLY' and datetime.fromisoformat(request['deadline']) <= current:
            request['status'] = 'NO_REPLY'
            record['status'] = 'NO_REPLY'
    return record
