import base64
import copy
from dataclasses import dataclass
import json
from pathlib import Path
import time

import httpx

from ..config_env import ROOT
from .adapter import AdvanceLimits


def materialize_images(value, root):
    value = copy.deepcopy(value)
    for image in value.get('images', []):
        if 'fixture_path' in image:
            path = (root / image.pop('fixture_path')).resolve()
            if not path.is_relative_to(root.resolve()) or path.suffix not in ('.png', '.jpg', '.jpeg'):
                raise ValueError('image fixture must be inside the project')
            image['data_base64'] = base64.b64encode(path.read_bytes()).decode()
    return value


@dataclass
class Scenario:
    public_input: dict
    world_state: dict
    expectations: dict


def load_scenario(path, name, *, order=None, reply=None, root=ROOT):
    data = copy.deepcopy(json.loads(Path(path).read_text())['scenarios'][name])
    if set(data) != {'public_input', 'world_state', 'expectations'}:
        raise ValueError('scenario requires public_input, world_state and expectations')
    data['public_input'] = materialize_images(data['public_input'], Path(root))
    world = data['world_state']
    world['seller_evidence'] = materialize_images(world['seller_evidence'], Path(root))
    if order:
        if order not in ('human_first', 'seller_first'):
            raise ValueError('invalid reply order')
        world['human_delay'], world['seller_delay'] = (1, 3) if order == 'human_first' else (3, 1)
    if reply:
        world['seller_evidence']['message'] = world['reply_variants'][reply]
    return Scenario(**data)


class ScriptedWorld:
    def __init__(self, world_state):
        self._world = copy.deepcopy(world_state)
        self.now = 0
        self._scheduled = {}
        self._delivered = set()
        self.events = []

    def next_event(self, state):
        run, record = state['run'], state['record']
        if run['lifecycle'] != 'OPEN' or not run['result_fresh']:
            return None
        choices = []
        for task in run['pending_tasks']:
            kind = task['kind']
            if kind == 'manual_send':
                key = ('sent', task['request_id'])
                choices.append((self.now, key, {'request_id': task['request_id'],
                                               'mode': 'simulation', 'confirmation': True}))
            elif kind == 'seller_reply' and 'battery_capacity_pct' in task['fields']:
                key = ('seller_evidence', task['request_id'])
                due = self._scheduled.setdefault(key, self.now + self._world['seller_delay'])
                choices.append((due, key, {**copy.deepcopy(self._world['seller_evidence']),
                                          'request_id': task['request_id']}))
            elif kind == 'screen_review':
                key = ('human_response', task['task_id'])
                due = self._scheduled.setdefault(key, self.now + self._world['human_delay'])
                choices.append((due, key, {'task_id': task['task_id'], 'choice': self._world['human_choice']}))
            elif kind == 'purchase_decision':
                verdict = run['current_result']['suitability']
                decision = {'SUITABLE': 'purchased', 'UNSUITABLE': 'declined'}.get(verdict)
                if decision:
                    choices.append((self.now, ('decision', run['run_id']), {'decision': decision}))
        choices = [row for row in choices if row[1] not in self._delivered]
        if not choices:
            return None
        due, key, body = min(choices, key=lambda row: (row[0], row[1][0]))
        self.now = max(self.now, due)
        self._delivered.add(key)
        body.update(event_id='sim-event-' + str(len(self.events) + 1),
                    expected_revision=run['revision'] if key[0] == 'decision' else record['revision'])
        event = {'kind': key[0], 'actor': 'simulated_seller' if key[0] == 'seller_evidence' else 'simulated_buyer',
                 'virtual_time': self.now, 'payload': body}
        self.events.append(copy.deepcopy(event))
        return event


def frame(state, stage):
    run = state['run']
    return {'stage': stage, 'lifecycle': run['lifecycle'], 'result_fresh': run['result_fresh'],
            'suitability': (run['current_result'] or {}).get('suitability'),
            'pending': sorted(t['kind'] for t in run['pending_tasks']), 'model_calls': run['model_calls']}


