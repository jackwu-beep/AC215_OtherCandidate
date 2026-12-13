from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from datetime import datetime, timezone
import json
import logging
import math
import os
import re
import sys
import time
from uuid import uuid4

from .traceroot_monitor import capture as capture_trace_event


_context = ContextVar('ibb_observability', default={})
FIELDS = frozenset(('request_id', 'origin_request_id', 'case_id', 'goal_id', 'candidate_id', 'handoff_id', 'revision', 'job_id', 'generation',
    'model_role', 'model_call_id', 'provider_request_id', 'provider', 'model', 'origin', 'status',
    'error_code', 'exception_type', 'tool', 'attempt', 'duration_ms', 'queue_ms', 'route', 'method',
    'http_status', 'dispatched', 'usage_known', 'prompt_tokens', 'completion_tokens', 'total_tokens',
    'cache_usage_status', 'cache_hit_tokens', 'cache_miss_tokens',
    'budget_request_id', 'remaining', 'trace_id', 'task_id', 'message_id', 'transport', 'previous_status',
    'case_status', 'lifecycle', 'result_fresh', 'result_invalidated', 'source_call_id'))
CORRELATION = frozenset(('request_id', 'origin_request_id', 'case_id', 'revision', 'job_id', 'generation', 'trace_id'))


def safe_fields(values):
    result = {}
    for key, value in values.items():
        if key not in FIELDS:
            continue
        if value is None or type(value) is bool:
            result[key] = value
        elif type(value) in (int, float) and math.isfinite(value) and value >= 0:
            result[key] = value
        elif isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_./:{} -]{1,200}', value):
            result[key] = value
    return result


def context():
    return dict(_context.get())


def correlation():
    return {k: v for k, v in context().items() if k in CORRELATION}


@contextmanager
def bound(**values):
    token = _context.set({**context(), **safe_fields(values)})
    try:
        yield
    finally:
        _context.reset(token)


def usage_fields(usage):
    from .cache_usage import cache_fields
    usage = usage if isinstance(usage, dict) else {}
    values = {key: value for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')
        if type(value := (usage or {}).get(key)) is int and value >= 0}
    return {'usage_known': bool(values), **cache_fields(usage), **{key: values.get(key) for key in
        ('prompt_tokens', 'completion_tokens', 'total_tokens')}}


class JsonFormatter(logging.Formatter):
    def format(self, record):
        event = getattr(record, 'telemetry', None)
        if event is None:
            event = {'event': 'server.error' if record.levelno >= logging.ERROR else 'server.lifecycle',
                'exception_type': record.exc_info[0].__name__ if record.exc_info else None}
        value = {'timestamp': datetime.now(timezone.utc).isoformat(), 'severity': record.levelname,
            'service': os.getenv('IBB_SERVICE', 'api'), 'revision_name': os.getenv('K_REVISION', 'local'),
            'code_ref': os.getenv('IBB_CODE_REF', 'unknown'), **event}
        trace = value.get('trace_id')
        project = os.getenv('GOOGLE_CLOUD_PROJECT') or os.getenv('LLM_GOOGLE_PROJECT')
        if trace and project and re.fullmatch(r'[a-f0-9]{32}', trace):
            value['logging.googleapis.com/trace'] = 'projects/' + project + '/traces/' + trace
        return json.dumps(value, allow_nan=False, separators=(',', ':'))


def configure():
    logger = logging.getLogger('inspectbeforebuy.events')
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logging.getLogger('uvicorn.access').disabled = True
    for name in ('uvicorn', 'uvicorn.error', 'httpx', 'httpcore'):
        framework = logging.getLogger(name)
        if not any(isinstance(h.formatter, JsonFormatter) for h in framework.handlers):
            handler = logging.StreamHandler(sys.stderr)
            handler.setFormatter(JsonFormatter())
            framework.handlers = [handler]
        framework.propagate = False


def emit(event, *, severity='INFO', **fields):
    try:
        if not re.fullmatch(r'[a-z][a-z0-9_.]{0,79}', event):
            return
        configure()
        safe = safe_fields({**context(), **fields})
        logging.getLogger('inspectbeforebuy.events').log(getattr(logging, severity), '',
            extra={'telemetry': {'event': event, **safe}})
        capture_trace_event(event, severity, safe)
    except Exception:
        pass


def threaded(operation):
    snapshot = copy_context()
    return lambda: snapshot.run(operation)


class RequestLogging:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = dict(scope.get('headers', []))
        supplied = headers.get(b'x-request-id', b'').decode('ascii', 'ignore')
        request_id = supplied if re.fullmatch(r'[a-f0-9]{32}|[a-f0-9-]{36}', supplied) else uuid4().hex
        trace = headers.get(b'x-cloud-trace-context', b'').decode('ascii', 'ignore').split('/')[0]
        trace = trace if re.fullmatch(r'[a-f0-9]{32}', trace) else None
        status, error, started = 500, None, time.monotonic()
        async def respond(message):
            nonlocal status
            if message['type'] == 'http.response.start':
                status = message['status']
                message = {**message, 'headers': [(k, v) for k, v in message.get('headers', [])
                    if k.lower() != b'x-request-id'] + [(b'x-request-id', request_id.encode())]}
            await send(message)
        with bound(request_id=request_id, origin_request_id=request_id, trace_id=trace):
            try:
                await self.app(scope, receive, respond)
            except BaseException as exc:
                error = type(exc).__name__
                raise
            finally:
                route = getattr(scope.get('route'), 'path', 'unmatched')
                case = scope.get('path_params', {}).get('case_id', '')
                emit('http.completed', method=scope['method'], route=route, http_status=status,
                    case_id=case if re.fullmatch(r'inv_[a-f0-9]{32}', case) else None,
                    duration_ms=round((time.monotonic() - started) * 1000, 3), exception_type=error,
                    severity='ERROR' if status >= 500 else 'INFO')
