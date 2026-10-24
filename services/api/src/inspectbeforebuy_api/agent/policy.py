"""Bounded automatic evidence work. Never invent a human review or device fact."""
import base64
import copy
import hashlib
import json
import re

from ..evidence import active_rows
from ..ocr import OCR_VERSION, inspect_attachment
from ..object_storage import ArtifactError
from ..tracking_store import now

POLICY_VERSION = 'purchase-policy-v1'
NON_CURRENT = re.compile(r'\b(?:last year|last month|previously|used to|another phone|other phone|sample|stock photo|maybe|perhaps|probably|not sure|cannot confirm|if |would |might )\b', re.I)
VIEW_FIELDS = {'battery_settings': {'battery_capacity_pct'}, 'device_info': {'carrier_lock', 'model', 'storage_gb'},
               'account_settings': {'activation_lock'}, 'parts_settings': {'parts_replacement', 'parts_origin'},
               'front_screen': {'visible_crack'}}


def apply_seller_updates(record):
    """A current, unambiguous answer can update old claims without a retraction ritual.

    Observations are never superseded by text. Historical/conditional messages
    remain in the source ledger and cannot resolve current conflicts.
    """
    changes = []
    processed = set(record.get('agent_processed_replies', []))
    for reply in record['replies']:
        source = reply['reply_id']
        if source in processed:
            continue
        processed.add(source)
        current_variant = reply.get('variant', None if record.get('identity_backfill_disabled') else record['variant'])
        if current_variant != record['variant'] or NON_CURRENT.search(reply['message']):
            continue
        request = next((r for r in record['requests'] if r['request_id'] == reply['request_id']), {})
        candidates = [c for c in record['claims'] if c.get('source_id') == source]
        # "87%" is meaningful in an answer to this unit's battery question.
        bare = re.fullmatch(r'\s*(\d{1,3}(?:\.\d+)?)\s*(?:%|percent)[.!]?\s*', reply['message'], re.I)
        if bare and 'battery_capacity_pct' in request.get('fields', []) and 0 <= float(bare[1]) <= 100:
            candidate = {'field': 'battery_capacity_pct', 'value': float(bare[1]), 'quote': bare[0].strip(),
                         'start': len(reply['message']) - len(reply['message'].lstrip()),
                         'end': len(reply['message'].rstrip()), 'source_id': source,
                         'claim_id': source + ':targeted-battery', 'method': 'targeted_seller_reply'}
            if not candidates:
                record['claims'].append(candidate)
                candidates.append(candidate)
        for field in {c['field'] for c in candidates}:
            values = {json.dumps(c['value'], sort_keys=True) for c in candidates if c['field'] == field}
            if len(values) != 1:
                continue
            replacement = next(c for c in candidates if c['field'] == field)
            older = [c['claim_id'] for c in active_rows(record['claims'], record)
                     if c['field'] == field and c.get('source_id') != source
                     and c['value'] != replacement['value']]
            if older:
                correction = {'correction_id': 'update:' + source + ':' + field,
                              'superseded_ids': older, 'replacement_id': replacement['claim_id'],
                              'reason': 'Unambiguous current seller answer updates earlier seller declarations in this listing thread.',
                              'reviewed_by': 'agent', 'source_id': source, 'created_at': now(),
                              'relation': 'current_seller_update'}
                record.setdefault('evidence_corrections', []).append(correction)
                changes.append(correction)
    if processed or 'agent_processed_replies' in record:
        record['agent_processed_replies'] = sorted(processed)
    return changes


def associate_reply_images(record):
    """Seller-provided evidence in a single-unit thread is an attributable assertion."""
    changes = []
    if record['context']['inventory'] != 'single':
        return changes
    for reply in record['replies']:
        variant = reply.get('variant', None if record.get('identity_backfill_disabled') else record['variant'])
        if NON_CURRENT.search(reply['message']) or variant != record['variant']:
            continue
        request = next((r for r in record['requests'] if r['request_id'] == reply['request_id']), {})
        unclassified = [i for i in record['images'] if i['image_id'] in reply['image_ids']
                        and i['view'] in ('other', 'exterior')]
        if 'visible_crack' in request.get('fields', []) and len(unclassified) == 1:
            # This is a candidate view inferred from the requested photo, not a
            # coverage finding. The single visual review must confirm the front.
            unclassified[0].update(view='front_screen', view_origin='requested_front_candidate',
                                   relevance=unclassified[0].get('relevance', 'unknown'),
                                   coverage=unclassified[0].get('coverage', 'unknown'))
        for image in record['images']:
            if image['image_id'] not in reply['image_ids'] or image['association'] != 'unknown':
                continue
            if not VIEW_FIELDS.get(image['view'], set()).intersection(request.get('fields', [])):
                continue
            image.update(association='seller_asserted_unit', association_reply_id=reply['reply_id'],
                         association_origin='targeted_single_unit_seller_response')
            image.setdefault('association_history', []).append({'source_id': reply['reply_id'], 'previous': 'unknown',
                'current': 'seller_asserted_unit', 'reason': 'Applicable seller-provided evidence in a single-unit listing conversation.'})
            for observation in record['observations'] + image.get('observations', []):
                if observation.get('image_id') == image['image_id']:
                    observation['association'] = 'seller_asserted_unit'
            changes.append({'image_id': image['image_id'], 'association_source': reply['reply_id']})
    return changes


