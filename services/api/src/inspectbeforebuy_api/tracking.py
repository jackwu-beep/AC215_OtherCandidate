import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx

from .planner import FIELDS, analyze, extract
from .seller_message import MESSAGE_STYLE_VERSION, polish_seller_message
from .tracking_store import now


def set_current_draft(record, text, gap_ids, fields):
    question_text = next((r.get('question_text', text) for r in reversed(record['requests']) if r['text'] == text), text)
    text = polish_seller_message(question_text, item_name=(record.get('listing_facts') or {}).get('model'),
        sent_before=any(r['sent_at'] for r in record['requests']), replied_before=bool(record['replies']))
    signature = hashlib.sha256(json.dumps({'text': text, 'gaps': sorted(gap_ids), 'fields': sorted(fields),
        'listing': record['listing_id'], 'seller': record['seller'], 'variant': record['variant'],
        'goals': record['goals'], 'context': record['context'], 'profile': record.get('buyer_profile'),
        'findings': [f for f in record['analysis']['findings'] if f['field'] in fields]}, sort_keys=True).encode()).hexdigest()
    request = next((r for r in reversed(record['requests']) if r['status'] == 'DRAFT' and r['text'] == text
        and sorted(r['fields']) == sorted(fields) and sorted(r['gap_ids']) == sorted(gap_ids)
        and r.get('draft_signature', signature) == signature), None)
    for old in record['requests']:
        if old['status'] == 'DRAFT' and old is not request:
            old.update(status='STALE', stale_reason='draft_replaced_or_invalidated')
    if request is None:
        request = {'request_id': 'req_' + uuid4().hex, 'text': text, 'question_text': question_text,
                   'message_style_version': MESSAGE_STYLE_VERSION, 'gap_ids': gap_ids, 'fields': fields,
                   'status': 'DRAFT', 'sent_at': None, 'mode': None, 'deadline': None}
        record['requests'].append(request)
    request['draft_signature'] = signature
    record['current_request_id'] = request['request_id']
    return request


def invalidate_drafts(record):
    for request in record['requests']:
        if request['status'] == 'DRAFT':
            request.update(status='STALE', stale_reason='assessment_no_longer_requests_outreach')


def refresh_analysis(record):
    if record.get('buyer_profile'):
        ensure_profile_evidence(record)
        record['buyer_profile']['applied_to_assessment'] = True
    record['analysis'] = analyze(record)
    record['current_request_id'] = None
    if record['listing_status'] != 'active':
        record['status'] = 'LISTING_UNAVAILABLE'
    elif record['analysis']['decision'] == 'DO_NOT_PURCHASE_ON_CURRENT_INFORMATION':
        record['status'] = 'DECLARED_UNSUITABLE' if any(f['decision'] == 'DECLINE_ON_DISCLOSURE' for f in record['analysis']['findings']) else 'REQUIREMENT_UNMET'
    elif any(r['status'] == 'AWAITING_REPLY' for r in record['requests']):
        record['status'] = 'AWAITING_REPLY'
        record['current_request_id'] = next(r['request_id'] for r in reversed(record['requests']) if r['status'] == 'AWAITING_REPLY')
    elif record['analysis']['draft'] and len([r for r in record['requests'] if r['sent_at']]) < 2:
        set_current_draft(record, record['analysis']['draft'], [g['gap_id'] for g in record['analysis']['selected']],
                          [g['field'] for g in record['analysis']['selected']])
        record['status'] = 'DRAFT_READY'
    else:
        record['status'] = 'REVIEW_READY' if not record['analysis']['gaps'] else 'UNRESOLVED'
    if record['status'] != 'DRAFT_READY':
        invalidate_drafts(record)
    return record


def ensure_profile_evidence(record):
    """Backfill explicit identity claims for old records without rewriting snapshots."""
    from .assessment import extract_identity, extract_listing_facts
    if record.get('identity_backfill_disabled'):
        return
    snapshot = record['snapshot']
    text = snapshot.get('title', '') + '\n' + snapshot.get('description', '')
    rows = extract_identity(text, 'listing')
    if not record.get('listing_facts_replaced'):
        rows += extract_listing_facts(snapshot.get('listing_facts'), 'listing_facts:initial')
    for reply in record['replies']:
        rows += extract_identity(reply['message'], reply['reply_id'])
    known = {c['claim_id'] for c in record['claims']}
    record['claims'].extend(c for c in rows if c['claim_id'] not in known)


