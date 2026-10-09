import copy
import hashlib
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from contracts.models import EvidenceBundle

DEST = ROOT / 'test/fixtures/golden_v1'


def write_json(name: str, data: dict) -> None:
    (DEST / name).write_text(json.dumps(data, indent=2, sort_keys=True) + '\n')


def source(name: str, media: str) -> dict:
    path = DEST / name
    return {'source_id': path.stem, 'path': str(path.relative_to(ROOT)),
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'media_type': media,
            'origin': 'team_created', 'is_simulated': True,
            'attribution': 'InspectBeforeBuy team-created synthetic contract fixture; not a real listing or device'}


def locator(source_id: str, span: dict | None = None, bbox: dict | None = None) -> dict:
    return {'source_id': source_id, 'json_pointer': '/description' if span else None, 'text_span': span, 'bbox': bbox}


def picture(name: str, heading: str, lines: list[str]) -> dict:
    image = Image.new('RGB', (720, 960), '#f3f4f6')
    draw = ImageDraw.Draw(image)
    draw.text((30, 30), 'SYNTHETIC CONTRACT FIXTURE', fill='black', font=ImageFont.load_default(size=30))
    draw.rounded_rectangle((50, 130, 670, 820), radius=35, outline='black', width=5, fill='white')
    draw.text((80, 180), heading, fill='black', font=ImageFont.load_default(size=38))
    for index, line in enumerate(lines):
        draw.text((80, 280 + index * 80), line, fill='black', font=ImageFont.load_default(size=30))
    draw.text((30, 890), 'No real device identity or condition verified', fill='black', font=ImageFont.load_default(size=24))
    image.save(DEST / f'{name}.png')
    return {'image_id': name, 'source_id': name, 'view_type': name if name in ('front_screen', 'back', 'device_info') else 'battery_settings',
            'width': 720, 'height': 960}


def result(status: str, requirement: str, value: int | None = None, evidence: list | None = None, claims: list | None = None) -> dict:
    return {'field': 'battery_capacity_pct', 'scope': 'staged_device_attribute', 'operator': 'gte',
            'target': {'field': 'battery_capacity_pct', 'value': 90},
            'observed': None if value is None else {'field': 'battery_capacity_pct', 'value': value},
            'evidence_status': status, 'requirement_status': requirement,
            'evidence_ids': evidence or [], 'claim_ids': claims or [],
            'reason': 'Hand-authored expected contract output; OCR and verifier have not run'}


