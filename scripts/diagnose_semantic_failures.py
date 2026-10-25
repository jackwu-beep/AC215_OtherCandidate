import argparse
import json
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[1]


def classify(record, calls, issues):
    models = [c for c in calls if c['tool'] == 'model.semantic_verifier']
    if not models:
        return 'EXTRACTION_NOT_EXECUTED'
    if models[-1]['status'] in ('REJECTED', 'UNKNOWN'):
        return 'VERIFIER_REJECTED_OR_UNKNOWN'
    if any(i['kind'] in ('finding_declared_value', 'capability_context') for i in issues):
        supported = [r for r in record['replies'] if r.get('semantic_review', {}).get('status') in ('SUPPORTED', 'VERIFIED')]
        if not supported:
            return 'VERIFIER_NOT_APPLIED'
        for issue in issues:
            if issue['kind'] not in ('finding_declared_value', 'capability_context'):
                continue
            key = 'claims' if issue['kind'] == 'finding_declared_value' else 'capabilities'
            expected = any(f['field'] == issue['field'] and f['value'] == issue['expected']
                           for r in supported for f in r['semantic_review'].get(key, []))
            if not expected:
                return 'EXTRACTION_SEMANTIC_MISMATCH'
        return 'WRITEBACK_FAILURE'
    return 'ASSESSMENT_OR_ACTION'


def diagnose(root):
    with sqlite3.connect(root / 'benchmark.sqlite3') as db:
        rows = [json.loads(r[0]) for r in db.execute('SELECT payload FROM episodes ORDER BY id')]
    findings = []
    for row in rows:
        if row['score']['passed']:
            continue
        path = root / 'cases' / row['id'] / 'tracking.sqlite3'
        with sqlite3.connect(path) as db:
            record = json.loads(db.execute('SELECT payload FROM trackers').fetchone()[0])
            calls = [{'call_id': r[0], 'tool': r[1], 'status': r[2], **json.loads(r[3])}
                     for r in db.execute('SELECT id,tool,status,payload FROM agent_audit')]
        facts = record['analysis']['findings'][0]
        reviews = [{'reply_id': r['reply_id'], 'status': r.get('semantic_review', {}).get('status', 'NO_REVIEW')}
                   for r in record['replies']]
        findings.append({'case': row['id'], 'family': row['family'], 'stage': classify(record, calls, row['score']['issues']),
            'source_database': str(path.relative_to(ROOT)), 'reviews': reviews,
            'model_audits': [{'call_id': c['call_id'], 'status': c['status']} for c in calls if c['tool'] == 'model.semantic_verifier'],
            'raw_reply_battery_values': [c['value'] for c in record['claims'] if c['field'] == 'battery_capacity_pct' and c.get('source_id') != 'listing'],
            'effective_declared_value': facts['declared_value'], 'access': record['context']['access'],
            'issues': [{k: v for k, v in i.items() if k in ('kind', 'field', 'expected', 'actual')} for i in row['score']['issues']]})
    return findings


def main():
    parser = argparse.ArgumentParser(description='Attribute failures from existing SQLite traces without providers or reassessment')
    parser.add_argument('--root', type=Path, default=ROOT / 'test/output/semantic-verifier-acceptance-challenge-offline')
    args = parser.parse_args()
    rows = diagnose(args.root.resolve())
    for row in rows:
        print(json.dumps(row, ensure_ascii=False))
    print('FAILED CASES', len(rows), 'PROVIDER REQUESTS 0')


if __name__ == '__main__':
    main()