def create_record(payload, images=None, buyer_profile=None):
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
    if payload.get('listing_facts') is not None:
        record['listing_facts'] = copy.deepcopy(payload['listing_facts'])
    ensure_profile_evidence(record)
    if buyer_profile is not None:
        record['buyer_profile'] = copy.deepcopy(buyer_profile)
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
    current = record.get('current_request_id') if 'current_request_id' in record else next((r['request_id']
        for r in reversed(record['requests']) if r['status'] == 'DRAFT'
        and record['analysis']['draft'] in (r['text'], r.get('question_text'))), None)
    if current != payload['request_id']:
        raise ValueError('request is not the current executable draft')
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
    from .assessment import extract_identity, extract_listing_facts
    claims = claims + extract_identity(payload['message'], reply_id)
    claims += extract_listing_facts(payload.get('listing_facts'), reply_id)
    record['claims'].extend(claims)
    record['errors'].extend(errors)
    record['extraction_mode'] = mode
    record['replies'].append({'reply_id': reply_id, 'message': payload['message'], 'received_at': now(),
        'request_id': request['request_id'], 'conversation_id': payload['conversation_id'],
        'variant': record['variant'], 'listing_id': record['listing_id'],
        'image_ids': [i['image_id'] for i in images], 'declined_fields': payload.get('declined_fields', [])})
    if payload.get('listing_facts') is not None:
        record['replies'][-1]['listing_facts'] = copy.deepcopy(payload['listing_facts'])
        record['replies'][-1]['facts_attribution'] = 'buyer_entered_seller_confirmation'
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
        # An explicit eligible retry/relabel may add a new prediction. Retain
        # prior predictions and their source IDs rather than overwriting them.
        existing = next(i for i in record['images'] if i['image_id'] == image['image_id'])
        if existing is not image:
            if existing['association'] == 'unknown' and image['association'] != 'unknown':
                existing['association'] = image['association']
                existing['association_reply_id'] = reply_id
                for observation in record['observations']:
                    if observation['image_id'] == image['image_id']:
                        observation['association'] = image['association']
            for key in ('view', 'relevance', 'coverage', 'vision', 'metadata_history', 'association_history'):
                if key in image:
                    existing[key] = copy.deepcopy(image[key])
            evidence_ids = {o['evidence_id'] for o in record['observations']}
            for observation in image['observations']:
                if observation['evidence_id'] not in evidence_ids:
                    record['observations'].append(observation)
                    existing['observations'].append(observation)
                    evidence_ids.add(observation['evidence_id'])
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
    from .seller_semantics import normalize_reply
    normalize_reply(record, record['replies'][-1])
    previous = record['analysis']['findings']
    refresh_analysis(record)
    record['last_change'] = {'before': previous, 'after': record['analysis']['findings'], 'reply_id': reply_id}
    return record


def apply_update(record, payload):
    for key in ('goals', 'context', 'variant', 'asking_price'):
        if payload.get(key) is not None:
            if key == 'variant' and payload[key] != record['variant']:
                if record.get('buyer_profile'):
                    record.setdefault('archived_evidence', []).append({'variant': record['variant'],
                        'claims': copy.deepcopy(record['claims']), 'observations': copy.deepcopy(record['observations']),
                        'images': copy.deepcopy(record['images']), 'reason': 'offered variant changed', 'event_id': payload['event_id']})
                record['claims'], record['observations'], record['images'] = [], [], []
                record['identity_backfill_disabled'] = True
                record['errors'].append('variant changed; previous evidence retained in history and excluded from current assessment')
            record[key] = payload[key]
    if payload.get('listing_facts') is not None:
        from .assessment import extract_listing_facts
        # A listing refresh replaces advertised facts, not separately recorded
        # seller confirmations. Preserve reply-sourced disagreements until an
        # explicit correction names the conflicting evidence.
        previous = [c['claim_id'] for c in record['claims']
                    if c.get('method') == 'structured_listing'
                    and not c.get('source_id', '').startswith('reply_')]
        if previous:
            record.setdefault('evidence_retractions', []).append({'retraction_id': 'refresh_' + payload['event_id'],
                'evidence_ids': previous, 'source_id': 'listing_update_' + payload['event_id'],
                'reason': 'advertised facts explicitly replaced by a listing update'})
        record['listing_facts'] = copy.deepcopy(payload['listing_facts'])
        record['listing_facts_replaced'] = True
        record['claims'].extend(extract_listing_facts(payload['listing_facts'], 'listing_update_' + payload['event_id']))
    elif payload.get('asking_price') is not None:
        # The compatibility float lacks shipping/provenance. Never keep a stale verified total.
        previous = [c['claim_id'] for c in record['claims'] if c['field'] == 'asking_price_plus_shipping']
        if previous:
            record.setdefault('evidence_retractions', []).append({'retraction_id': 'price_refresh_' + payload['event_id'],
                'evidence_ids': previous, 'source_id': 'listing_update_' + payload['event_id'],
                'reason': 'legacy asking price changed; typed purchase total needs fresh confirmation'})
        if record.get('listing_facts'):
            record['listing_facts']['item_price'] = None
        record['listing_facts_replaced'] = True
    if payload.get('status'):
        record['listing_status'] = payload['status']
    for request in record['requests']:
        if request['status'] in ('DRAFT', 'AWAITING_REPLY', 'NO_REPLY'):
            request['status'] = 'STALE'
    return refresh_analysis(record)