def main() -> None:
    if DEST.exists():
        raise SystemExit(f'{DEST} already exists; frozen fixtures are not overwritten')
    DEST.mkdir(parents=True)
    description = 'Synthetic sale: iPhone 14 Pro, 256 GB. Battery health and lock status are not provided.'
    raw = {'title': 'Synthetic iPhone listing', 'description': description,
           'asking_price': {'amount_minor': 45000, 'currency': 'USD'}}
    write_json('listing_raw.json', raw)
    conflict_raw = {**raw, 'description': description + ' Seller reports maximum capacity 95%.'}
    write_json('listing_conflict_raw.json', conflict_raw)
    (DEST / 'guideline.txt').write_text('Synthetic test guideline: inspect Maximum Capacity in battery settings. This text is not evidence of a particular phone.\n')
    images = [picture('front_screen', 'Front illustration', ['Screen outline only', 'No crack inference has run']),
              picture('back', 'Back illustration', ['Camera outline only']),
              picture('device_info', 'Device information', ['Model: iPhone 14 Pro', 'Capacity: 256 GB'])]
    battery_images = {}
    for scenario, line in (('87', 'Maximum Capacity: 87%'), ('92', 'Maximum Capacity: 92%'), ('unreadable', 'Maximum Capacity: [unreadable]')):
        battery_images[scenario] = picture('battery_' + scenario, 'Battery settings', ['Status bar charge: 42%', line])
        write_json('reply_' + scenario + '.json', {'message': 'Battery settings image attached.'})
    sources = [source(p.name, 'image/png' if p.suffix == '.png' else 'text/plain' if p.suffix == '.txt' else 'application/json')
               for p in sorted(DEST.iterdir())]
    bundle = {'bundle_id': 'golden_before', 'revision': 1, 'parent_bundle_id': None,
              'listing': {'listing_id': 'golden_phone', 'snapshot_version': 'listing_golden_v1', 'source_id': 'listing_raw',
                          **raw, 'images': images, 'is_simulated': True},
              'buyer_requirements': {'model': 'iPhone 14 Pro', 'minimum_storage_gb': 256, 'minimum_battery_capacity_pct': 90,
                                     'budget': {'amount_minor': 50000, 'currency': 'USD'}, 'require_carrier_unlocked': True,
                                     'require_activation_lock_off': True, 'require_no_visible_crack': True},
              'sources': sources, 'seller_claims': [], 'text_evidence': [], 'visual_evidence': [], 'guidelines': [],
              'replies': [], 'results': [result('UNKNOWN', 'UNKNOWN')], 'errors': []}
    for field, value, quote in (('model', 'iPhone 14 Pro', 'iPhone 14 Pro'), ('storage_gb', 256, '256 GB')):
        start = description.index(quote)
        bundle['seller_claims'].append({'claim_id': 'claim_' + field, 'listing_id': 'golden_phone', 'fact': {'field': field, 'value': value},
            'source': locator('listing_raw', {'start': start, 'end': start + len(quote), 'quote': quote}),
            'extractor_version': 'fixture_claims_v1', 'is_simulated': True})
    bundle['visual_evidence'] = [{'kind': 'visual_evidence', 'evidence_id': 'visual_abstain', 'listing_id': 'golden_phone',
        'image_id': 'front_screen', 'source': locator('front_screen'), 'finding': 'abstain', 'scope': 'image',
        'model_score': None, 'score_type': None, 'model_version': None, 'dataset_version': None,
        'abstain_reason': 'Synthetic illustration; no trained model has run', 'execution_mode': 'fixture', 'is_simulated': True}]
    bundle['guidelines'] = [{'kind': 'guideline', 'passage_id': 'guideline_synthetic', 'source': locator('guideline'),
        'url': 'https://example.invalid/synthetic-guideline', 'title': 'Synthetic guideline for type separation test',
        'text': (DEST / 'guideline.txt').read_text(), 'corpus_version': 'synthetic_contract_v1', 'is_simulated': True}]
    cases = {'before': bundle}
    conflict = copy.deepcopy(bundle)
    conflict['bundle_id'] = 'golden_conflict_before'
    conflict['listing'].update(conflict_raw)
    conflict['listing']['source_id'] = 'listing_conflict_raw'
    conflict['listing']['snapshot_version'] = 'listing_conflict_golden_v1'
    for claim in conflict['seller_claims']:
        claim['source']['source_id'] = 'listing_conflict_raw'
    quote = 'maximum capacity 95%'
    start = conflict_raw['description'].index(quote)
    conflict['seller_claims'].append({'claim_id': 'claim_battery95', 'listing_id': 'golden_phone',
        'fact': {'field': 'battery_capacity_pct', 'value': 95},
        'source': locator('listing_conflict_raw', {'start': start, 'end': start + len(quote), 'quote': quote}),
        'extractor_version': 'fixture_claims_v1', 'is_simulated': True})
    cases['conflict_before'] = conflict
    for scenario, parent in (('87', bundle), ('92', bundle), ('unreadable', bundle), ('conflict87', conflict)):
        image_key = '87' if scenario == 'conflict87' else scenario
        after = copy.deepcopy(parent)
        after.update(bundle_id='golden_after_' + scenario, revision=2, parent_bundle_id=parent['bundle_id'])
        attachment = battery_images[image_key]
        after['listing']['images'].append(attachment)
        after['replies'] = [{'reply_id': 'seller_reply_' + scenario, 'listing_id': 'golden_phone', 'conversation_id': 'conversation_' + scenario,
            'in_reply_to': 'question_battery', 'source_id': 'reply_' + image_key, 'message': 'Battery settings image attached.',
            'attachments': [attachment], 'is_simulated': True}]
        if image_key != 'unreadable':
            evidence_id = 'ocr_expected_' + image_key
            after['text_evidence'] = [{'kind': 'text_evidence', 'evidence_id': evidence_id, 'listing_id': 'golden_phone',
                'fact': {'field': 'battery_capacity_pct', 'value': int(image_key)},
                'source': locator(attachment['source_id'], bbox={'x': 75, 'y': 355, 'width': 580, 'height': 55}),
                'method': 'ocr', 'scope': 'staged_device_attribute', 'association': 'staged_fixture',
                'producer_version': 'fixture_expected_ocr_v1', 'execution_mode': 'fixture', 'is_simulated': True}]
            after['results'] = [result('CONFLICTING', 'UNKNOWN', evidence=[evidence_id], claims=['claim_battery95']) if scenario == 'conflict87'
                                else result('SUPPORTED', 'UNMET' if scenario == '87' else 'MET', int(image_key), [evidence_id])]
        cases['after_' + scenario] = after
    for name, case in cases.items():
        model = EvidenceBundle.model_validate(case)
        write_json(name + '.json', model.model_dump(mode='json'))
    write_json('expected_assertions.json', {
        'scope': 'hand-authored contract expectations, not executed OCR or verifier output',
        'cases': {'before': ['UNKNOWN', 'UNKNOWN', None], 'conflict_before': ['UNKNOWN', 'UNKNOWN', None],
                  'after_87': ['SUPPORTED', 'UNMET', 87], 'after_92': ['SUPPORTED', 'MET', 92],
                  'after_unreadable': ['UNKNOWN', 'UNKNOWN', None], 'after_conflict87': ['CONFLICTING', 'UNKNOWN', None]}})
    print(f'{len(cases)} golden bundles and six synthetic images created')


if __name__ == '__main__':
    main()
