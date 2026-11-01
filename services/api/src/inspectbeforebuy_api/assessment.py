"""Buyer-profile assessment with an append-only, attributable evidence ledger.

No model inference happens here. RAG passages and provisional vision predictions
are deliberately excluded from device-fact evidence.
"""

import copy
import json
import re

from contracts.buyer_profiles import (
    BuyerProfile, known_purchase_total, normalize_phone_model,
    normalize_storage_gb, normalize_usd_money,
)
from contracts.evidence_assessment import BuyerEvidenceAssessment, BuyerRequirementAssessment

CRITERIA = {
    'model': ('model', 'eq', 'Advertised model', 'listing_attribute'),
    'storage': ('storage_gb', 'gte', 'Storage capacity', 'listing_attribute'),
    'budget': ('asking_price_plus_shipping', 'lte', 'Item price plus shipping', 'listing_attribute'),
    'battery': ('battery_capacity_pct', 'gte', 'Battery capacity', 'seller_associated_settings'),
    'carrier': ('carrier_lock', 'eq', 'Carrier lock', 'seller_associated_settings'),
    'screen': ('visible_crack', 'eq', 'Visible screen cracks', 'image'),
}
MODEL_PATTERN = re.compile(
    r'\biPhone\s+(?:SE\s*\(\s*[123](?:st|nd|rd)?\s+generation\s*\)|'
    r'(?:[1-9][0-9]?|[4-6]s|XS|XR|X)(?:\s+(?:Pro\s+Max|Pro|Plus|mini|Max|e))?)(?![\w])', re.I)
STORAGE_PATTERN = re.compile(r'(?<![\w.])(\d+(?:\.\d+)?)\s*(GB|TB)\b', re.I)
UNCERTAIN_PREFIX = re.compile(
    r'\b(?:not(?:\s+an?)?|no|unknown|maybe|possibly|probably|perhaps|might be|may be|could be|seems to be|appears to be|'
    r'cannot verify|cannot confirm|not sure(?:\s+if)?|I think|'
    r'(?:cases?|covers?|protectors?)\s+(?:for|compatible with)(?:\s+Apple)?)\s*[:=-]?\s*$', re.I)


