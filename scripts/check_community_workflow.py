import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.investigator import Investigator
from inspectbeforebuy_api.llm import Completion, ModelSettings
from inspectbeforebuy_api.object_storage import LocalObjects
from inspectbeforebuy_api.research_sources import SourceBackend
from inspectbeforebuy_api.tracking_store import Store


class Scenario:
    settings = ModelSettings('fixture', 'https://fixture.invalid', 'scripted-community-routing', 'fixture')

    def __init__(self):
        self.calls = 0

    def complete(self, messages):
        self.calls += 1
        state = json.loads(messages[-1]['content'])
        result = {'schema_version': 'investigation-decision-v1', 'checks': [], 'assertions': [], 'assumptions': [],
            'actions': [], 'disposition': 'CONTINUE', 'reason': 'Scripted community transport acceptance', 'review': None}
        if self.calls == 1:
            result['checks'] = [{'attribute': 'shutter_count', 'requirement_id': 'r1', 'question': 'Is the actual body within the buyer cap?',
                'why_material': 'Buyer requirement', 'importance': 'required', 'applicability': 'APPLICABLE',
                'origin': 'buyer', 'evidence_kind': 'observation', 'operator': 'lte', 'target': 20000}]
            result['actions'] = [{'tool': 'search_community', 'params': {'query': '二手相机 快门'}}]
        elif self.calls == 2:
            candidates = state['web_retrieval'][-1].get('candidates', [])
            if not candidates:
                raise ValueError('community_search_returned_no_candidates')
            target = candidates[0]['url']
            result['actions'] = [{'tool': 'read_source', 'params': {'url': target}},
                {'tool': 'read_comments', 'params': {'url': target}}]
        elif self.calls == 3:
            scopes = {s.get('content_scope') for s in state['sources'].values()}
            if not {'note_body', 'loaded_comments'} <= scopes:
                raise ValueError('community_body_or_comments_missing')
            result.update(disposition='WAIT', actions=[{'tool': 'prepare_seller_question', 'params': {
                'check_ids': list(state['checks']), 'question': 'Could you confirm the actual body has at most 20000 shutter actuations and share a record from that body?'}}])
        else:
            raise AssertionError('unexpected_model_turn')
        return Completion(result, 'fixture', 'scripted-community-routing', {}, 'fixture-community-' + str(self.calls))


def run(destination):
    if destination.exists():
        raise ValueError('prior_evidence_preserved')
    destination.mkdir(parents=True)
    backend = SourceBackend()
    if not backend.capabilities()['search_community']:
        raise ValueError('community_not_configured')
    store = Store(destination / 'case', database_url='', object_store=LocalObjects(destination / 'case/attachments'))
    model = Scenario()
    engine = Investigator(store, model=model, sources=backend)
    record = engine.repo.create({'product': {'title': 'Simulated camera community-research case', 'category': 'camera',
        'subject': 'simulated-camera'}, 'intent': {'use': 'Shutter count at most 20000 with actual-body evidence',
            'requirements': [{'requirement_id': 'r1', 'attribute': 'shutter_count', 'operator': 'lte', 'target': 20000,
                'evidence_kind': 'observation'}]}, 'evidence': [], 'is_simulated': True}, 'real-community-source-fixture-planner',
        limits={'model_requests': 3, 'search_requests': 2, 'read_requests': 3, 'turns': 6})
    engine.run_once()
    current = engine.repo.get(record['case_id'])
    trace = engine.repo.trace(record['case_id'])
    (destination / 'trace.json').write_text(json.dumps({'state': current, 'trace': trace}, ensure_ascii=False, indent=2))
    if current.get('last_error') or model.calls != 3:
        raise ValueError('community_workflow_failed:' + str(current.get('last_error')))
    assert {s['content_scope'] for s in current['sources'].values()} == {'note_body', 'loaded_comments'}
    for source in current['sources'].values():
        assert source['evidence_scope'] == 'community_anecdote' and not source['is_unit_evidence']
        assert hashlib.sha256(store.artifacts.read(source['raw_artifact_sha256'])).hexdigest() == source['raw_sha256']
    assert not current['assertions'] and current['result']['suitability'] == 'INSUFFICIENTLY_VERIFIED'
    assert current['intent']['requirements'][0]['target'] == 20000
    assert len(current['pending_tasks']) == 1 and current['pending_tasks'][0]['requires_explicit_send_approval']
    assert not engine.run_once()
    assert trace == engine.repo.trace(record['case_id'])
    restarted = Investigator(store, model=model, sources=backend)
    assert not restarted.run_once() and trace == restarted.repo.trace(record['case_id'])
    report = {'passed': True, 'origin': 'real_Agent_Reach_bridge_with_scripted_planner', 'llm_provider_calls': 0,
        'scripted_decisions': model.calls, 'real_seller_sends': 0,
        'checks': {'search_to_body_to_comments': True, 'source_hashes': True, 'community_is_not_unit_evidence': True,
            'buyer_cap_unchanged': True, 'question_is_unsent': True, 'idle_and_restart_no_calls': True},
        'sources': [{'url': s['url'], 'scope': s['content_scope'], 'characters': len(s['text']),
            'exhaustive': s.get('exhaustive')} for s in current['sources'].values()]}
    (destination / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    run(parser.parse_args().root)
