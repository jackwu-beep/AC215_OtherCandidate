import copy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import threading
import time
from unittest.mock import patch

from fastapi.testclient import TestClient

from ..llm import JsonModel, ModelError, ModelSettings
from ..object_storage import LocalObjects
from ..tracking_store import Store


@dataclass(frozen=True)
class AdvanceLimits:
    max_steps: int = 8
    max_model_calls: int = 1
    max_no_progress: int = 2

    def __post_init__(self):
        for value in (self.max_steps, self.max_model_calls):
            if type(value) is not int or value < 0:
                raise ValueError('advance limits must be nonnegative integers')
        if type(self.max_no_progress) is not int or self.max_no_progress < 1:
            raise ValueError('no-progress limit must be a positive integer')


class ModelBudget:
    def __init__(self, model, limit=3):
        if type(limit) is not int or not 0 <= limit <= 3:
            raise ValueError('a simulation round allows at most three model calls')
        self.model, self.settings, self.limit = model, model.settings, limit
        self.calls = []
        self._lock = threading.Lock()

    @property
    def remaining(self):
        with self._lock:
            return self.limit - len(self.calls)

    def complete(self, messages):
        with self._lock:
            if len(self.calls) >= self.limit:
                raise ModelError('simulation_model_call_limit')
            call = {'status': 'STARTED'}
            self.calls.append(call)
        started = time.monotonic()
        try:
            result = self.model.complete(messages)
            call.update(status='SUCCEEDED', response_json=copy.deepcopy(result.data),
                        provider_request_id=result.request_id, usage=result.usage)
            return result
        except ModelError as error:
            call.update(status='FAILED', reason_code=str(error))
            raise
        finally:
            call['seconds'] = round(time.monotonic() - started, 3)


class PurchaseAgentAdapter:
    def __init__(self, root, model=None):
        self.root = Path(root).resolve()
        marker = self.root / '.purchase-simulation'
        if self.root.exists() and any(self.root.iterdir()) and not marker.is_file():
            raise ValueError('simulation requires an empty or existing simulation directory')
        self.root.mkdir(parents=True, exist_ok=True)
        marker.write_text('purchase-simulation-v1\n')
        self.model = model if model is not None else JsonModel(ModelSettings())
        self._open()

    def _open(self):
        with patch.dict(os.environ, {'TRACKING_ROOT': str(self.root), 'LLM_PROVIDER': 'offline',
                                    'LLM_AUTH_MODE': 'api_key', 'IBB_DATABASE_URL': '', 'IBB_GCS_BUCKET': ''}):
            from ..main import create_app
            store = Store(self.root, database_url='', object_store=LocalObjects(self.root / 'attachments'))
            self.app = create_app(store=store, rag_url='http://127.0.0.1:9',
                                  vision_url='http://127.0.0.1:9', agent_background=False)
            self.app.state.purchase_agent.executor.model = self.model
            self.client = TestClient(self.app)
            self.client.__enter__()
            self._closed = False

    def close(self):
        if not self._closed:
            self.client.__exit__(None, None, None)
            self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _request(self, method, path, body=None):
        response = self.client.request(method, path, json=body)
        response.raise_for_status()
        return response.json()

    def start_case(self, public_input):
        if self.app.state.store.list():
            raise ValueError('each simulation adapter owns one isolated case')
        body = copy.deepcopy(public_input)
        if body.get('is_simulated') is not True or body.get('use_llm', False):
            raise ValueError('simulation requires labelled data and only the injected planner')
        record = self._request('POST', '/trackers', body)
        return self._request('GET', '/agent/trackers/' + record['tracker_id'])['run_id']

    def observe(self, case_id):
        run = self._request('GET', '/agent/runs/' + case_id)
        record = self._request('GET', '/trackers/' + run['tracker_id'])
        return {'run': run, 'record': record}

    def export_trace(self, case_id):
        return self._request('GET', '/agent/runs/' + case_id + '/trace')

    def apply_event(self, case_id, event):
        routes = {'sent': ('simulated_buyer', '/sent'),
                  'seller_evidence': ('simulated_seller', '/evidence'),
                  'human_response': ('simulated_buyer', '/human-response'),
                  'decision': ('simulated_buyer', '/decision')}
        if event.get('kind') not in routes:
            raise ValueError('unsupported simulation event')
        actor, suffix = routes[event['kind']]
        if event.get('actor') != actor:
            raise ValueError('simulation event actor mismatch')
        body = copy.deepcopy(event['payload'])
        if event['kind'] == 'sent' and body.get('mode') != 'simulation':
            raise ValueError('simulation cannot send real messages')
        if event['kind'] == 'sent':
            path = '/trackers/' + self.observe(case_id)['record']['tracker_id'] + suffix
        else:
            path = '/agent/runs/' + case_id + suffix
        self._request('POST', path, body)
        return self.observe(case_id)

    def advance(self, case_id, limits=None):
        limits = limits or AdvanceLimits()
        steps, stalled = 0, 0
        start_calls = self.observe(case_id)['run']['model_calls']
        while True:
            state = self.observe(case_id)
            run = state['run']
            if run['lifecycle'] != 'OPEN':
                reason = 'closed'
                break
            if steps >= limits.max_steps:
                reason = 'step_limit'
                break
            if run['phase'] == 'NEEDS_RETRY':
                reason = 'execution_failed'
                break
            if self.model.settings.provider != 'offline' and (
                    run['model_calls'] - start_calls >= limits.max_model_calls or
                    isinstance(self.model, ModelBudget) and self.model.remaining <= 0):
                reason = 'model_call_limit'
                break
            before = json.dumps(state, sort_keys=True)
            if not self.app.state.purchase_agent.run_once():
                reason = 'waiting' if run['result_fresh'] else 'idle'
                break
            steps += 1
            state = self.observe(case_id)
            if state['run'].get('last_error'):
                reason = 'execution_failed'
                break
            stalled = stalled + 1 if json.dumps(state, sort_keys=True) == before else 0
            if stalled >= limits.max_no_progress:
                reason = 'no_progress'
                break
        return {'state': self.observe(case_id), 'stop_reason': reason, 'worker_steps': steps,
                'model_calls': self.observe(case_id)['run']['model_calls'] - start_calls}

    def restart(self, case_id):
        before, trace = self.observe(case_id), self.export_trace(case_id)
        self.close()
        self._open()
        if self.observe(case_id) != before or self.export_trace(case_id) != trace:
            raise AssertionError('application restart changed saved state or trace')
        return self.observe(case_id)