def extract_identity(text, source_id, *, settings_only=False):
    """Extract explicit identity spans; ambiguous alternatives remain unknown.

    This is advertised identity, not proof of the pictured or dispatched device.
    Storage is decimal GB/TB, never RAM or an inferred bare number.
    """
    rows = []
    ambiguous = re.search(r'\b(?:choose|select|choice of|various models|multiple models)\b', text, re.I)
    model_matches = list(MODEL_PATTERN.finditer(text))
    accessory_only = (re.search(r'\b(?:cases?|covers?|protectors?)\s+(?:for|compatible with)\s+(?:Apple\s+)?iPhone\b', text, re.I)
                      and not any(not UNCERTAIN_PREFIX.search(text[max(0, match.start() - 48):match.start()])
                                  for match in model_matches))
    for field, pattern, normalize in (
        ('model', MODEL_PATTERN, normalize_phone_model),
        ('storage_gb', STORAGE_PATTERN, normalize_storage_gb),
    ):
        matches = list(pattern.finditer(text))
        choice = (re.search(r'\biPhone\s+(?:[\w ]+?)\s*(?:/|\bor\b)\s*(?:iPhone\s+)?\d', text, re.I)
                  if field == 'model' else
                  re.search(r'\d+(?:\.\d+)?\s*(?:GB|TB)?\s*(?:/|\bor\b)\s*\d+(?:\.\d+)?\s*(?:GB|TB)', text, re.I))
        for match in matches:
            before = text[max(0, match.start() - 48):match.start()]
            after = text[match.end():match.end() + 64]
            if UNCERTAIN_PREFIX.search(before) or ambiguous or choice:
                continue
            if field == 'storage_gb' and not settings_only and accessory_only:
                continue
            # Flattened About OCR can place the next label immediately after
            # total capacity: "256 GB Available Capacity: 64 GB". That label
            # qualifies the next number, not the preceding total.
            next_free_label = re.match(r'\s*(?:Available|Free|Remaining)\s+(?:Capacity|Storage|Space|Memory)\s*[:=-]?\s*\d', after, re.I)
            if field == 'storage_gb' and (
                    re.search(r'\b(?:Available|Free|Remaining)(?:\s+(?:Storage|Capacity|Space|Memory))?\s*[:=-]?\s*$', before, re.I)
                    or re.match(r'\s*(?:of\s+)?(?:(?:storage|space|memory)\s+)?(?:available|free|remaining)\b', after, re.I) and not next_free_label):
                continue
            if re.match(r'\s*[,:(-]?\s*(?:\?|(?:maybe|perhaps|possibly|probably|unconfirmed|not verified)\b)', after, re.I):
                continue
            sentence_tail = re.split(r'[.!;\n]', text[match.end():], maxsplit=1)[0]
            if '?' in sentence_tail:
                continue
            if settings_only:
                if field == 'model' and not re.search(r'\bModel\s+Name\s*[:=-]?\s*$', before, re.I):
                    continue
                if field == 'storage_gb' and (not re.search(r'\b(?:Capacity|Total\s+Storage|Storage\s+Capacity)\s*[:=-]?\s*$', before, re.I)
                                             or re.search(r'\b(?:Available|Free|Remaining)\s+(?:Total\s+)?(?:Storage\s+Capacity|Storage|Capacity)\s*[:=-]?\s*$', before, re.I)):
                    continue
            # A choice listing is not a selected variant (e.g. 128/256 GB).
            if re.search(r'\d\s*[/|]\s*$', before) or re.match(r'\s*[/|]\s*(?:\d|iPhone)', after, re.I):
                continue
            if field == 'storage_gb' and (re.match(r'\s*(?:of\s+)?(?:RAM|memory RAM)\b', after, re.I)
                                          or re.search(r'\bRAM\s*[:=-]?\s*$', before, re.I)):
                continue
            try:
                value = normalize(match[0])
            except ValueError:
                continue
            rows.append({'field': field, 'value': value, 'quote': match[0],
                         'start': match.start(), 'end': match.end(), 'source_id': source_id,
                         'scope': 'advertised_listing', 'method': 'explicit_identity_rules',
                         'claim_id': f'{source_id}:identity:{len(rows)}'})
    return rows


def extract_listing_facts(facts, source_id):
    """Produce immutable typed metadata claims, retaining the original values."""
    if not facts:
        return []
    rows = []
    for field, key, normalize in (
        ('model', 'model', normalize_phone_model),
        ('storage_gb', 'storage_gb', normalize_storage_gb),
    ):
        if facts.get(key) is None:
            continue
        try:
            value = normalize(facts[key])
        except ValueError:
            continue
        rows.append({'field': field, 'value': value,
                     'claim_id': f'{source_id}:facts:{field}', 'source_id': source_id,
                     'method': 'structured_listing', 'scope': 'advertised_listing',
                     'json_pointers': [f'/listing_facts/{key}'], 'raw_value': copy.deepcopy(facts[key])})
    if facts.get('sale_type') == 'fixed_price':
        try:
            item = normalize_usd_money(facts['item_price']) if facts.get('item_price') is not None else None
            shipping = normalize_usd_money(facts['shipping_price']) if facts.get('shipping_price') is not None else None
            total = known_purchase_total(item, shipping)
        except ValueError:
            total = None
        if total is not None:
            rows.append({'field': 'asking_price_plus_shipping', 'value': total.model_dump(mode='json'),
                         'claim_id': f'{source_id}:facts:asking_price_plus_shipping', 'source_id': source_id,
                         'method': 'structured_listing', 'scope': 'advertised_listing',
                         'json_pointers': ['/listing_facts/item_price', '/listing_facts/shipping_price', '/listing_facts/sale_type'],
                         'raw_value': copy.deepcopy(facts), 'taxes_included': False})
    return rows


def _source_id(row):
    return row.get('evidence_id') or row.get('claim_id')


