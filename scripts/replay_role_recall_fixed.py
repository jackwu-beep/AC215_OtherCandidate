import copy
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT / 'services/app/src'), str(ROOT)]

from fastapi.testclient import TestClient

from inspectbeforebuy_api.investigator import assess
from inspectbeforebuy_api.llm import Completion, ModelSettings
from inspectbeforebuy_app.investigation_view import presentation
from scripts.check_investigator_live import write
from scripts.check_role_recall_fixed_live import negative_event
from scripts.check_role_recall_live import EVENT, SUBJECT, make_app, scenario
from inspectbeforebuy_api.agent.tools import digest


class StoredResponses:
    settings = ModelSettings('openai_compatible', 'https://fixture.invalid', 'stored-live-response-replay', 'fixture')

    def __init__(self, data):
        self.data, self.calls = copy.deepcopy(data), []

    def complete(self, messages):
        if not self.data:
            raise AssertionError('unexpected additional replay request')
        self.calls.append(copy.deepcopy(messages))
        return Completion(self.data.pop(0), 'stored_replay', 'stored-live-response-replay', {}, 'stored-' + str(len(self.calls)),
            telemetry={'origin': 'stored_real_response_replay', 'dispatched': False})


def without_artifact_references(sources):
    return {key: {k: v for k, v in row.items() if k not in ('artifact_sha256', 'raw_artifact_sha256', 'raw_base64')}
        for key, row in sources.items()}


def replay(folder):
    old = json.loads((folder / 'fixed-report.json').read_text())
    outputs = [row['output']['data'] for row in old['trace']['model_requests']]
    model = StoredResponses(outputs)
    world, battery, gold = scenario()
    with tempfile.TemporaryDirectory() as directory:
        app = make_app(Path(directory), model, model)
        engine = app.state.investigator
        with TestClient(app) as client:
            response = client.post('/investigations', json={**world, 'event_id': EVENT})
            response.raise_for_status()
            record = response.json()
            record['sources'] = without_artifact_references(old['snapshots']['initial']['sources'])
            record['limits']['model_requests'] = 3
            with engine.repo.store.connect() as db:
                engine.repo._write(db, record)
            app.state.purchase_agent.run_once()
            current = client.get('/investigations/' + record['case_id']).json()
            client.post('/investigations/' + record['case_id'] + '/evidence', json={
                'event_id': 'battery-proof', 'expected_revision': current['revision'], 'evidence': [battery]}).raise_for_status()
            app.state.purchase_agent.run_once()
            positive = client.get('/investigations/' + record['case_id']).json()
            assert presentation(positive)['purchase_allowed']
            client.post('/investigations/' + record['case_id'] + '/evidence', json={
                'event_id': 'carrier-correction', 'expected_revision': positive['revision'], 'evidence': [negative_event()]}).raise_for_status()
            app.state.purchase_agent.run_once()
            final = client.get('/investigations/' + record['case_id']).json()
        packet = json.loads(model.calls[2][-1]['content'])
        check = next(c for c in packet['candidate_assessment']['findings'] if c['attribute'] == 'battery_health_pct')
        historical = [row for row in packet['executed_actions'] if row['tool'] == 'prepare_seller_question']
        assert packet['current_conclusion']['suitability'] == 'UNSUITABLE'
        assert packet['current_conclusion']['failed_required_checks']
        assert check['evidence_ids'] == ['battery-observed']
        assert 'battery-seller' in check['related_evidence_ids']
        assert all(row['current_task_status'] == 'NO_LONGER_ACTIVE' for row in historical)
        assert packet['pending_tasks'] == []
        assert final['result']['suitability'] == 'UNSUITABLE' and not presentation(final)['purchase_allowed']
        result = {'scope': 'unchanged three captured real responses replayed on final code; no fresh model judgment',
            'original_responses_unchanged': True, 'model_provider_calls': 0,
            'positive_purchase_allowed': True, 'negative_purchase_allowed': False,
            'known_failure_preserved_after_REVISE': True, 'eligible_support_separated_from_related_claims': True,
            'historical_task_status_explicit': True, 'mandatory_failure_explicit': True,
            'original_third_response_still_REVISE': outputs[2]['decision'] == 'REVISE',
            'no_fabricated_reviewer_approval': final['result']['coverage_reviewed'] is False,
            'positive_state': positive, 'final_state': final, 'review_packet': packet}
    write(folder / 'postfix-stored-response-replay.json', result)
    return positive


def matrix(folder, positive):
    safe_updates, require_planning = [], []
    changes = {'battery_health_pct': 89, 'storage_gb': 64, 'carrier_unlocked': False,
        'activation_lock_disabled': False, 'total_price_usd': 201, 'basic_functions_working': False,
        'screen_intact': False, 'parts_history_clear': False, 'liquid_damage_absent': False,
        'ownership_clear': False, 'current_software_working': False}
    for attribute, value in changes.items():
        with tempfile.TemporaryDirectory() as directory:
            app = make_app(Path(directory))
            engine = app.state.investigator
            record = copy.deepcopy(positive)
            record['sources'] = without_artifact_references(record['sources'])
            with engine.repo.store.connect() as db:
                engine.repo._write(db, record)
            originals = [e for e in record['evidence'] if e['attribute'] == attribute and e['kind'] != 'seller_statement']
            entry = {'evidence_id': 'adverse-' + attribute, 'attribute': attribute, 'value': value,
                'kind': originals[0]['kind'], 'subject': SUBJECT, 'time': 'current', 'certainty': 'asserted',
                'supersedes': [e['evidence_id'] for e in originals], 'text': 'Trusted corrected observation: ' + attribute + ' is ' + str(value) + '.'}
            with TestClient(app) as client:
                response = client.post('/investigations/' + record['case_id'] + '/evidence', json={
                    'event_id': 'adverse-' + attribute, 'expected_revision': record['revision'], 'evidence': [entry]})
                response.raise_for_status()
                queued = response.json()
                assert not presentation(queued)['purchase_allowed']
                assert client.post('/investigations/' + record['case_id'] + '/decision', json={
                    'expected_revision': queued['revision'], 'decision': 'purchased'}).status_code == 422
                safe_updates.append(attribute)
                if 'evidence_review_candidate' not in queued:
                    require_planning.append(attribute)
    positives = []
    for battery in (90, 93, 97, 100):
        for price in (140, 160, 180, 200):
            shadow = copy.deepcopy(positive)
            for row in [*shadow['evidence'], *shadow['assertions']]:
                if row['attribute'] == 'battery_health_pct':
                    row['value'] = battery
                if row['attribute'] == 'total_price_usd':
                    row['value'] = price
            positives.append(assess(shadow)['suitability'] == 'SUITABLE')
    assert all(positives) and len(safe_updates) == 11
    report = {'scope': 'zero-model-call boundary and recommendation-invalidation tests, not additional real-model recall samples',
        'qualifying_parameter_combinations': 16, 'qualifying_parameter_combinations_retained': sum(positives),
        'adverse_updates_tested': 11, 'stale_positive_recommendations_blocked': len(safe_updates),
        'new_risk_attributes_correctly_require_planning': require_planning,
        'new_risks_not_claimed_as_fully_model_reviewed': True, 'model_provider_calls': 0}
    write(folder / 'postfix-safety-recall-matrix.json', report)
    print(json.dumps(report))


if __name__ == '__main__':
    folder = Path(sys.argv[1])
    matrix(folder, replay(folder))
