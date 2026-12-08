import copy
import json
from pathlib import Path
import sys
from unittest.mock import patch

from test import test_investigator as fixtures
from test import test_unified_purchase as purchases


def projection(record):
    return {k: record.get(k) for k in ('revision', 'status', 'goals', 'context', 'variant', 'analysis',
                                     'claims', 'observations', 'guidance_status', 'errors')} | {
        'requests': [{k: r.get(k) for k in ('text', 'fields', 'status', 'mode', 'gap_ids')} for r in record['requests']],
        'replies': [{k: r.get(k) for k in ('message', 'declined_fields', 'context', 'conversation_id')} for r in record['replies']],
        'actions': [e['action'] for e in record['timeline']]}


output = {}
for entry in ('tracker', 'agent'):
    test = fixtures.InvestigatorTests()
    test.setUp()
    try:
        store = test.app.state.store
        old = purchases.UnifiedPurchaseTests.legacy(test)
        if entry == 'tracker':
            request = next(r for r in old['requests'] if r['status'] == 'DRAFT')
            sent = test.client.post('/trackers/' + old['tracker_id'] + '/sent', json={
                'event_id': 'sent', 'expected_revision': old['revision'], 'request_id': request['request_id'],
                'mode': 'simulation', 'confirmation': True})
            assert sent.status_code == 200, sent.text
            old = sent.json()
            path = '/trackers/' + old['tracker_id'] + '/reply'
            body = {'event_id': 'reply', 'expected_revision': old['revision'], 'request_id': request['request_id'],
                    'message': 'The battery health of the offered phone is 87%.'}
        else:
            run = test.app.state.agent_repository.for_tracker(old['tracker_id'])
            path = '/agent/runs/' + run['run_id'] + '/evidence'
            body = {'event_id': 'reply', 'expected_revision': old['revision'],
                    'message': 'The battery health of the offered phone is 87%.'}
        target = 'inspectbeforebuy_api.main.extract' if entry == 'tracker' else 'inspectbeforebuy_api.agent.routes.extract'
        from inspectbeforebuy_api.planner import extract
        with patch(target, wraps=extract) as extraction:
            response = test.client.post(path, json=body)
            expected_status = 200 if entry == 'tracker' else 202
            assert response.status_code == expected_status, response.text
            after = store.get(old['tracker_id'])
            history = copy.deepcopy(store.history(old['tracker_id']))
            replay = test.client.post(path, json=body)
            conflict = test.client.post(path, json={**body, 'message': 'changed body'})
            stale = test.client.post(path, json={**body, 'event_id': 'stale'})
            missing = test.client.post(path, json={**body, 'event_id': 'missing',
                'expected_revision': after['revision'], 'request_id': 'unknown'})
            output[entry] = {'response_status': response.status_code, 'record': projection(after),
                'history': [projection(r) for r in history], 'replay_status': replay.status_code,
                'conflict': conflict.json(), 'conflict_status': conflict.status_code,
                'stale': stale.json(), 'stale_status': stale.status_code,
                'unknown_request': missing.json(), 'unknown_status': missing.status_code,
                'history_unchanged_after_replays_and_errors': history == store.history(old['tracker_id']),
                'extraction_calls': [{'message': c.args[0], 'use_llm': c.args[2]} for c in extraction.call_args_list]}
    finally:
        test.tearDown()
Path(sys.argv[1]).write_text(json.dumps(output, indent=2, ensure_ascii=False) + '\n')
print('saved parity evidence')
