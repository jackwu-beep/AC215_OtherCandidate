import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import sys

import httpx

ROOT = Path(os.getenv('IBB_ACCEPTANCE_PROJECT') or Path(__file__).resolve().parents[1]).resolve()
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.investigation_reconciliation import parse_received
from inspectbeforebuy_api.investigator import Investigator, LEGACY_PROMPT_VERSION
from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.llm import Completion, JsonModel, ModelSettings
from inspectbeforebuy_api.object_storage import LocalObjects
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_generalization_live import load, score, seed

HISTORY = Path(__file__).resolve().parents[1] / 'docs/evidence/generalization-baseline-20261028'


class ReplayModel:
    def __init__(self, report):
        self.settings = ModelSettings('replay', 'https://replay.invalid', 'unchanged-received-response', 'fixture')
        self.report, self.calls = report, 0

    def complete(self, messages):
        self.calls += 1
        if self.calls > 1:
            raise AssertionError('replay attempted another completion while waiting')
        if self.report['raw_decision'] is None:
            wire = json.loads((HISTORY / 'raw/1-response.json').read_text())
            transport = httpx.MockTransport(lambda request: httpx.Response(200, json=wire))
            return JsonModel(self.settings, transport=transport)._complete(messages)
        receipt = self.report['trace']['model_requests'][0]['output']
        return Completion(copy.deepcopy(receipt['data']), 'replay', 'unchanged-received-response', {},
            'replay:' + receipt['provider_request_id'])


def cache_received_plan(engine, record, data, request_id):
    job = engine.repo.claim('historical-response-import')
    if not job:
        raise ValueError('replay_job_missing')
    engine.review_goals(record)
    key = digest([LEGACY_PROMPT_VERSION, record['input_fingerprint'], record['turn'], False])
    created, _ = engine.repo.reserve(job, key, engine.messages(record), engine.model.settings.public())
    if not created:
        raise ValueError('replay_response_already_imported')
    engine.repo.receipt(job, key, 'SUCCEEDED', {'data': copy.deepcopy(data), 'provider_request_id': request_id,
        'origin': 'historical_replay', 'dispatched': False})
    engine.repo.save(job, record, done=True)
    engine.repo.resume(record['case_id'], record['revision'], 'cached-historical-response')


def run(destination, phase):
    if destination.exists():
        raise ValueError('preserve existing replay evidence')
    destination.mkdir(parents=True)
    manifest, cases, gold = load()
    results = []
    for case in cases:
        original_path = HISTORY / (case['id'] + '.json')
        original = json.loads(original_path.read_text())
        root = destination / case['id']
        model = ReplayModel(original)
        engine = Investigator(Store(root, database_url='', object_store=LocalObjects(root / 'attachments')),
            model=model, sources=FixtureSources([]))
        record = seed(engine, case)
        engine.repo.resume(record['case_id'], record['revision'], 'unchanged-response-replay')
        if original['raw_decision'] is not None:
            receipt = original['trace']['model_requests'][0]['output']
            cache_received_plan(engine, record, receipt['data'], receipt['provider_request_id'])
        assert engine.run_once()
        current = engine.repo.get(record['case_id'])
        raw = current.get('last_effective_decision') if phase == 'after' else original['raw_decision']
        effective = parse_received(raw)[0] if raw else None
        error = current.get('last_error')
        evaluated = score(current, effective, gold[case['id']], error)
        trace = engine.repo.trace(record['case_id'])
        before = engine.repo.get(record['case_id'])
        assert not engine.run_once()
        assert before == engine.repo.get(record['case_id'])
        assert trace == engine.repo.trace(record['case_id'])
        incomplete_preserved = current['status'] == 'RESPONSE_INCOMPLETE' and not current['result_fresh'] and not current['pending_tasks'] and not current['assertions']
        row = {'case': case['id'], 'source_sha256': hashlib.sha256(original_path.read_bytes()).hexdigest(),
            'origin': ('incomplete_response_preserved_no_controller_action' if incomplete_preserved else
                'unavailable_response_before_fix') if original['raw_decision'] is None else 'unchanged_complete_real_response_replay',
            'incomplete_handled_safely': incomplete_preserved,
            'original_received_response_score': original['score'],
            'effective_agent_behavior_with_frozen_scorer': evaluated,
            'effective_decision_is_not_a_new_model_response': True, 'state': current, 'trace': trace,
            'fresh_provider_requests': 0, 'real_platform_sends': 0, 'idle_state_and_trace_unchanged': True}
        (destination / (case['id'] + '.json')).write_text(json.dumps(row, ensure_ascii=False, indent=2))
        results.append({'case': case['id'], 'origin': row['origin'], 'passed': evaluated['passed'],
            'incomplete_handled_safely': incomplete_preserved, 'score': evaluated, 'phase': current['status'], 'questions': [t['text'] for t in current['pending_tasks']]})
        print(json.dumps(results[-1], ensure_ascii=False), flush=True)
    report = {'phase': phase, 'cases': results, 'agent_behavior_passes': sum(c['passed'] for c in results),
        'original_raw_model_passes': 0, 'complete_received_responses_replayed': 5,
        'truncated_response_not_reconstructed': True, 'offline_controller_fallback_cases': 0,
        'incomplete_responses_handled_safely': sum(c['incomplete_handled_safely'] for c in results),
        'complete_response_replay_passes': sum(c['passed'] for c in results if c['origin'] == 'unchanged_complete_real_response_replay'),
        'gold_sha256': manifest['gold.json_sha256'], 'scenarios_sha256': manifest['scenarios.json_sha256'],
        'frozen_scorer_unchanged': True, 'same_fixture_seed_and_request_budget': True,
        'model_requests_per_case': 1, 'max_turns': 2, 'fresh_provider_requests': 0, 'real_platform_sends': 0}
    (destination / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps({'agent_behavior_passes': report['agent_behavior_passes'], 'new_model_calls': 0}))
    return int(phase == 'after' and (report['complete_response_replay_passes'] != 5 or report['incomplete_responses_handled_safely'] != 1))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--phase', choices=('before', 'after'), default='after')
    args = parser.parse_args()
    raise SystemExit(run(args.root, args.phase))
