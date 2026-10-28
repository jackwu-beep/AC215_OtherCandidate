import argparse
import copy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.simulation import PurchaseAgentAdapter
from test.agent_helpers import picture


def main():
    parser = argparse.ArgumentParser(description='Offline replay of a saved seller reply and simulated subsequent branches; no model or platform requests')
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('use a new evidence directory')
    original = json.loads(args.source.read_text())
    original = original['record']
    source_reply = original['replies'][-1]
    public = copy.deepcopy(original['snapshot'])
    public.update(is_simulated=True, use_llm=False, images=[])
    args.output.mkdir(parents=True)
    episodes = {}
    for branch in ('purchase', 'decline', 'pause'):
        with PurchaseAgentAdapter(args.output / branch) as adapter:
            identity = adapter.start_case(public)
            snapshots = []
            def advance(label):
                adapter.advance(identity)
                state = adapter.observe(identity)
                if state['run'].get('last_error') or not state['run']['result_fresh']:
                    raise ValueError('replay_failed:' + label)
                snapshots.append({'label': label, 'state': state})
                return state
            def send(label):
                state = adapter.observe(identity)
                task = next(t for t in state['run']['pending_tasks'] if t['kind'] == 'manual_send')
                adapter.apply_event(identity, {'kind': 'sent', 'actor': 'simulated_buyer', 'payload': {
                    'event_id': label, 'expected_revision': state['record']['revision'], 'request_id': task['request_id'],
                    'mode': 'simulation', 'confirmation': True}})
                return advance(label)
            def reply(label, text, images=None):
                state = adapter.observe(identity)
                task = next(t for t in state['run']['pending_tasks'] if t['kind'] == 'seller_reply')
                adapter.apply_event(identity, {'kind': 'seller_evidence', 'actor': 'simulated_seller', 'payload': {
                    'event_id': label, 'expected_revision': state['record']['revision'], 'request_id': task['request_id'],
                    'message': text, 'images': images or []}})
                return advance(label)
            advance('initial_assessment')
            send('simulated_initial_send')
            replayed = reply('replayed_real_reply', source_reply['message'])
            assert replayed['run']['current_result']['resolution']['state'] == 'CONTINUE'
            send('simulated_followup_send')
            if branch == 'purchase':
                state = reply('simulated_qualifying_unit', 'This phone battery health is 92%.', [picture('Maximum Capacity 92%')])
                assert state['run']['current_result']['suitability'] == 'SUITABLE'
                decision = 'purchased'
            elif branch == 'decline':
                state = reply('simulated_paths_excluded', 'We cannot check individual units. We cannot select or guarantee a unit with 90% battery health.')
                assert state['run']['current_result']['resolution']['closure_eligible']
                assert state['run']['lifecycle'] == 'OPEN'
                decision = 'declined'
            else:
                state = reply('simulated_nonanswer', 'Thanks for your interest.')
                assert state['run']['pending_tasks'][0]['kind'] == 'investigation_review'
                assert not state['run']['current_result']['resolution']['closure_eligible']
                decision = None
            if decision:
                adapter.apply_event(identity, {'kind': 'decision', 'actor': 'simulated_buyer', 'payload': {
                    'event_id': 'simulated_' + decision, 'expected_revision': state['run']['revision'], 'decision': decision}})
                snapshots.append({'label': 'simulated_' + decision, 'state': adapter.observe(identity)})
            before_restart = adapter.observe(identity)
            trace = adapter.export_trace(identity)
            adapter.restart(identity)
            adapter.advance(identity)
            assert adapter.observe(identity) == before_restart
            assert adapter.export_trace(identity) == trace
            assert before_restart['run']['model_calls'] == 0
            episodes[branch] = {'snapshots': snapshots, 'trace': trace, 'restart_unchanged': True,
                'model_requests': 0, 'real_platform_sends': 0}
    output = {'source': str(args.source), 'source_reply_id': source_reply['reply_id'],
        'provenance': 'Real saved listing/reply replay; all buyer actions, later seller messages and OCR image are simulated. Local rule scaffold and real local OCR; no fresh semantic response.',
        'episodes': episodes}
    path = args.output / 'episodes.json'
    path.write_text(json.dumps(output, ensure_ascii=False, indent=2))
    path.chmod(0o600)
    print(json.dumps({'episodes': {k: v['snapshots'][-1]['state']['run']['lifecycle'] for k, v in episodes.items()},
        'fresh_model_requests': 0, 'real_platform_sends': 0, 'evidence': str(path)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
