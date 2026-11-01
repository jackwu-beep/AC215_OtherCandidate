import argparse
import hashlib
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.investigator import Investigator
from inspectbeforebuy_api.llm import Completion, ModelSettings
from inspectbeforebuy_api.object_storage import LocalObjects
from inspectbeforebuy_api.research_sources import SourceBackend
from inspectbeforebuy_api.tracking_store import Store


class RetrievalScenario:
    settings = ModelSettings('fixture', 'https://fixture.invalid', 'scripted-source-routing', 'fixture')

    def __init__(self):
        self.calls = 0

    def complete(self, messages):
        state = json.loads(messages[-1]['content'])
        self.calls += 1
        result = {'schema_version': 'investigation-decision-v1', 'checks': [], 'assertions': [],
            'assumptions': [], 'actions': [], 'disposition': 'CONTINUE', 'reason': 'Scripted retrieval acceptance', 'review': None}
        if self.calls == 1:
            result['checks'] = [{'attribute': 'battery_health_pct', 'question': 'Does the actual unit satisfy the buyer requirement?',
                'why_material': 'Buyer requirement', 'requirement_id': 'r1', 'importance': 'required',
                'applicability': 'APPLICABLE', 'origin': 'buyer', 'source_ids': [], 'evidence_kind': 'observation',
                'operator': 'gte', 'target': 90}]
            result['actions'] = [{'tool': 'search_web', 'params': {'query': 'Apple official iPhone battery health maximum capacity documentation'}}]
        elif self.calls == 2:
            candidates = state['web_retrieval'][-1].get('candidates', [])
            selected = next((r for r in candidates if urlsplit(r['url']).hostname == 'support.apple.com'), None)
            if not selected:
                raise ValueError('live_search_returned_no_official_apple_source')
            assert selected['is_evidence'] is False and not state['sources']
            result['actions'] = [{'tool': 'read_source', 'params': {'url': selected['url']}}]
        elif self.calls == 3:
            if not state['sources']:
                raise ValueError('live_source_read_returned_no_text')
            result.update(disposition='WAIT', actions=[{'tool': 'prepare_seller_question', 'params': {
                'check_ids': list(state['checks']), 'question': 'Could you confirm the actual unit has battery health at least 90% and share its Battery Health screenshot, if available?'}}])
        else:
            raise AssertionError('unbounded scripted retrieval loop')
        return Completion(result, 'fixture', 'scripted-source-routing', {}, 'fixture-retrieval-' + str(self.calls))


def run(destination):
    if destination.exists():
        raise ValueError('existing_live_evidence_preserved')
    destination.mkdir(parents=True)
    backend = SourceBackend()
    if backend.capabilities()['web_search_provider'] != 'exa':
        raise ValueError('expected_keyless_exa_provider')
    directory = destination / 'workflow'
    store = Store(directory, database_url='', object_store=LocalObjects(directory / 'attachments'))
    scenario = RetrievalScenario()
    engine = Investigator(store, model=scenario, sources=backend)
    record = engine.repo.create({'product': {'title': 'Simulated iPhone 13 retrieval case', 'model': 'iPhone 13',
        'category': 'phone', 'subject': 'simulated-unit'}, 'intent': {'use': 'Battery health at least 90% with actual-unit evidence',
            'requirements': [{'requirement_id': 'r1', 'attribute': 'battery_health_pct', 'operator': 'gte',
                'target': 90, 'unit': 'percent', 'evidence_kind': 'observation'}]}, 'evidence': [], 'is_simulated': True},
        'real-exa-retrieval-scripted-planner', limits={'model_requests': 3, 'search_requests': 2, 'read_requests': 2, 'turns': 6})
    assert engine.run_once()
    current = engine.repo.get(record['case_id'])
    trace = engine.repo.trace(record['case_id'])
    (destination / 'workflow.json').write_text(json.dumps({'state': current, 'trace': trace}, ensure_ascii=False, indent=2))
    if current.get('last_error') or scenario.calls != 3 or not current['sources']:
        raise ValueError('retrieval_workflow_failed:' + str(current.get('last_error')))
    receipt = current['web_retrieval'][0]['receipt']
    raw = store.artifacts.read(receipt['raw_artifact_sha256'])
    assert hashlib.sha256(raw).hexdigest() == receipt['response_sha256']
    for source in current['sources'].values():
        assert store.artifacts.read(source['artifact_sha256']).decode() == source['text']
        assert hashlib.sha256(store.artifacts.read(source['raw_artifact_sha256'])).hexdigest() == source['raw_sha256']
    assert not current['assertions']
    assert current['result']['suitability'] != 'SUITABLE'
    assert len(current['pending_tasks']) == 1 and current['pending_tasks'][0]['requires_explicit_send_approval']
    assert not engine.run_once()
    assert trace == engine.repo.trace(record['case_id'])
    restarted = Investigator(store, model=scenario, sources=backend)
    assert not restarted.run_once() and trace == restarted.repo.trace(record['case_id'])
    chinese = backend.search_web('索尼 A7 III 官方中文使用手册 快门 检查', 'camera')
    assert chinese['candidates']
    (destination / 'chinese-camera-search.json').write_text(json.dumps(chinese, ensure_ascii=False, indent=2))
    report = {'passed': True, 'origin': 'real_keyless_Exa_and_real_publisher_HTTP_with_scripted_planner',
        'llm_provider_requests': 0, 'scripted_decisions': scenario.calls, 'real_seller_sends': 0,
        'checks': {'english_search': True, 'chinese_camera_search': True, 'search_visible_in_next_turn': True,
            'real_source_body_read': True, 'raw_and_text_hashes_valid': True, 'public_guidance_not_unit_fact': True,
            'unsent_question_created': True, 'idle_and_restart_make_no_calls': True},
        'source_urls': [s['url'] for s in current['sources'].values()], 'capabilities': backend.capabilities(),
        'scope': 'Transport, persistence and tool-loop integration; not a real-model planning evaluation.'}
    (destination / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    run(parser.parse_args().root)
