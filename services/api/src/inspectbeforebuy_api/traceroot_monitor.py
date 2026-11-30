"""Send bounded, redacted workflow traces to TraceRoot without delaying the app."""

import atexit
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import logging
import math
import os
from queue import Full, Queue
import re
import struct
from threading import Lock, Thread
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4


DEFAULT_HOST = 'https://app.traceroot.ai'
TRACES_PATH = '/api/v1/public/traces'
ENDPOINT = DEFAULT_HOST + TRACES_PATH
TRACE_PREFIX = 'inspectbeforebuy.live.'
CREDENTIALS = ('TRACEROOT_API_KEY', 'TRACEROOT_GIT_REPO')
ERROR_EVENTS = {'goal.step_failed', 'job.failed', 'worker.failed', 'goal.worker_loop_failed',
                'goal.watchdog_failed', 'monitor.worker_unavailable', 'monitor.expired_lease',
                'monitor.unverified_recommendation'}
SYSTEM_EVENTS = ERROR_EVENTS - {'goal.step_failed', 'job.failed', 'monitor.unverified_recommendation'}
EVENTS = ERROR_EVENTS | {'goal.step_started', 'goal.step_finished', 'job.started', 'job.finished',
                         'tool.completed', 'audit.recorded', 'model.completed',
                         'monitor.investigation_result', 'monitor.goal_result'}
NUMBERS = ('duration_ms', 'queue_ms', 'prompt_tokens', 'completion_tokens', 'total_tokens',
           'recommendations', 'required_unverified')
LABELS = ('tool', 'status', 'case_status', 'exception_type', 'verdict')
FAILED_STATUSES = {'MODEL_UNAVAILABLE', 'RESPONSE_INCOMPLETE', 'NEEDS_ATTENTION'}
EXPECTED_DEFERRALS = {'daily_goal_model_budget_exhausted', 'goal_model_budget_exhausted',
                      'goal_search_budget_exhausted', 'goal_investigation_budget_exhausted',
                      'goal_strategy_budget_exhausted', 'goal_detail_budget_exhausted',
                      'architecture_provider_budget_exhausted', 'goal_review_request_reserved',
                      'model_rate_limited', 'model_http_429', 'model_provider_backoff'}
_active = ContextVar('ibb_traceroot_trace', default=None)
_queue = Queue(maxsize=128)
_worker_lock = Lock()
_worker = None
_logger = logging.getLogger(__name__)


def _varint(value):
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def _message(number, value):
    if isinstance(value, str):
        value = value.encode('utf-8')
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def _integer(number, value):
    return _varint(number << 3) + _varint(value)


def _fixed64(number, value):
    return _varint((number << 3) | 1) + value.to_bytes(8, 'little')


def _attribute(number, key, value):
    # OpenTelemetry AnyValue: string_value=1, bool_value=2, int_value=3, double_value=4.
    if type(value) is bool:
        encoded = _integer(2, int(value))
    elif type(value) is int:
        encoded = _integer(3, value)
    elif type(value) is float:
        encoded = _fixed64(4, int.from_bytes(struct.pack('<d', value), 'little'))
    else:
        encoded = _message(1, value)
    return _message(number, _message(1, key) + _message(2, encoded))


def _span(trace_id, span_id, name, start, end, attributes, *, failed, parent=None):
    # OpenTelemetry Span contains byte IDs, fixed64 nanosecond times and typed attributes.
    wire = _message(1, trace_id) + _message(2, span_id)
    if parent is not None:
        wire += _message(4, parent)
    wire += _message(5, name) + _integer(6, 1)
    wire += _fixed64(7, start) + _fixed64(8, end)
    wire += b''.join(_attribute(9, key, value) for key, value in attributes.items())
    return _message(2, wire + _message(15, _integer(3, 2 if failed else 1)))