class EpisodeRunner:
    def __init__(self, adapter, scenario, *, max_turns=24, max_no_progress=3,
                 advance_limits=None, require_model=False, crash_before_plan=False):
        if type(max_turns) is not int or max_turns < 0 or type(max_no_progress) is not int or max_no_progress < 1:
            raise ValueError('invalid episode limits')
        self.adapter, self.scenario = adapter, scenario
        self.world = ScriptedWorld(scenario.world_state)
        self.max_turns, self.max_no_progress = max_turns, max_no_progress
        self.advance_limits = advance_limits or AdvanceLimits()
        self.require_model, self.crash_before_plan = require_model, crash_before_plan
        self.timeline, self.restarts = [], []
        self.checks = {}

    def _restart(self, case_id, stage):
        self.adapter.restart(case_id)
        self.restarts.append(stage)

    def _record(self, state, stage):
        self.timeline.append(frame(state, stage))
        run = state['run']
        result = run['current_result'] or {}
        if run['result_fresh'] and result.get('suitability') == 'SUITABLE':
            assert all(f['requirement_status'] == 'MET' for f in result['findings']
                       if f.get('importance', 'required') == 'required'), 'unknown required finding was approved'
        self.checks['no_suitable_with_unknown_required'] = True
        tasks = {t['kind'] for t in run['pending_tasks']}
        if {'seller_reply', 'screen_review'} <= tasks:
            self.checks['parallel_waits'] = True

    def _replay(self, case_id, event):
        before, trace = self.adapter.observe(case_id), self.adapter.export_trace(case_id)
        assert self.adapter.apply_event(case_id, event) == before, 'event replay changed state'
        assert self.adapter.export_trace(case_id) == trace, 'event replay created work'
        changed = copy.deepcopy(event)
        payload = changed['payload']
        if event['kind'] == 'sent':
            payload['confirmation'] = not payload['confirmation']
        elif event['kind'] == 'seller_evidence':
            payload['message'] += ' Changed replay.'
        elif event['kind'] == 'human_response':
            payload['choice'] = 'crack' if payload['choice'] != 'crack' else 'no_crack'
        else:
            payload['decision'] = 'cancelled'
        try:
            self.adapter.apply_event(case_id, changed)
        except httpx.HTTPStatusError as error:
            assert error.response.status_code == 409, 'changed replay was not a conflict'
        else:
            raise AssertionError('changed replay was accepted')
        assert self.adapter.observe(case_id) == before
        assert self.adapter.export_trace(case_id) == trace
        self.checks['replay_idempotent'] = True
        self.checks['changed_replay_conflicts'] = True

    def run(self):
        case_id = self.adapter.start_case(self.scenario.public_input)
        self.case_id = case_id
        self._record(self.adapter.observe(case_id), 'created')
        self._restart(case_id, 'initial_without_evidence')
        if self.crash_before_plan:
            job = self.adapter.app.state.agent_repository.claim('simulated-lost-worker', lease_seconds=.03)
            assert job and job['run_id'] == case_id
            self._restart(case_id, 'claimed_execution_lost')
            time.sleep(.04)
        stalled = 0
        waiting_restarted = False
        for _ in range(self.max_turns):
            before = self.adapter.observe(case_id)
            trace = self.adapter.export_trace(case_id)
            assert self.adapter.observe(case_id) == before
            assert self.adapter.export_trace(case_id) == trace
            self.checks['reads_are_read_only'] = True
            advanced = self.adapter.advance(case_id, self.advance_limits)
            state = advanced['state']
            self._record(state, 'advance')
            if advanced['stop_reason'] == 'execution_failed':
                raise AssertionError('worker failed: ' + state['run'].get('last_error', 'unknown'))
            if self.require_model:
                for result in self.adapter.export_trace(case_id)['results']:
                    assert result['planner']['mode'] != 'rules_fallback', 'real-model acceptance used fallback'
            tasks = {t['kind'] for t in state['run']['pending_tasks']}
            if 'seller_reply' in tasks and not waiting_restarted:
                self._restart(case_id, 'waiting')
                waiting_restarted = True
                idle_trace = self.adapter.export_trace(case_id)
                idle = self.adapter.advance(case_id, self.advance_limits)
                assert idle['worker_steps'] == idle['model_calls'] == 0, 'waiting executed work'
                assert self.adapter.export_trace(case_id) == idle_trace
                self.checks['idle_wait_does_not_execute'] = True
            if not state['run']['result_fresh']:
                if advanced['stop_reason'] in ('model_call_limit', 'step_limit', 'no_progress'):
                    return self._summary(case_id, advanced['stop_reason'])
                stalled += 1
                if stalled >= self.max_no_progress:
                    return self._summary(case_id, 'no_progress')
                continue
            event = self.world.next_event(state)
            if event is None:
                stalled += 1
                if stalled >= self.max_no_progress:
                    return self._summary(case_id, 'no_progress')
                continue
            stalled = 0
            if event['kind'] == 'decision':
                assert state['run']['current_result']['suitability'] == self.scenario.expectations['suitability'], \
                    'unexpected recommendation; refusing simulated decision'
                assert len([e for e in self.world.events if e['kind'] == 'human_response']) == self.scenario.expectations['human_reviews'], \
                    'required human check missing; refusing simulated decision'
                self._restart(case_id, 'open_recommendation')
            updated = self.adapter.apply_event(case_id, event)
            if event['kind'] in ('seller_evidence', 'human_response'):
                assert not updated['run']['result_fresh'], 'new evidence left recommendation fresh'
                self.checks['evidence_invalidates_immediately'] = True
            self._replay(case_id, event)
            self._record(updated, event['kind'])
            if updated['run']['lifecycle'] != 'OPEN':
                self._restart(case_id, 'closed')
                for delivered in self.world.events:
                    self._replay(case_id, delivered)
                closed_trace = self.adapter.export_trace(case_id)
                assert self.adapter.advance(case_id)['worker_steps'] == 0
                assert self.adapter.export_trace(case_id) == closed_trace
                self._validate(case_id)
                return self._summary(case_id, 'passed')
        return self._summary(case_id, 'turn_limit')

    def _validate(self, case_id):
        state, trace = self.adapter.observe(case_id), self.adapter.export_trace(case_id)
        run, record, expected = state['run'], state['record'], self.scenario.expectations
        assert run['lifecycle'] == expected['lifecycle'], 'unexpected purchase lifecycle'
        assert run['result_fresh'] and run['current_result']['suitability'] == expected['suitability']
        calls = [c for c in trace['calls'] if c['tool'] == 'model.plan']
        assert run['model_calls'] == len(calls)
        assert not any(c['status'] == 'FAILED' for c in trace['calls']), 'failed tool in accepted episode'
        verifiers = [c for c in trace['calls'] if c['tool'] == 'verify_final_result']
        assert verifiers and all(c['status'] == 'SUCCEEDED' and c['output'].get('passed') for c in verifiers)
        if self.require_model:
            assert calls and all(c['status'] == 'SUCCEEDED' and c['output']['mode'] == 'model' for c in calls)
            assert all(c['output'].get('provider_request_id') and c['output'].get('usage') for c in calls)
        forbidden = [self.scenario.world_state['private_canary'], expected['private_canary']]
        for call in calls:
            messages = json.dumps(call['messages'])
            assert not any(token in messages for token in forbidden), 'private scenario information reached planner'
            public = json.loads(call['messages'][-1]['content'])
            visible = {r['reply_id'] for r in record['replies'] if r['received_at'] <= call['at']}
            assert all(r['reply_id'] in visible for r in public['seller_messages']), 'future reply reached planner'
        self.checks['private_context_isolated'] = True
        human_events = [e for e in self.world.events if e['kind'] == 'human_response']
        assert len(human_events) == expected['human_reviews'], 'unexpected human review count'
        if expected.get('parallel_waits'):
            assert self.checks.get('parallel_waits'), 'parallel waits were never observed'
            first = next(e for e in self.world.events if e['kind'] in ('human_response', 'seller_evidence'))
            following = next(f for f in self.timeline if f['stage'] == 'advance'
                             and f['result_fresh'] and len(f['pending']) == 1
                             and f['pending'][0] in ('seller_reply', 'screen_review'))
            assert following['pending'] == ['seller_reply' if first['kind'] == 'human_response' else 'screen_review']
            self.checks['other_wait_preserved'] = True
        if 'ocr_battery' in expected:
            assert any(o['field'] == 'battery_capacity_pct' and o['value'] == expected['ocr_battery']
                       and o.get('method') == 'tesseract_eng' and o.get('bbox') for o in record['observations'])
            self.checks['real_ocr'] = True
        if 'seller_battery' in expected:
            assert any(c['field'] == 'battery_capacity_pct' and c['value'] == 92 for c in record['claims'])
            assert any(c['field'] == 'battery_capacity_pct' and c['value'] == expected['seller_battery'] for c in record['claims'])
            assert any(c.get('relation') == 'current_seller_update' for c in record['evidence_corrections'])
            final_fields = [f for f in run['current_result']['findings'] if f['field'] == 'battery_capacity_pct']
            assert final_fields and final_fields[0]['declared_value'] == expected['seller_battery']
            assert self.timeline[-2]['pending'] == ['purchase_decision']
            assert len([r for r in record['requests'] if r['sent_at']]) == 1
            execution = run['current_result']['execution_id'] + ':'
            assert not any(c['tool'] == 'inspect_existing_evidence' and c['logical_call_key'].startswith(execution)
                           for c in trace['calls']), 'decisive failure caused unnecessary inspection'
            self.checks['natural_update_preserves_history'] = True
        if self.crash_before_plan:
            assert trace['attempts'][0]['status'] == 'EXPIRED'
            assert trace['attempts'][1]['generation'] > trace['attempts'][0]['generation']
            self.checks['expired_execution_recovered'] = True
        self.checks['restart_state_budget_trace_restored'] = True
        self.checks['verifier_passed'] = True

    def _summary(self, case_id, status):
        state, trace = self.adapter.observe(case_id), self.adapter.export_trace(case_id)
        return {'status': status, 'case_id': case_id, 'lifecycle': state['run']['lifecycle'],
                'suitability': (state['run']['current_result'] or {}).get('suitability'),
                'model_calls': state['run']['model_calls'], 'reserved_cost_usd': state['run']['reserved_cost_usd'],
                'checks': self.checks, 'restart_stages': self.restarts, 'virtual_time': self.world.now,
                'timeline': self.timeline, 'model_responses': [c['output'] for c in trace['calls']
                    if c['tool'] == 'model.plan' and c['status'] == 'SUCCEEDED'],
                'database': str(self.adapter.root / 'tracking.sqlite3')}
