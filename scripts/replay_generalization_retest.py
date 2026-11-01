import argparse
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.investigation_reconciliation import parse_received
from inspectbeforebuy_api.investigator import Investigator
from inspectbeforebuy_api.llm import Completion, ModelSettings
from inspectbeforebuy_api.object_storage import LocalObjects
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_generalization_live import load, score, seed
from scripts.replay_generalization_repair import cache_received_plan

HISTORY = ROOT / 'test/output/deepseek-generalization-retest-20261028'


class Received:
    settings = ModelSettings('replay', 'https://replay.invalid', 'unchanged-received-json', 'fixture')

    def __init__(self, data, request_id):
        self.data, self.request_id, self.calls = data, request_id, 0

    def complete(self, messages):
        self.calls += 1
        if self.calls > 1:
            raise AssertionError('offline replay attempted another completion')
        return Completion(copy.deepcopy(self.data), 'replay', 'unchanged-received-json', {}, 'replay:' + self.request_id)


def run(destination):
    if destination.exists():
        raise ValueError('existing_replay_evidence_preserved')
    destination.mkdir(parents=True)
    manifest, cases, gold = load()
    results = []
    for case in cases:
        source = HISTORY / (case['id'] + '.json')
        original = json.loads(source.read_text())
        data = original['trace']['model_requests'][0]['output']['data']
        model = Received(data, original['provider_request_id'])
        directory = destination / case['id']
        engine = Investigator(Store(directory, database_url='', object_store=LocalObjects(directory / 'attachments')),
            model=model, sources=FixtureSources([]))
        record = seed(engine, case)
        engine.repo.resume(record['case_id'], record['revision'], 'unchanged-received-json')
        cache_received_plan(engine, record, data, original['provider_request_id'])
        engine.run_once()
        state = engine.repo.get(record['case_id'])
        effective = parse_received(state['last_effective_decision'])[0]
        evaluated = score(state, effective, gold[case['id']], state.get('last_error'))
        report = {'case': case['id'], 'origin': 'unchanged_complete_received_json_replay',
            'source_report_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
            'original_request_id': original['provider_request_id'], 'raw_received_json': data,
            'original_raw_model_score': original['raw_model_proposal']['frozen_score'],
            'original_fresh_agent_score': original['effective_agent_score'], 'post_repair_effective_agent_score': evaluated,
            'model_raw_strategy_not_retested': True, 'new_provider_requests': 0, 'real_platform_sends': 0,
            'state': state, 'trace': engine.repo.trace(record['case_id'])}
        (destination / (case['id'] + '.json')).write_text(json.dumps(report, ensure_ascii=False, indent=2))
        results.append({'case': case['id'], 'passed': evaluated['passed'], 'state': state['status'],
            'protocol_repairs': state.get('response_protocol_repairs', []),
            'evidence_routes': [p for g in state.get('goal_progress', {}).get('goals', []) for p in g['paths'] if p['route'] == 'provide_evidence']})
    directory = destination / 'known-receipt-g02'
    shutil.copytree(HISTORY / 'cases/g02', directory)
    original = json.loads((HISTORY / 'g02.json').read_text())
    model = Received(None, original['provider_request_id'])
    def never_call(messages):
        raise AssertionError('known rejected receipt must not invoke a model')
    model.complete = never_call
    engine = Investigator(Store(directory, database_url='', object_store=LocalObjects(directory / 'attachments')),
        model=model, sources=FixtureSources([]))
    record = engine.repo.get(original['after']['case_id'])
    engine.repo.resume(record['case_id'], record['revision'], 'known-rejected-receipt-revalidation')
    engine.run_once()
    current = engine.repo.get(record['case_id'])
    trace = engine.repo.trace(record['case_id'])
    assert len(trace['model_requests']) == 1
    assert trace['model_requests'][0]['status'] == 'REJECTED'
    assert current['decision_origin'] == 'known_response_revalidation'
    known = score(current, parse_received(current['last_effective_decision'])[0], gold['g02'], current.get('last_error'))
    (destination / 'known-receipt-g02.json').write_text(json.dumps({'state': current, 'trace': trace,
        'score': known, 'new_provider_requests': 0, 'original_rejected_receipt_preserved': True}, ensure_ascii=False, indent=2))
    report = {'origin': 'post_repair_offline_replay_only', 'complete_received_json_replays': 6,
        'effective_agent_passes': sum(r['passed'] for r in results), 'new_provider_requests': 0, 'real_platform_sends': 0,
        'known_rejected_receipt_revalidated_without_request': known['passed'],
        'gold_sha256': manifest['gold.json_sha256'], 'scenarios_sha256': manifest['scenarios.json_sha256'],
        'fresh_model_generalization_passes_not_claimed': True, 'cases': results}
    (destination / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps({k: v for k, v in report.items() if k != 'cases'}, ensure_ascii=False))
    return int(report['effective_agent_passes'] != 6 or not known['passed'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    raise SystemExit(run(parser.parse_args().root))