def inspect_existing(record, root, reader=inspect_attachment, *, image_reader=None):
    """One automatic attempt per image bytes/metadata/engine, before asking anyone."""
    outputs = []
    tried = set(record.get('agent_inspection_fingerprints', []))
    for index, image in enumerate(record['images'][:12]):
        if image['view'] in ('front_screen', 'back') or image.get('observations') or image.get('processing_status') == 'extracted':
            continue
        fingerprint = hashlib.sha256(json.dumps([image['sha256'], image['view'], image['association'], OCR_VERSION], sort_keys=True).encode()).hexdigest()
        if fingerprint in tried:
            continue
        tried.add(fingerprint)
        try:
            raw = image_reader(image['sha256']) if image_reader else (root / 'attachments' / image['sha256']).read_bytes()
            inspected = reader({'data_base64': base64.b64encode(raw).decode(), 'view': image['view'],
                                'association': image['association']}, root, auto_detect=True, timeout=8)
            combined = {**image, **inspected}
            for key in ('relevance', 'coverage', 'gallery_index', 'association_origin', 'association_reply_id'):
                if key in image:
                    combined[key] = image[key]
            combined['observations'] = copy.deepcopy(inspected.get('observations', []))
            for n, observation in enumerate(combined['observations']):
                observation['evidence_id'] = 'agent_ocr_' + fingerprint[:24] + '_' + str(n)
            record['images'][index] = combined
            record['observations'].extend(copy.deepcopy(combined['observations']))
            outputs.append({'image_id': image['image_id'], 'status': inspected['processing_status'],
                            'evidence_ids': [o['evidence_id'] for o in combined['observations']]})
        except ArtifactError:
            raise  # A transient object-store failure is retried by the worker.
        except (OSError, ValueError):
            outputs.append({'image_id': image['image_id'], 'status': 'unavailable'})
    if tried or 'agent_inspection_fingerprints' in record:
        record['agent_inspection_fingerprints'] = sorted(tried)
    return outputs


def task_id(kind, scope):
    return 'task_' + hashlib.sha256(json.dumps([kind, scope], sort_keys=True).encode()).hexdigest()[:24]


def pending_task(kind, owner, fields, title, *, scope=None, **extra):
    scope = scope if scope is not None else fields
    return {'task_id': task_id(kind, scope), 'kind': kind, 'owner': owner, 'fields': fields,
            'title': title, 'status': 'PENDING', **extra}


def candidates(record):
    """Only indispensable factual review reaches the buyer; metadata goes to seller."""
    analysis = record['analysis']
    if analysis.get('suitability') == 'UNSUITABLE' or analysis['decision'] == 'DO_NOT_PURCHASE_ON_CURRENT_INFORMATION':
        return [], []
    seller, buyer = [], []
    for gap in analysis['gaps']:
        if gap.get('importance', 'required') == 'preferred':
            continue  # preferences do not hold up a purchase decision
        field = gap['field']
        if field == 'visible_crack' and gap.get('gap_type') != 'CONFLICT':
            usable = [i for i in record['images'] if i['view'] == 'front_screen'
                      and i['association'] == 'seller_asserted_unit'
                      and i.get('relevance') != 'unrelated' and i.get('coverage') != 'partial'
                      and not (i.get('vision', {}).get('status') == 'abstained'
                               and i['vision'].get('reason') != 'below_validation_selected_threshold')]
            if usable:
                for image in reversed(usable):
                    scope = [image['sha256'], image['association'], image.get('relevance'), image.get('coverage'), POLICY_VERSION]
                    task = pending_task('screen_review', 'buyer', [field], 'One remaining visual check: review the complete phone front',
                                        scope=scope, image_id=image['image_id'], image_sha256=image['sha256'],
                                        reason='The current uncalibrated classifier cannot establish absence of screen cracks.',
                                        options=['no_crack', 'crack', 'cannot_judge'])
                    if not record.get('agent_human_responses', {}).get(task['task_id']):
                        buyer.append(task)
                        break
                continue
        if gap.get('suppression_reason') and gap['suppression_reason'] not in ('message budget; unresolved backlog',):
            continue
        seller.append({'candidate_id': gap['gap_id'], 'field': field, 'question': gap['question'],
                       'requested_artifact': gap.get('requested_artifact'),
                       'gap_type': gap['gap_type'], 'importance': gap.get('importance', 'required')})
    return seller, buyer
