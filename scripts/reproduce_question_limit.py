import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


class NoQuestionModel(StagingModel):
    def complete(self, messages):
        response = super().complete(messages)
        return replace(response, data={**response.data, 'actions': []})


def reproduce():
    with tempfile.TemporaryDirectory() as folder:
        worker = GoalWorker(Store(folder), goal_model=GoalFixture(), planner_model=NoQuestionModel(),
            reviewer_model=StagingModel(), market=MarketFixture(), sources=FixtureSources([]))
        service = GoalService(worker)
        rows = [{'requirement_id': a, 'attribute': a, 'operator': op, 'target': value, 'evidence_kind': 'observation'}
            for a, op, value in [('battery_health_pct', 'gte', 90), ('storage_gb', 'gte', 256),
                ('carrier_unlocked', 'eq', True), ('activation_lock_disabled', 'eq', True)]]
        goal = worker.repo.create('handoff-audit', {'event_id': 'four-missing', 'request': 'A phone with four explicitly verified conditions',
            'category': 'phone', 'requirements': rows, 'is_simulated': True})
        for _ in range(100):
            if not worker.run_once():
                break
        else:
            raise RuntimeError('worker_did_not_become_idle')
        outcomes = []
        for candidate in worker.repo.candidates('handoff-audit', goal['goal_id']):
            record = service.cases.get(candidate['case_id'])
            outcomes.append({'status': record['status'], 'last_error': record['last_error'], 'pending_tasks': len(record['pending_tasks'])})
        reproduced = any(r['last_error'] == 'schema_array_limit' for r in outcomes)
        return {'issue_id': 'G01', 'status': 'KNOWN_FAILURE_REPRODUCED' if reproduced else 'NOT_REPRODUCED_REQUIRES_REVIEW',
            'fixture_only': True, 'paid_model_calls': 0, 'external_messages': 0, 'missing_requirements': 4,
            'question_binding_limit': 3, 'outcomes': outcomes, 'is_passing_acceptance': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = reproduce()
    data = json.dumps(report, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(data)
    print(data)
    raise SystemExit(1 if report['status'] == 'KNOWN_FAILURE_REPRODUCED' else 0)
