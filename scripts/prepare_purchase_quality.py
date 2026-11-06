import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from contracts.purchase_quality import QualityCase
from inspectbeforebuy_api.simulation.quality_bundle import annotation_csv, artifact, freeze_bundle, merge_annotations, read_annotations
from inspectbeforebuy_api.simulation.quality_review import copy_evidence, load_snapshot, price_text, source_record


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['templates', 'freeze'])
    parser.add_argument('--pool', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--annotator-a')
    parser.add_argument('--annotator-b')
    parser.add_argument('--developer-id', action='append', default=[])
    parser.add_argument('--adjudicator')
    parser.add_argument('--attest-independent', action='store_true')
    args = parser.parse_args()
    cases = [QualityCase.model_validate(c).model_dump() for c in json.loads((args.pool / 'cases.json').read_text())]
    if args.mode == 'templates':
        args.output.mkdir(parents=True, exist_ok=False)
        for case in cases:
            for name in ('a', 'b', 'adjudication'):
                (args.output / (case['case_id'] + '-' + name + '.csv')).write_text(annotation_csv(case))
        cards = []
        for case in cases:
            cards.extend([case['case_id'], case['request'], 'budget_scope: ' + case['budget_scope'], 'requirements: ' + json.dumps(case['requirements']), 'confirmed comparison order: ' + json.dumps(case['value_priorities']), ''])
            for row in case['candidates']:
                snap = load_snapshot(args.pool,row)
                item = snap.get('item', {})
                cards.extend(['candidate: ' + row['candidate_id'], 'source_id: listing:' + row['candidate_id'],
                    'snapshot_sha256: ' + row['snapshot_sha256'], 'snapshot: ' + row['snapshot_file'],
                    'listing: ' + str(snap.get('raw', {}).get('itemWebUrl', '')), 'title: ' + str(item.get('title', '')),
                    'advertised_facts: ' + json.dumps(item.get('listing_facts', {})),
                    price_text(source_record(case,row,snap)['price_evidence']),
                    'listing_created_at: '+str(snap.get('raw',{}).get('itemCreationDate','unknown')),
                    'availability: '+json.dumps(snap.get('raw',{}).get('estimatedAvailabilities',[])),
                    'seller/platform text, not independent physical verification:', item.get('description', ''), '\n'])
                for event in copy_evidence(args.pool,case,row,args.output):
                    cards.extend(['supplemental_source: '+event['source_id'],'available_after_seconds: '+str(event['available_after_seconds']),
                        'original_artifact: '+event['review_file'],'artifact_sha256: '+event['artifact_sha256'],
                        'source_observations_to_verify: '+json.dumps(event['observations']), 'Review the original artifact and unit binding; supplied observations are not the gold label.',''])
        (args.output / 'review.txt').write_text('\n'.join(cards))
        (args.output / 'protocol.txt').write_text('Two independent reviewers complete their own CSV without viewing agent output or each other. Eligibility is PASS, FAIL or UNKNOWN. Missing actual-unit evidence stays UNKNOWN. A seller or listing claim cannot satisfy an observation requirement. worth_investigating is true or false. value_grade is 1..3 only for verified PASS, 0 for FAIL, blank for UNKNOWN. source_ids are semicolon-separated IDs from review.txt or the frozen evidence schedule. Every label needs a reason. Disagreements require a distinct adjudicator. Names and independence are explicit attestations, not authenticated identity proof. Do not contact a seller or claim an inspection from this packet. Keep the private gold outside the agent inputs.\n')
        print(json.dumps({'templates': len(cases) * 3, 'real_model_requests': 0, 'review_cards': 'review.txt'}))
    else:
        if not args.annotator_a or not args.annotator_b or not args.attest_independent:
            parser.error('two named independent annotators and their explicit attestation are required')
        golds = []
        for case in cases:
            sheets = [read_annotations(args.pool / 'annotations' / (case['case_id'] + '-' + label + '.csv'), case['case_id'], person,
                attests_independent=True) for label, person in [('a', args.annotator_a), ('b', args.annotator_b)]]
            adjudication = read_annotations(args.pool / 'annotations' / (case['case_id'] + '-adjudication.csv'), case['case_id'], args.adjudicator,
                attests_independent=True) if args.adjudicator else None
            golds.append(merge_annotations(case, sheets, adjudication=adjudication, developer_ids=args.developer_id))
        print(json.dumps(freeze_bundle(args.pool, args.output, cases, golds, code_root=ROOT)))
