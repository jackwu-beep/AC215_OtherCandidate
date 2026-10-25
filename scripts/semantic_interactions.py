import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.agent.service import PurchaseExecutor
from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.simulation import PurchaseAgentAdapter
from inspectbeforebuy_api.simulation.adapter import AdvanceLimits
from inspectbeforebuy_api.simulation.benchmark import materialize_images, load_suite
from scripts.replay_semantic_verifier import ReplayModel, rule_choose
from scripts.semantic_coverage import CoverageModel, LOCK as COVERAGE_LOCK
from inspectbeforebuy_api.semantic_verifier import messages, sha
from scripts.simulate_purchase import preflight

SPEC = ROOT / 'test/fixtures/semantic_coverage/v1/interactions.json'
LOCK = SPEC.with_name('interactions-lock.json')
BASE = ROOT / 'test/output/semantic-coverage-v1'


def read_spec():
    lock = json.loads(LOCK.read_text())
    if hashlib.sha256(SPEC.read_bytes()).hexdigest() != lock['suite_sha256']:
        raise ValueError('interaction inputs changed')
    return json.loads(SPEC.read_text()), lock


def received(database):
    result = {}
    with sqlite3.connect('file:' + str(Path(database).resolve()) + '?mode=ro', uri=True) as db:
        for call, payload in db.execute("SELECT id,payload FROM agent_audit WHERE tool='model.semantic_verifier' AND status='SUCCEEDED'"):
            row = json.loads(payload)
            text = json.loads(row['messages'][-1]['content'])['text']
            result[hashlib.sha256(text.encode()).hexdigest()] = {'text': text, 'response': row['output']['raw_review'],
                'origin': 'received_provider_response', 'original_request_id': row['output']['provider_request_id'],
                'source_database': str(database), 'source_call_id': call}
    return result