def correct_evidence(record, payload):
    """Record an explicit buyer-reviewed correction without deleting earlier evidence."""
    if not record.get('buyer_profile'):
        raise ValueError('evidence corrections require a linked buyer profile')
    rows = {r.get('evidence_id') or r.get('claim_id'): r for r in record['claims'] + record['observations']}
    replacement = rows.get(payload['replacement_id'])
    excluded = {value for c in record.get('evidence_corrections', []) for value in c['superseded_ids']}
    excluded.update(value for r in record.get('evidence_retractions', []) for value in r['evidence_ids'])
    if replacement is None or payload['replacement_id'] in excluded:
        raise ValueError('replacement must identify existing active evidence on this tracker')
    originals = [rows.get(value) for value in payload['superseded_ids']]
    if any(row is None or value in excluded for row, value in zip(originals, payload['superseded_ids'])):
        raise ValueError('superseded IDs must identify existing active evidence on this tracker')
    if any(row['field'] != replacement['field'] for row in originals):
        raise ValueError('a correction must preserve the evidence field')
    if not any(f['field'] == replacement['field'] for f in record['analysis'].get('criteria', [])):
        raise ValueError('corrections require an active buyer profile criterion')
    if any('evidence_id' in row for row in originals) and 'evidence_id' not in replacement:
        raise ValueError('seller text cannot supersede an image observation')
    if 'evidence_id' in replacement:
        image = next((i for i in record['images'] if i['image_id'] == replacement.get('image_id')), None)
        if replacement.get('association') != 'seller_asserted_unit' or image is None or image['association'] != 'seller_asserted_unit':
            raise ValueError('replacement observation must be associated with the offered unit')
    # Reuse the assessor's admissibility checks: a rejected source cannot resolve a conflict.
    from .assessment import analyze_profile
    probe = copy.deepcopy(record)
    probe['claims'] = [replacement] if 'claim_id' in replacement and 'evidence_id' not in replacement else []
    probe['observations'] = [replacement] if 'evidence_id' in replacement else []
    probe['evidence_corrections'] = []
    probe['evidence_retractions'] = []
    probe['listing_facts'] = None
    finding = next((f for f in analyze_profile(probe)['findings'] if f['field'] == replacement['field']), None)
    # Seller assertions may correct other assertions without becoming verified observations.
    if 'evidence_id' in replacement and (finding is None or finding['evidence_status'] != 'SUPPORTED'):
        raise ValueError('replacement image is not admissible support for this criterion')
    correction = {'correction_id': 'correction_' + payload['event_id'],
        'superseded_ids': list(payload['superseded_ids']), 'replacement_id': payload['replacement_id'],
        'reason': payload['reason'], 'reviewed_by': 'buyer', 'created_at': now(),
        'device_verification': 'not_independently_verified'}
    record.setdefault('evidence_corrections', []).append(correction)
    previous = record['analysis']['findings']
    refresh_analysis(record)
    record['last_change'] = {'before': previous, 'after': record['analysis']['findings'], 'correction_id': correction['correction_id']}
    return record


def expire(record):
    current = datetime.now(timezone.utc)
    for request in record['requests']:
        if request['status'] == 'AWAITING_REPLY' and datetime.fromisoformat(request['deadline']) <= current:
            request['status'] = 'NO_REPLY'
            record['status'] = 'NO_REPLY'
    return record
