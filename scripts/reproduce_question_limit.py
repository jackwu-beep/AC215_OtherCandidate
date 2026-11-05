"""G01 acceptance: unresolved buyer requirements beyond one seller question's binding limit.

Before the fix the controller merged every gap into one prepare_seller_question, the Question contract rejected more
than three check ids (schema_array_limit) and the candidate ended in NEEDS_REVIEW with zero drafts. The fix removes the
per-question check limit; unsent drafts cover every buyer requirement that still lacks evidence within a 300-character
message each (overflow is recorded as deferred), and seller questions are reserved for exactly that key information. Fixture only: no model spend, no seller messages, no network.

Exit 0 when every scenario passes, 1 when the original failure is reproduced or any coverage check fails."""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

try:
    from inspectbeforebuy_api.investigation_questions import PENDING_TASK_LIMIT, SELLER_MESSAGE_LIMIT
except ImportError:  # pre-fix tree: the limits were literals inside the handler and the message helper
    PENDING_TASK_LIMIT, SELLER_MESSAGE_LIMIT = 3, 300
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test.test_purchase_goal_worker import GoalFixture, MarketFixture

BASE = [('battery_health_pct', 'gte', 90), ('storage_gb', 'gte', 256), ('carrier_unlocked', 'eq', True), ('activation_lock_disabled', 'eq', True)]
GAP_COUNTS = (1, 3, 4, 9, 20)


class NoQuestionModel(StagingModel):
    def complete(self, messages):
        response = super().complete(messages)
        return replace(response, data={**response.data, 'actions': []})


def requirements(count):
    rows = [{'requirement_id': a, 'attribute': a, 'operator': op, 'target': value, 'evidence_kind': 'observation'} for a, op, value in BASE[:count]]
    for index in range(len(rows), count):
        name = 'custom_check_%02d' % index
        rows.append({'requirement_id': name, 'attribute': name, 'operator': 'eq', 'target': True, 'evidence_kind': 'observation'})
    return rows


def scenario(count):
    with tempfile.TemporaryDirectory() as folder:
        worker = GoalWorker(Store(folder), goal_model=GoalFixture(), planner_model=NoQuestionModel(),
            reviewer_model=StagingModel(), market=MarketFixture(), sources=FixtureSources([]))
        service = GoalService(worker)
        goal = worker.repo.create('handoff-audit', {'event_id': 'gaps-' + str(count), 'category': 'phone', 'is_simulated': True,
            'request': 'A phone with %d explicitly verified conditions' % count, 'requirements': requirements(count)})
        for _ in range(300):
            if not worker.run_once():
                break
        else:
            raise RuntimeError('worker_did_not_become_idle')
        outcomes = []
        for candidate in worker.repo.candidates('handoff-audit', goal['goal_id']):
            record = service.cases.get(candidate['case_id'])
            order = [r['requirement_id'] for r in record['intent']['requirements']]
            ids = [next((c['check_id'] for c in record['checks'].values() if c['requirement_id'] == r), None) for r in order]
            drafts = [t for t in record['pending_tasks'] if t['kind'] == 'seller_contact' and t['status'] == 'PENDING']
            note = next((n for n in record.get('decision_reconciliation', []) if n['kind'].startswith('missing_evidence_question')), {})
            asked = [i for t in drafts for i in t['check_ids']]
            findings = {f['requirement_id']: f['requirement_status'] for f in (record.get('result') or {}).get('findings', []) if f.get('requirement_id')}
            checks = {
                'no_schema_error': record['last_error'] is None and record['status'] == 'WAITING',
                'bounded_unsent_drafts': 1 <= len(drafts) <= PENDING_TASK_LIMIT and len(record['pending_tasks']) <= PENDING_TASK_LIMIT,
                'drafts_follow_requirement_order': asked == ids[:len(asked)] and (count > 4 or asked == ids),
                'every_message_within_limit': all(len(t['text']) <= SELLER_MESSAGE_LIMIT for t in drafts),
                'draft_requires_explicit_send': all(t['requires_explicit_send_approval'] for t in drafts),
                'thresholds_preserved': bool(drafts) and 'battery health ≥ 90%' in drafts[0]['text'] and (count < 2 or 'storage ≥ 256 GB' in drafts[0]['text']),
                'deferred_recorded_not_dropped': note.get('check_ids') == ids and note.get('asked_check_ids') == asked
                    and note.get('deferred_check_ids') == ids[len(asked):]
                    and sorted(findings) == sorted(order) and all(v == 'UNKNOWN' for v in findings.values()),
                'not_marked_suitable': (record.get('result') or {}).get('suitability') != 'SUITABLE',
            }
            outcomes.append({'status': record['status'], 'last_error': record['last_error'], 'pending_tasks': len(record['pending_tasks']),
                'drafts': [{'check_ids': len(t['check_ids']), 'text_length': len(t['text']), 'origin': t.get('origin')} for t in drafts],
                'asked': len(asked), 'deferred': len(note.get('deferred_check_ids', [])), 'deferred_reasons': note.get('deferred_reasons', []),
                'checks': checks, 'passed': all(checks.values())})
        return {'missing_requirements': count, 'outcomes': outcomes, 'passed': all(o['passed'] for o in outcomes)}


def reproduce():
    scenarios = [scenario(count) for count in GAP_COUNTS]
    reproduced = any(o['last_error'] == 'schema_array_limit' for s in scenarios for o in s['outcomes'])
    passed = all(s['passed'] for s in scenarios)
    return {'issue_id': 'G01', 'status': 'KNOWN_FAILURE_REPRODUCED' if reproduced else 'FIXED_ACCEPTANCE_PASSED' if passed else 'REQUIRES_REVIEW',
        'fixture_only': True, 'paid_model_calls': 0, 'external_messages': 0, 'gap_counts': list(GAP_COUNTS),
        'limits': {'question_check_limit': None, 'seller_message_limit': SELLER_MESSAGE_LIMIT, 'pending_task_limit': PENDING_TASK_LIMIT},
        'scenarios': scenarios, 'is_passing_acceptance': passed and not reproduced,
        'regression_suite': 'test.test_goal_question_limit',
        'boundary': 'Fixture planner and fixture listings only; proves concise bounded drafts for open buyer requirements, not real seller replies or market recall.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = reproduce()
    data = json.dumps(report, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(data)
    print(data)
    raise SystemExit(0 if report['is_passing_acceptance'] else 1)