def run(root, name, model, spec):
    if root.exists():
        raise ValueError('existing interaction evidence is preserved')
    public = materialize_images(copy.deepcopy(spec['base_public_input']), ROOT)
    public['listing_id'] = 'interaction-' + name
    observations = []
    with PurchaseAgentAdapter(root, model) as adapter:
        case = adapter.start_case(public)
        counter = 0

        def snap(stage):
            state = adapter.observe(case)
            result = state['run']['current_result'] or {}
            item = {'stage': stage, 'run_id': case, 'revision': state['record']['revision'],
                'result_id': result.get('result_id'), 'fresh': state['run']['result_fresh'],
                'verdict': result.get('suitability'), 'findings': result.get('findings'),
                'lifecycle': state['run']['lifecycle'], 'pending': state['run']['pending_tasks']}
            observations.append(item)
            print(json.dumps({'interaction': name, **item}, ensure_ascii=False), flush=True)
            return state

        def event(kind, payload):
            nonlocal counter
            counter += 1
            state = adapter.observe(case)
            payload = {**payload, 'event_id': name + ':' + str(counter),
                'expected_revision': state['run']['revision'] if kind == 'decision' else state['record']['revision']}
            body = {'kind': kind, 'actor': 'simulated_seller' if kind == 'seller_evidence' else 'simulated_buyer', 'payload': payload}
            result = adapter.apply_event(case, body)
            trace = adapter.export_trace(case)
            assert adapter.apply_event(case, body) == result
            assert adapter.export_trace(case) == trace
            return result

        def advance():
            result = adapter.advance(case, AdvanceLimits(max_model_calls=2))
            assert result['stop_reason'] != 'execution_failed', result
            return result

        if name in ('positive', 'invalidation'):
            event('seller_evidence', {'message': spec['positive_message']})
            advance()
            state = snap('suitable')
            assert state['run']['result_fresh'] and state['run']['current_result']['suitability'] == 'SUITABLE'
            assert state['run']['current_result']['findings'][0]['evidence_status'] == 'SUPPORTED'
            if name == 'positive':
                event('decision', {'decision': 'purchased'})
                assert snap('purchased')['run']['lifecycle'] == 'PURCHASED'
            else:
                previous = state['run']['current_result']['result_id']
                event('seller_evidence', {'message': spec['update_message']})
                state = snap('recommendation_invalidated')
                assert not state['run']['result_fresh'] and state['run']['current_result']['result_id'] == previous
                advance()
                state = snap('automatically_reassessed')
                assert state['run']['result_fresh'] and state['run']['current_result']['result_id'] != previous
                assert state['run']['current_result']['suitability'] == 'INSUFFICIENTLY_VERIFIED'
                assert state['run']['current_result']['findings'][0]['evidence_status'] == 'CONFLICTING'
        else:
            event('seller_evidence', {'message': spec['update_message']})
            advance()
            state = snap('conflict')
            assert state['run']['current_result']['suitability'] == 'INSUFFICIENTLY_VERIFIED'
            task = next(t for t in state['run']['pending_tasks'] if t['kind'] == 'manual_send')
            event('sent', {'request_id': task['request_id'], 'mode': 'simulation', 'confirmation': True})
            assert not snap('send_invalidated_result')['run']['result_fresh']
            advance()
            state = snap('waiting_for_second_reply')
            assert [t['kind'] for t in state['run']['pending_tasks']] == ['seller_reply']
            trace = adapter.export_trace(case)
            idle = adapter.advance(case)
            assert idle['worker_steps'] == 0 and idle['model_calls'] == 0 and adapter.export_trace(case) == trace
            adapter.restart(case)
            event('seller_evidence', {'message': spec['positive_message'], 'request_id': task['request_id'], 'images': public['images']})
            assert not snap('second_evidence_invalidated_result')['run']['result_fresh']
            advance()
            state = snap('conflict_resolved')
            finding = state['run']['current_result']['findings'][0]
            assert state['run']['current_result']['suitability'] == 'SUITABLE'
            assert finding['declared_value'] == 92 and finding['observed_value'] == 92
            assert finding['evidence_status'] == 'SUPPORTED'
            event('decision', {'decision': 'purchased'})
            assert snap('purchased')['run']['lifecycle'] == 'PURCHASED'
        adapter.restart(case)
        print(json.dumps({'interaction': name, 'passed': True, 'database': str(root / 'tracking.sqlite3'),
            'model_audits': [{'tool': c['tool'], 'status': c['status'], 'output': c.get('output')}
                for c in adapter.export_trace(case)['calls'] if c['tool'].startswith('model.')]}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('live-positive', 'replay'))
    parser.add_argument('--root', type=Path)
    parser.add_argument('--agent-ref', required=True)
    args = parser.parse_args()
    spec, lock = read_spec()
    load_suite(verify_runtime=True, agent_ref=args.agent_ref)
    print(json.dumps({'mode': args.mode, 'agent_ref': args.agent_ref,
        'interaction_suite_sha256': lock['suite_sha256']}, ensure_ascii=False), flush=True)
    if args.mode == 'live-positive':
        baseline = json.loads(COVERAGE_LOCK.read_text())
        semantic_path = 'services/api/src/inspectbeforebuy_api/semantic_verifier.py'
        if hashlib.sha256((ROOT / semantic_path).read_bytes()).hexdigest() != baseline['agent_files'][semantic_path]:
            raise ValueError('frozen semantic verifier changed')
        if sha(messages({'message': 'public input'}, {'context': {'inventory': 'single'}})[0]['content']) != baseline['system_prompt_hash']:
            raise ValueError('frozen prompt changed')
        budget_path = BASE / 'provider-budget.sqlite3'
        budget = ProviderBudget(budget_path, limit=36)
        if not budget.remaining:
            raise ValueError('no authorized call remains for the positive interaction')
        settings = ModelSettings.from_env()
        if {k: getattr(settings, k) for k in baseline['model_config']} != baseline['model_config']:
            raise ValueError('model configuration changed')
        model = JsonModel(settings)
        preflight(model)
        os.environ.update(IBB_PROVIDER_BUDGET_DB=str(budget_path), IBB_PROVIDER_BUDGET_ROUND='auto')
        run(BASE / 'positive-live', 'positive', CoverageModel(model, budget, 'interaction:positive'), spec)
        return
    source = BASE / 'positive-live/tracking.sqlite3'
    if not source.exists():
        raise ValueError('positive live response must exist before semantic response replay')
    rows = received(source)
    rows.update(received(ROOT / lock['source_88_database']))
    model = ReplayModel(rows, 'original')
    if not args.root:
        parser.error('replay requires a fresh root')
    with patch.object(JsonModel, '_complete', side_effect=AssertionError('provider forbidden in interaction replay')):
        with patch.object(PurchaseExecutor, 'choose', rule_choose):
            for name in spec['scenarios']:
                run(args.root / name, name, model, spec)
    print('ALL INTERACTIONS PASS; REPLAY ADDED ZERO PROVIDER REQUESTS')


if __name__ == '__main__':
    main()