def _safe_output(fields):
    output = {}
    for key in NUMBERS:
        value = fields.get(key)
        if type(value) in (int, float) and 0 <= value < 10**12 and math.isfinite(value):
            output[key] = value
    for key in LABELS:
        value = fields.get(key)
        if isinstance(value, str) and not value.startswith(('tr-', 'tr_')) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_.:-]{0,79}', value):
            output[key] = value
    if type(fields.get('result_fresh')) is bool:
        output['result_fresh'] = fields['result_fresh']
    return output


@dataclass
class Run:
    workflow: str
    demo: bool = field(default_factory=lambda: os.environ.get('IBB_LOCAL_DEMO') == '1')
    started: int = field(default_factory=time.time_ns)
    trace_id: bytes = field(default_factory=lambda: uuid4().bytes)
    root_id: bytes = field(default_factory=lambda: os.urandom(8))
    events: list = field(default_factory=list)
    failures: dict = field(default_factory=dict)

    def record(self, event, severity, fields):
        output = _safe_output(fields)
        expected = (event in {'goal.step_failed', 'monitor.goal_result'}
                    and fields.get('error_code') in EXPECTED_DEFERRALS)
        if expected:
            output['status'] = 'EXPECTED_DEFERRAL'
            severity = 'INFO'
        observed = (event, severity, time.time_ns(), output)
        failed_result = (event in {'monitor.investigation_result', 'monitor.goal_result'}
                         and output.get('case_status') in FAILED_STATUSES)
        if not expected and (event in ERROR_EVENTS or failed_result):
            self.failures[event] = observed
        if len(self.events) < 256:
            self.events.append(observed)

    def payload(self):
        end = max(self.started, time.time_ns())
        summary = {'monitor_status': 'FAILED' if self.failures else 'COMPLETED',
                   'failure_events': sorted(self.failures)}
        environment = 'inspectbeforebuy-demo' if self.demo else 'inspectbeforebuy-live'
        attrs = {'openinference.span.kind': 'AGENT', 'output.value': json.dumps(summary),
                 'traceroot.environment': environment, 'deployment.environment': environment}
        repo = os.environ.get('TRACEROOT_GIT_REPO', '')
        ref = os.environ.get('IBB_CODE_REF', '')
        if re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
            attrs['traceroot.git.repo'] = repo
        if re.fullmatch(r'[a-f0-9]{40}', ref):
            attrs['traceroot.git.ref'] = ref
        prefix = 'inspectbeforebuy.demo.' if self.demo else TRACE_PREFIX
        spans = [_span(self.trace_id, self.root_id, prefix + self.workflow,
                       self.started, end, attrs, failed=bool(self.failures))]
        recorded = self.events + [event for event in self.failures.values() if event not in self.events]
        failed_events = {id(event) for event in self.failures.values()}
        for observed in recorded:
            name, severity, at, output = observed
            finish = min(end, max(self.started, at))
            start = max(self.started, finish - int(output.get('duration_ms', 0) * 1_000_000))
            attributes = {'openinference.span.kind': 'LLM' if name == 'model.completed' else 'TOOL',
                          'output.value': json.dumps(output)}
            for usage, label in (('prompt_tokens', 'prompt'), ('completion_tokens', 'completion'),
                                 ('total_tokens', 'total')):
                if type(output.get(usage)) is int:
                    attributes['llm.token_count.' + label] = output[usage]
            spans.append(_span(self.trace_id, os.urandom(8), name, start, finish, attributes,
                               failed=severity == 'ERROR' or id(observed) in failed_events, parent=self.root_id))
        return packet('inspectbeforebuy', environment, 'inspectbeforebuy.runtime', spans)