def _qualified_declaration(row, record):
    """Recheck qualifiers against retained source text, without altering v1.

    Some assessor unit inputs lack a source document. Their injected declaration
    is left intact; production extraction always retains listing/reply text.
    """
    from .seller_semantics import current_declaration
    if not current_declaration(row, record):
        return False
    from .semantic_verifier import VERSIONS
    if row.get('method') in VERSIONS:
        return True
    source_id = row.get('source_id')
    snapshot = record.get('snapshot', {})
    text = (snapshot.get('title', '') + '\n' + snapshot.get('description', '')
            if source_id == 'listing' and snapshot else
            next((reply['message'] for reply in record.get('replies', [])
                  if reply.get('reply_id') == source_id), None))
    start, end, quote = row.get('start'), row.get('end'), row.get('quote')
    if (text is None or type(start) is not int or type(end) is not int
            or not 0 <= start < end <= len(text) or text[start:end] != quote):
        return True
    before = text[max(0, start - 64):start]
    after = text[end:]
    if UNCERTAIN_PREFIX.search(before):
        return False
    if re.match(r'\s*[,:(-]?\s*(?:\?|(?:maybe|perhaps|possibly|probably|unconfirmed|not verified|if I remember)\b)', after, re.I):
        return False
    sentence_tail = re.split(r'[.!;\n]', after, maxsplit=1)[0]
    return '?' not in sentence_tail


def _normalize_value(field, value):
    if field == 'model':
        return normalize_phone_model(value)
    if field == 'storage_gb':
        return normalize_storage_gb(value)
    if field == 'asking_price_plus_shipping':
        return normalize_usd_money(value).model_dump(mode='json')
    if field == 'battery_capacity_pct' and type(value) in (int, float) and 0 <= value <= 100:
        return float(value)
    if field == 'carrier_lock' and value in ('locked', 'unlocked'):
        return value
    if field == 'visible_crack' and type(value) is bool:
        return value
    raise ValueError('invalid evidence value')


def _supports(row, record):
    field = row['field']
    if row.get('evidence_id'):
        if row.get('association') != 'seller_asserted_unit':
            return False
        image = next((item for item in record.get('images', []) if item.get('image_id') == row.get('image_id')), None)
        if image is None or image.get('association') != 'seller_asserted_unit':
            return False
        if field == 'visible_crack':
            from .vision_assessment import screen_review_supported
            return screen_review_supported(row, record)
        required_view = {'model': 'device_info', 'storage_gb': 'device_info',
                         'battery_capacity_pct': 'battery_settings', 'carrier_lock': 'device_info'}.get(field)
        return row.get('method') == 'tesseract_eng' and required_view is not None and image.get('view') == required_view
    if field in ('model', 'storage_gb'):
        return row.get('method') in ('explicit_identity_rules', 'structured_listing')
    if field == 'asking_price_plus_shipping':
        return row.get('method') == 'structured_listing'
    # Profile device criteria always require admissible observations. A legacy
    # seller_statement switch applies only to the unchanged no-profile planner.
    return False


def _ledger(record):
    rows = []
    for original in record.get('claims', []) + record.get('observations', []):
        if not _source_id(original):
            continue
        if original.get('claim_id') and not original.get('evidence_id') and not _qualified_declaration(original, record):
            continue
        try:
            row = {**original, 'value': _normalize_value(original.get('field'), original.get('value'))}
        except (ValueError, TypeError):
            continue
        rows.append(row)
    # Raw records can be assessed before create_record has materialized claims.
    # Once structured history exists, never reconstruct an excluded old claim.
    if (not record.get('identity_backfill_disabled') and not record.get('listing_facts_replaced')
            and not any(row.get('method') == 'structured_listing' for row in record.get('claims', []))):
        rows.extend(extract_listing_facts(record.get('listing_facts'), 'listing'))
    indexed = {_source_id(row): row for row in rows}
    excluded = set()
    for retraction in record.get('evidence_retractions', []):
        if isinstance(retraction.get('reason'), str) and retraction['reason'].strip():
            excluded.update(item for item in retraction.get('evidence_ids', []) if item in indexed)
    for correction in record.get('evidence_corrections', []):
        replacement = indexed.get(correction.get('replacement_id'))
        prior_ids = correction.get('superseded_ids', [])
        reason = correction.get('reason')
        if (not replacement or not isinstance(reason, str) or not reason.strip()
                or not prior_ids or correction.get('replacement_id') in prior_ids
                or replacement.get('evidence_id') and not _supports(replacement, record)):
            continue
        old_rows = [indexed.get(item) for item in prior_ids]
        if any(not row or row['field'] != replacement['field'] for row in old_rows):
            continue
        if any(row.get('evidence_id') for row in old_rows) and not replacement.get('evidence_id'):
            continue
        excluded.update(prior_ids)
    return rows, excluded


