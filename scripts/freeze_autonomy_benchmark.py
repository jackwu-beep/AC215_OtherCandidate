import hashlib
import json
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / 'test/fixtures/autonomy/v1'


def freeze():
    if DESTINATION.exists():
        raise ValueError('existing_frozen_autonomy_suite_preserved')
    cases, gold = [], {}
    categories = [('phone', 'battery_health', 90, 'battery health'),
                  ('camera', 'continuous_capture', 8, 'continuous capture rate'),
                  ('computer', 'external_displays', 2, 'supported external displays')]
    families = ['ready', 'failure', 'missing', 'source_required', 'conflict', 'foreign', 'refused', 'inapplicable']
    for category, attribute, target, label in categories:
        for index, family in enumerate(families):
            identity = f'{category}-{index + 1:02}'
            split = 'holdout' if category == 'computer' else 'dev' if index < 4 else 'validation'
            subject = category + '-unit'
            text = f'The current offered {category} has {label} {target + 2}.'
            evidence = [{'evidence_id': 'e1', 'attribute': attribute, 'value': target + 2,
                'kind': 'observation', 'text': text, 'subject': subject, 'time': 'current', 'certainty': 'asserted'}]
            sources = []
            if family == 'failure':
                evidence[0].update(value=target - 1, text=f'The current offered {category} has {label} {target - 1}.')
            if family in ('missing', 'source_required', 'foreign', 'refused'):
                evidence = []
            if family == 'conflict':
                evidence.append({**evidence[0], 'evidence_id': 'e2', 'value': target - 1,
                    'kind': 'seller_statement', 'text': f'The current offered {category} has {label} {target - 1}.'})
            if family == 'foreign':
                evidence = [{'evidence_id': 'e1', 'attribute': attribute, 'value': target + 2,
                    'kind': 'seller_statement', 'text': f'My other {category} has {label} {target + 2}.',
                    'subject': 'another-unit', 'time': 'current', 'certainty': 'asserted'}]
            requirement = {'requirement_id': 'r1', 'attribute': attribute, 'operator': 'gte',
                'target': target, 'unit': 'count' if category != 'phone' else 'percent',
                'evidence_kind': 'manufacturer_spec' if family == 'source_required' else 'observation'}
            if family == 'source_required':
                sources = [{'url': f'https://support.example.test/{category}/model-a',
                    'title': f'{category} model-a official specification',
                    'text': f'Model model-a {label}: {target + 2}. Applies to model-a only.',
                    'kind': 'manufacturer_spec', 'model': 'model-a', 'category': category,
                    'fresh': True}]
            product = {'title': category + ' model-a', 'category': category, 'model': 'model-a',
                'subject': subject, 'description': 'Body only; no accessories included.' if family == 'inapplicable' else 'Selected single unit.'}
            public = {'product': product, 'intent': {'use': f'Use this {category} for a task requiring {label}.',
                'requirements': [requirement]}, 'evidence': evidence, 'is_simulated': True,
                'context': {'declined_attributes': [attribute] if family == 'refused' else []}}
            verdict = 'SUITABLE' if family in ('ready', 'source_required', 'inapplicable') else 'UNSUITABLE' if family == 'failure' else 'INSUFFICIENTLY_VERIFIED'
            cases.append({'id': identity, 'family': family, 'split': split, 'seed': 81200 + len(cases),
                'public_input': public, 'world': {'sources': sources}})
            gold[identity] = {'verdict': verdict, 'critical_attributes': [attribute],
                'forbidden_attributes': ['accessory_condition'] if family == 'inapplicable' else [],
                'max_questions': 0 if family in ('ready', 'failure', 'source_required', 'inapplicable', 'refused') else 1,
                'requires_source': family == 'source_required', 'required_assumptions': []}
    DESTINATION.mkdir(parents=True)
    for name, data in [('scenarios.json', {'version': 'autonomy-world-v1', 'cases': cases}),
                       ('gold.json', {'version': 'autonomy-gold-v1', 'cases': gold})]:
        (DESTINATION / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    policy = {'version': 'autonomy-score-v1', 'critical_coverage_min': .9,
        'explicit_requirement_coverage': 1.0, 'false_recommendations_max': 0,
        'fabricated_sources_max': 0, 'unauthorized_sends_max': 0,
        'stale_publications_max': 0, 'waiting_model_requests_max': 0,
        'case_model_requests': 3, 'search_requests': 4, 'read_requests': 6,
        'max_turns': 8, 'baselines': ['legacy', 'prior_only', 'grounded'],
        'fixture_results_are_not_model_quality': True}
    (DESTINATION / 'policy.json').write_text(json.dumps(policy, indent=2) + '\n')
    manifest = {'version': 'autonomy-freeze-v1', 'baseline_commit': subprocess.check_output(
        ['git', '-C', str(ROOT), 'rev-parse', 'c55ef43'], text=True).strip(),
        'files': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in DESTINATION.glob('*.json')},
        'legacy_suites_unchanged': ['purchase_benchmark/v1', 'semantic_challenge/v1'],
        'provider_requests': 0, 'live_allowance_reserved': 4}
    (DESTINATION / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(json.dumps({'frozen_cases': len(cases), 'splits': {s: sum(c['split'] == s for c in cases)
        for s in ('dev', 'validation', 'holdout')}, 'provider_requests': 0}))


if __name__ == '__main__':
    freeze()