def packet(service, environment, scope, spans):
    """Wrap spans into one ExportTraceServiceRequest for the given service and instrumentation scope."""
    resource = _attribute(1, 'service.name', service) + _attribute(1, 'deployment.environment.name', environment)
    return _message(1, _message(1, resource) + _message(2, _message(1, _message(1, scope)) + b''.join(spans)))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def endpoint(host=None):
    """Trace ingest URL. TRACEROOT_HOST_URL may point at TraceRoot Cloud (HTTPS) or a loopback HTTP origin for
    local development; anything else is rejected so a key is never sent to an arbitrary host."""
    host = (host or os.environ.get('TRACEROOT_HOST_URL') or DEFAULT_HOST).rstrip('/')
    origin = urlsplit(host)
    loopback = origin.scheme == 'http' and origin.hostname in ('localhost', '127.0.0.1', '::1')
    if (not origin.hostname or origin.username or origin.password or origin.path or origin.query or origin.fragment
            or (origin.scheme != 'https' and not loopback)):
        raise ValueError('TRACEROOT_HOST_URL must be an HTTPS origin or a loopback HTTP origin')
    return host + TRACES_PATH


def send(key, payload, host=None, timeout=5):
    request = Request(endpoint(host), payload, headers={
        'Authorization': f'Bearer {key}', 'Content-Type': 'application/x-protobuf'
    }, method='POST')
    opener = build_opener(_NoRedirect)
    for attempt in range(2):
        try:
            with opener.open(request, timeout=timeout):
                return
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt:
                raise
        except (URLError, TimeoutError):
            if attempt:
                raise
        time.sleep(0.5)


def _export_loop():
    while True:
        key, payload = _queue.get()
        try:
            send(key, payload)
        except Exception as error:
            _logger.warning('TraceRoot upload failed (%s)', getattr(error, 'code', type(error).__name__))
        finally:
            _queue.task_done()


def flush(timeout=2):
    with _queue.all_tasks_done:
        return _queue.all_tasks_done.wait_for(lambda: not _queue.unfinished_tasks, timeout)


def _publish(run, key):
    global _worker
    with _worker_lock:
        if _worker is None:
            _worker = Thread(target=_export_loop, name='traceroot-export', daemon=True)
            _worker.start()
            atexit.register(flush)
    try:
        _queue.put_nowait((key, run.payload()))
    except Full:
        _logger.warning('TraceRoot queue is full; dropped a trace')


@contextmanager
def monitor_run(workflow):
    key = os.environ.get('TRACEROOT_API_KEY')
    if not key or _active.get() is not None:
        yield
        return
    run = Run(workflow)
    token = _active.set(run)
    try:
        yield
    except Exception as error:
        run.record('worker.failed', 'ERROR', {'exception_type': type(error).__name__})
        raise
    finally:
        _active.reset(token)
        if run.events:
            try:
                _publish(run, key)
            except Exception as error:
                _logger.warning('TraceRoot export unavailable (%s)', type(error).__name__)


def capture(event, severity, fields):
    if event not in EVENTS:
        return
    run = _active.get()
    if run is not None:
        run.record(event, severity, fields)
    elif event in SYSTEM_EVENTS and os.environ.get('TRACEROOT_API_KEY'):
        with monitor_run('system'):
            _active.get().record(event, severity, fields)


def investigation_result(record):
    if _active.get() is None:
        return
    result = record.get('result') or {}
    if not isinstance(result, dict):
        return
    findings = result.get('findings') or ()
    unverified = sum(isinstance(row, dict) and row.get('importance') in ('required', 'material')
                     and row.get('applicability') != 'NOT_APPLICABLE'
                     and row.get('requirement_status') != 'MET' for row in findings)
    fields = {'case_status': record.get('status'), 'result_fresh': record.get('result_fresh'),
              'verdict': result.get('suitability'), 'required_unverified': unverified}
    capture('monitor.investigation_result', 'INFO', fields)
    if record.get('result_fresh') and result.get('suitability') == 'SUITABLE' and unverified:
        capture('monitor.unverified_recommendation', 'ERROR', fields)


def load_checkout_credentials(root, environment):
    from .config_env import read_env_file
    values = read_env_file(root / '.env.traceroot')
    for key in CREDENTIALS:
        if key in values:
            environment.setdefault(key, values[key])