def _meets(value, operator, target):
    if isinstance(value, dict):
        value, target = value['amount_minor'], target['amount_minor']
    return value >= target if operator == 'gte' else value <= target if operator == 'lte' else value == target


def analyze_profile(record):
    """Assess pinned criteria; never choose a newest value to hide a conflict."""
    profile = BuyerProfile.model_validate(record['buyer_profile']['profile'])
    rows, excluded = _ledger(record)
    criteria, findings, gaps = [], [], []
    for key, (field, operator, label, scope) in CRITERIA.items():
        criterion = getattr(profile.requirements, key)
        if criterion.importance == 'unused':
            continue
        target = False if field == 'visible_crack' else criterion.target.model_dump(mode='json') if field == 'asking_price_plus_shipping' else criterion.target
        field_rows = [row for row in rows if row['field'] == field]
        active = [row for row in field_rows if _source_id(row) not in excluded]
        support = [row for row in active if _supports(row, record)]
        # Seller claims remain attributable declarations; sample/unknown images
        # and model predictions cannot create a device-fact conflict.
        credible = [row for row in active if row.get('claim_id') and not row.get('evidence_id') or _supports(row, record)]
        values = {json.dumps(row['value'], sort_keys=True) for row in credible}
        discrepancy = len(values) > 1
        material = discrepancy and (field != 'battery_capacity_pct' or len({_meets(row['value'], operator, target) for row in credible}) > 1)
        resolved = bool(support and (not discrepancy or field == 'battery_capacity_pct' and not material))
        observed_values = list({json.dumps(row['value'], sort_keys=True): row['value'] for row in support}.values()) if resolved else []
        observed = observed_values[0] if len(observed_values) == 1 else None
        image_support = any(row.get('evidence_id') for row in support)
        declarations = [row for row in active if row.get('claim_id') and not row.get('evidence_id')]
        declared_values = {json.dumps(row['value'], sort_keys=True) for row in declarations}
        declared = declarations[0]['value'] if len(declared_values) == 1 else None
        disclosed = list({json.dumps(row['value'], sort_keys=True): row['value'] for row in declarations}.values())
        declared_failure = (not resolved and not material and field in ('battery_capacity_pct', 'carrier_lock')
                            and bool(disclosed) and all(not _meets(value, operator, target) for value in disclosed))
        evidence_status = 'CONFLICTING' if discrepancy else 'SUPPORTED' if resolved else 'UNKNOWN'
        requirement_status = 'UNKNOWN' if not resolved else 'MET' if all(_meets(value, operator, target) for value in observed_values) else 'UNMET'
        reason = (('Stop considering this listing based on seller disclosure; no independent observation verifies the device.'
                   if criterion.importance == 'required' else 'Seller disclosure falls short of this preference; it does not exclude the listing.') if declared_failure else
                  'Different battery values are retained, but all admissible observations and declarations give the same threshold outcome.' if discrepancy and resolved else
                  'Attributable active sources disagree; retain the discrepancy and resolve explicitly.' if discrepancy else
                  'Seller-associated About settings support the stated model/storage and can corroborate the advertised identity; the physical device is not independently verified.' if observed is not None and scope == 'listing_attribute' and image_support else
                  'Advertised listing evidence supports this attribute; the physical device is not independently verified.' if observed is not None and scope == 'listing_attribute' else
                  'Associated readable settings or explicit human review support only the stated observation.' if observed is not None else
                  'No admissible associated evidence; missing, sample, provisional, or declaration-only information remains unknown.')
        if field == 'asking_price_plus_shipping' and not resolved and not discrepancy:
            reason = 'A fixed-price USD item amount and known shipping are required; missing shipping and auction bids are not a purchase total.'
        if field == 'visible_crack' and observed is None and not discrepancy:
            reason = 'A screen-specific human-reviewed front image is required; generic exterior/back images cannot establish screen condition, and absence of cracks additionally requires adequate visible coverage.'
        assessed = BuyerRequirementAssessment.model_validate({
            'field': field, 'profile_criterion': key, 'importance': criterion.importance,
            'operator': operator, 'target': target, 'observed_value': observed, 'declared_value': declared,
            'observed_values': observed_values, 'declared_values': disclosed, 'declared_failure': declared_failure,
            'evidence_status': evidence_status, 'requirement_status': requirement_status, 'scope': scope,
            'claim_ids': [row['claim_id'] for row in field_rows if row.get('claim_id') and not row.get('evidence_id')],
            'evidence_ids': [row['evidence_id'] for row in field_rows if row.get('evidence_id')],
            'active_source_ids': [_source_id(row) for row in credible],
            'superseded_source_ids': [_source_id(row) for row in field_rows if _source_id(row) in excluded],
            'discrepancy': discrepancy, 'material_conflict': material,
            'basis': 'seller_statement' if declared_failure else
                     'image_with_seller_asserted_association' if resolved and image_support else
                     'advertised_listing' if observed is not None and scope == 'listing_attribute' else
                     'seller_statement' if observed is not None and support and not support[0].get('evidence_id') else
                     'image_with_seller_asserted_association' if observed is not None else 'unresolved',
            'reason': reason,
        })
        result = assessed.model_dump(mode='json')
        criteria.append(result)
        findings.append({**result, 'label': label,
                         'decision': 'DECLINE_ON_DISCLOSURE' if declared_failure and criterion.importance == 'required' else 'REVIEW_CONFLICT' if material else 'REVIEW_EVIDENCE'})
        if requirement_status == 'UNKNOWN' and not declared_failure:
            ambiguous = any(row.get('evidence_id') and row.get('association') == 'unknown' for row in active)
            kind = 'CONFLICT' if material else 'AMBIGUOUS_UNIT' if ambiguous else 'MISSING_SUPPORT' if declarations else 'MISSING_VALUE'
            gaps.append({'gap_id': 'gap:' + field, 'field': field, 'gap_type': kind, 'kind': kind,
                         'importance': criterion.importance, 'operator': operator, 'target': target,
                         'priority': 'P0' if criterion.importance == 'required' else 'P1',
                         'decision_impact': f'{criterion.importance} buyer criterion: {field} {operator} {target}',
                         'suppression_reason': None})
    listing_available = record.get('listing_status', 'active') == 'active'
    required = [item for item in criteria if item['importance'] == 'required']
    suitability = ('UNSUITABLE' if not listing_available or any(item['requirement_status'] == 'UNMET' or item['declared_failure'] for item in required)
                   else 'INSUFFICIENTLY_VERIFIED' if any(item['requirement_status'] == 'UNKNOWN' for item in required)
                   else 'SUITABLE')
    assessment = BuyerEvidenceAssessment.model_validate({
        'profile_ref': {'profile_id': profile.profile_id, 'revision': profile.revision},
        'listing_available': listing_available, 'suitability': suitability, 'criteria': criteria,
        'auxiliary_requirements': [],
    }).model_dump(mode='json')
    return {**assessment, 'registry_version': 'buyer_evidence_v2', 'findings': findings,
            'gaps': gaps, 'selected': [], 'suppressed': [], 'draft': '',
            'decision': 'DO_NOT_PURCHASE_ON_CURRENT_INFORMATION' if suitability == 'UNSUITABLE' else
                        'MORE_INFORMATION_NEEDED' if suitability == 'INSUFFICIENTLY_VERIFIED' else 'REVIEW_AVAILABLE_INFORMATION',
            'vision': 'preview only; automatic crack assessment is not integrated'}
