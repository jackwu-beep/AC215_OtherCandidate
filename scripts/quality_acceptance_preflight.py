import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from contracts.purchase_quality import QualityCase
from inspectbeforebuy_api.simulation.quality_bundle import load_bundle, validate_splits


PROFILES = {'phone': {'development': 10, 'validation': 10, 'test': 10},
    'camera': {'development': 5, 'validation': 5, 'test': 5}}
LEDGER = ROOT / 'test/output/super-agent-v2/live/provider-budget.sqlite3'


def remaining(path=LEDGER):
    with sqlite3.connect('file:' + str(path.resolve()) + '?mode=ro', uri=True) as db:
        limit = db.execute('SELECT total_limit FROM provider_budget_policy WHERE id=1').fetchone()[0]
        used = db.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0]
    return {'authorized': limit, 'used': used, 'remaining': max(0, limit - used)}


def check(folder, category, *, expected_manifest=None, budget=None, code_root=ROOT):
    folder = Path(folder)
    checks = {'immutable_bundle': False, 'manifest_matches_reviewed_hash': False, 'independent_labels_present': False}
    cases, golds, reason = [], [], None
    try:
        cases, golds, manifest = load_bundle(folder, private=True, code_root=code_root)
        checks['immutable_bundle'] = True
        checksum = hashlib.sha256((folder / 'manifest.json').read_bytes()).hexdigest()
        checks['manifest_matches_reviewed_hash'] = bool(expected_manifest and checksum == expected_manifest)
        checks['independent_labels_present'] = bool(golds) and all(len(set(g['annotator_ids'])) >= 2 for g in golds)
    except (OSError, ValueError, KeyError) as error:
        reason = type(error).__name__ if isinstance(error, OSError) else str(error)
        if (folder / 'cases.json').exists():
            cases = [QualityCase.model_validate(c).model_dump() for c in json.loads((folder / 'cases.json').read_text())]
    selected = [c for c in cases if c['category'] == category]
    sizes = {split: sum(c['split'] == split for c in selected) for split in PROFILES[category]}
    checks['split_sizes'] = all(sizes[k] >= n for k, n in PROFILES[category].items())
    checks['marketplace_sources_only'] = bool(selected) and all(c['source_mode'] == 'marketplace_snapshot' for c in selected)
    checks['twenty_to_forty_candidates'] = bool(selected) and all(20 <= len(c['candidates']) <= 40 for c in selected)
    try:
        validate_splits(cases)
        checks['no_split_leakage'] = bool(cases)
    except ValueError:
        checks['no_split_leakage'] = False
    labels = {g['case_id']: g['labels'] for g in golds}
    tests = [c for c in selected if c['split'] in ('validation', 'test')]
    positives = {split: sum(any(r['eligibility'] == 'PASS' for r in labels.get(c['case_id'], [])) for c in tests if c['split'] == split) for split in ('validation', 'test')}
    checks['verified_positive_journeys_available'] = all(positives[split] >= max(1, PROFILES[category][split] // 2) for split in positives)
    checks['gold_covers_every_candidate'] = bool(selected) and all({r['candidate_id'] for r in labels.get(c['case_id'], [])} == {r['candidate_id'] for r in c['candidates']} for c in selected)
    checks['core_recall_is_capacity_feasible'] = bool(selected) and all(c['cohort'] != 'core' or sum(r['eligibility'] == 'PASS' for r in labels.get(c['case_id'], [])) <= min(c['limits']['investigations'], c['limits']['candidate_details']) for c in selected)
    data_ready = all(checks.values())
    budget = budget if budget is not None else remaining()
    maximum = sum(c['limits']['model_requests'] for c in tests)
    return {'scope': 'Read-only data/code/allowance preflight; no model dispatch or real quality claim', 'category': category,
        'data_ready': data_ready, 'checks': checks, 'blocked_reason': reason, 'split_counts': sizes,
        'verified_positive_goal_counts': positives, 'model_requests_dispatched': 0,
        'planned_profile_default_upper_bound': (PROFILES[category]['validation'] + PROFILES[category]['test']) * 24,
        'actual_bundle_maximum_requests': maximum, 'model_allowance': budget,
        'needs_new_model_allowance': data_ready and maximum > budget['remaining'],
        'native_run_ready': data_ready and maximum > 0 and maximum <= budget['remaining'],
        'hosted_soak_and_actual_communication': 'separate_pending_gates'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--category', choices=PROFILES, required=True)
    parser.add_argument('--expected-manifest-sha256')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = check(args.bundle, args.category, expected_manifest=args.expected_manifest_sha256)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2))
    print(json.dumps(report))
    raise SystemExit(not report['native_run_ready'])
