import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.goal_allocation import allocate
from inspectbeforebuy_api.goal_candidates import priority
from inspectbeforebuy_api.goal_review import exclusion


def check(pool):
    case = json.loads((pool / 'cases.json').read_text())[0]
    goal = {'requirements': case['requirements'], 'intent': {'requirements': case['requirements']},
        'requirements_revision': 1, 'budget_scope': case['budget_scope'], 'limits': {'investigations': 3}}
    candidates = []
    hashes = {}
    for row in case['candidates']:
        path = pool / row['snapshot_file']
        hashes[row['snapshot_file']] = hashlib.sha256(path.read_bytes()).hexdigest()
        raw = json.loads(path.read_text())
        snapshot = raw.get('snapshot', raw)
        item = snapshot['item']
        candidate = {'candidate_id': item['item_id'], 'item_id': item['item_id'], 'title': item['title'],
            'snapshot': snapshot, 'requirements_revision': 1, 'status': 'DETAIL_READY'}
        candidate['priority'] = list(priority(goal, candidate)[0])
        candidates.append(candidate)
    failures = {'v1|920096937257|0', 'v1|387083076473|654606593642',
        'v1|157711335004|459168158121', 'v1|156962995173|458433114894'}
    excluded = [{'item_id': c['item_id'], 'reason': exclusion(goal, c)} for c in candidates if c['item_id'] in failures]
    assert len(excluded) == 4 and all(c['reason'] for c in excluded)
    ready = sorted([c for c in candidates if not exclusion(goal, c)], key=lambda c: c['priority'])
    selected = [{'item_id': c['item_id'], 'title': c['title'], 'allocation_reason': reason}
        for c, reason in allocate(goal, ready, candidates, 3, 2)]
    assert not failures & {c['item_id'] for c in selected}
    return {'status': 'PASS_LIMITED_OFFLINE_RECHECK', 'paid_model_calls': 0, 'candidate_count': len(candidates),
        'data_scope': 'Historical 40-listing development pool; all detail snapshots supplied, not default-budget end-to-end discovery',
        'known_hard_failures_excluded': excluded, 'first_allocation': selected, 'recommendation_recall': None,
        'recommendation_precision': None, 'real_positive_labels': 0, 'snapshot_hashes': hashes}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--pool', type=Path, default=ROOT / 'docs/evidence/reviewer-handoff-20261103/market')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = check(args.pool)
    data = json.dumps(report, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(data)
    print(data)
