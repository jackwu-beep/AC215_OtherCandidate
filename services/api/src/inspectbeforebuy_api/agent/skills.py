"""Versioned procedures shared by the constrained planner and trace viewer."""
import hashlib
import json

SKILLS = {
    'battery_inspection': {'fields': ['battery_capacity_pct'],
        'procedure': 'Reuse readable maximum-capacity OCR; establish offered-unit association; compare threshold; request better evidence only for unresolved facts.'},
    'carrier_lock_inspection': {'fields': ['carrier_lock'],
        'procedure': 'Read carrier-lock settings, keep activation lock separate, reuse associated OCR.'},
    'screen_inspection': {'fields': ['visible_crack'],
        'procedure': 'Reuse complete associated front images. Model signals remain provisional; consolidate only the indispensable visual review.'},
    'identity_purchase_total': {'fields': ['model', 'storage_gb', 'asking_price_plus_shipping'],
        'procedure': 'Use selected-variant identity and fixed USD price plus known shipping; retain taxes separately.'},
    'conflict_outreach': {'fields': [],
        'procedure': 'Recognize attributable current seller updates; preserve source history and image evidence; ask only material unresolved questions.'},
}
SKILL_VERSION = 'purchase-skills-v1'
SKILL_HASH = hashlib.sha256(json.dumps(SKILLS, sort_keys=True).encode()).hexdigest()


def applicable_skills(record):
    fields = {f['field'] for f in record['analysis']['findings']}
    return [{'name': name, 'version': SKILL_VERSION, 'content_hash': SKILL_HASH, **spec}
            for name, spec in SKILLS.items() if not spec['fields'] or fields.intersection(spec['fields'])]
