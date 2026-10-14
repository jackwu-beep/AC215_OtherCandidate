"""Image-scoped model signals and explicit human review, separate from device proof."""

from contracts.vision_evidence import VisionEvidenceObservation


def usable_front_image(image):
    """A known invalid/uninformative image cannot be repaired by caller labels."""
    vision = image.get('vision') or {}
    return not (vision.get('status') == 'abstained' and vision.get('reason') != 'below_validation_selected_threshold')


def screen_review_supported(row, record):
    if row.get('method') != 'buyer_image_review' or type(row.get('value')) is not bool:
        return False
    image = next((i for i in record.get('images', []) if i['image_id'] == row.get('image_id')), None)
    if image is None or image.get('view') not in ('front_screen', 'exterior'):
        return False
    if row.get('association') != 'seller_asserted_unit' or image.get('association') != 'seller_asserted_unit':
        return False
    if row.get('front_screen_confirmed') is not True or image.get('relevance') == 'unrelated' or not usable_front_image(image):
        return False
    # A visible crack needs no claim about unseen edges. Absence needs a complete front.
    return row['value'] or (row.get('sufficient_coverage') is True and image.get('coverage', 'unknown') != 'partial')


def legacy_observations(record):
    """Do not let the v1 planner mistake classifier output for observable truth."""
    images = {i['image_id']: i for i in record.get('images', [])}
    result = []
    for row in record.get('observations', []):
        if row.get('method') == 'resnet18_classifier':
            continue
        image = images.get(row.get('image_id'), {})
        if row.get('field') == 'visible_crack' and row.get('method') == 'buyer_image_review':
            if image.get('view') == 'front_screen' or row.get('front_screen_confirmed'):
                if not screen_review_supported(row, record):
                    continue
        result.append(row)
    return result


def attach_screen_signals(analysis, record):
    observations = []
    images = {i['image_id']: i for i in record.get('images', [])}
    superseded = {value for c in record.get('evidence_corrections', []) for value in c.get('superseded_ids', [])}
    for row in record.get('observations', []):
        if row.get('method') != 'resnet18_classifier':
            continue
        # Invalid historical rows are never promoted or displayed as validated predictions.
        try:
            parsed = VisionEvidenceObservation.model_validate(row).model_dump(mode='json')
        except ValueError:
            continue
        parsed['active'] = parsed['evidence_id'] not in superseded
        parsed['unit_associated'] = (row.get('association') == 'seller_asserted_unit'
                                    and images.get(row['image_id'], {}).get('association') == 'seller_asserted_unit')
        observations.append(parsed)
    active = [o for o in observations if o['active']]
    values = [o['value'] for o in active if o['status'] == 'provisional' and o['unit_associated']]
    declared = [c['value'] for c in record.get('claims', []) if c.get('field') == 'visible_crack'
                and c.get('claim_id') not in superseded and type(c.get('value')) is bool]
    disagreement = len(set(values)) > 1 or bool(values and declared and any(v != d for v in values for d in declared))
    reviewed = [o['value'] for o in record.get('observations', []) if o.get('field') == 'visible_crack'
                and o.get('evidence_id') not in superseded and screen_review_supported(o, record)]
    disagreement = disagreement or bool(values and reviewed and any(v != r for v in values for r in reviewed))
    finding = next((f for f in analysis['findings'] if f['field'] == 'visible_crack'), None)
    resolved = bool(finding and finding['requirement_status'] != 'UNKNOWN')
    status = ('NO_PREDICTIONS' if not active else 'PROVISIONAL_DISAGREEMENT' if disagreement else
              'PROVISIONAL_CRACK' if True in values else 'PROVISIONAL_NO_CRACK' if False in values else 'NEEDS_REVIEW')
    analysis['screen_vision'] = {'observations': observations, 'status': status,
        'provisional_disagreement': disagreement, 'review_needed': bool(active and not resolved),
        'independent_device_verification': False,
        'reason': 'Uncalibrated model signals require associated front-screen review; no-crack review needs adequate coverage.'}
    analysis['vision'] = 'integrated; image-scoped provisional ResNet-18 observations'
    if finding:
        finding.update(vision_status=status, vision_evidence_ids=[o['evidence_id'] for o in active],
                       vision_review_needed=bool(active and not resolved))
    if finding and not resolved and any(i.get('view') == 'front_screen' and i.get('association') == 'seller_asserted_unit'
            and i.get('relevance') == 'phone_front' and i.get('coverage') == 'full' and usable_front_image(i) for i in record.get('images', [])):
        for gap in analysis['gaps']:
            if gap['field'] == 'visible_crack' and gap['gap_type'] != 'CONFLICT':
                gap['suppression_reason'] = 'associated complete front image already supplied; buyer image review is required before a screen result'
                if gap in analysis['selected']:
                    analysis['selected'].remove(gap)
                if gap not in analysis['suppressed']:
                    analysis['suppressed'].append(gap)
        from .planner import draft_questions
        analysis['draft'] = draft_questions(analysis['selected'])
    return analysis
