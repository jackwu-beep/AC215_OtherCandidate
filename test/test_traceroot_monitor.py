"""TraceRoot monitor: redaction, failure classification, bounded upload and a decodable OTLP wire format."""
import json
import os
import struct
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from inspectbeforebuy_api import traceroot_monitor as monitor
from inspectbeforebuy_api.observability import emit


def read_varint(data, pos):
    shift, value = 0, 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, pos
        shift += 7


def decode(data):
    """Minimal protobuf wire decoder: returns {field_number: [values]} with nested bytes left raw."""
    fields, pos = {}, 0
    while pos < len(data):
        key, pos = read_varint(data, pos)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = read_varint(data, pos)
        elif wire == 1:
            value, pos = data[pos:pos + 8], pos + 8
        elif wire == 2:
            length, pos = read_varint(data, pos)
            value, pos = data[pos:pos + length], pos + length
        else:
            raise ValueError('unsupported wire type ' + str(wire))
        fields.setdefault(number, []).append(value)
    return fields


def attribute(raw):
    pair = decode(raw)
    key = pair[1][0].decode()
    any_value = decode(pair[2][0])
    if 1 in any_value:
        return key, any_value[1][0].decode()
    if 2 in any_value:
        return key, bool(any_value[2][0])
    if 3 in any_value:
        return key, any_value[3][0]
    return key, struct.unpack('<d', any_value[4][0])[0]


def spans_of(payload):
    request = decode(payload)
    resource_spans = decode(request[1][0])
    resource = dict(attribute(a) for a in decode(resource_spans[1][0])[1])
    scope_spans = decode(resource_spans[2][0])
    scope = decode(scope_spans[1][0])[1][0].decode()
    spans = []
    for raw in scope_spans[2]:
        fields = decode(raw)
        spans.append({'trace_id': fields[1][0], 'span_id': fields[2][0], 'parent': fields.get(4, [b''])[0],
                      'name': fields[5][0].decode(), 'kind': fields[6][0],
                      'start': int.from_bytes(fields[7][0], 'little'), 'end': int.from_bytes(fields[8][0], 'little'),
                      'attributes': dict(attribute(a) for a in fields.get(9, [])),
                      'status': decode(fields[15][0]).get(3, [0])[0]})
    return resource, scope, spans


class WireFormatTests(unittest.TestCase):
    def test_payload_is_a_valid_export_request_with_root_and_children(self):
        with patch.dict(os.environ, {'TRACEROOT_GIT_REPO': 'owner/repo', 'IBB_CODE_REF': 'a' * 40}):
            run = monitor.Run('goal.investigate', demo=False)
            run.record('goal.step_started', 'INFO', {'tool': 'INVESTIGATE', 'goal_id': 'pg_secret', 'request_id': 'r1'})
            run.record('model.completed', 'INFO', {'status': 'SUCCEEDED', 'duration_ms': 12.5, 'prompt_tokens': 10, 'completion_tokens': 3, 'total_tokens': 13})
            run.record('job.failed', 'ERROR', {'exception_type': 'ValueError'})
            resource, scope, spans = spans_of(run.payload())
        self.assertEqual(resource, {'service.name': 'inspectbeforebuy', 'deployment.environment.name': 'inspectbeforebuy-live'})
        self.assertEqual(scope, 'inspectbeforebuy.runtime')
        root, *children = spans
        self.assertEqual((root['name'], root['parent'], root['status']), ('inspectbeforebuy.live.goal.investigate', b'', 2))
        self.assertEqual(root['attributes']['traceroot.git.repo'], 'owner/repo')
        self.assertEqual(json.loads(root['attributes']['output.value']), {'monitor_status': 'FAILED', 'failure_events': ['job.failed']})
        self.assertEqual([c['name'] for c in children], ['goal.step_started', 'model.completed', 'job.failed'])
        self.assertTrue(all(c['parent'] == root['span_id'] and c['trace_id'] == root['trace_id'] for c in children))
        self.assertTrue(all(root['start'] <= c['start'] <= c['end'] <= root['end'] for c in children))
        llm = children[1]['attributes']
        self.assertEqual((llm['openinference.span.kind'], llm['llm.token_count.prompt'], llm['llm.token_count.total']), ('LLM', 10, 13))
        self.assertNotIn('pg_secret', run.payload().decode('latin-1'))
        self.assertNotIn('r1', json.loads(children[0]['attributes']['output.value']).values())

    def test_attribute_types_round_trip(self):
        raw = monitor._attribute(9, 'k', True) + monitor._attribute(9, 'n', 7) + monitor._attribute(9, 'f', 2.5) + monitor._attribute(9, 's', 'x')
        self.assertEqual(dict(attribute(a) for a in decode(raw)[9]), {'k': True, 'n': 7, 'f': 2.5, 's': 'x'})

    def test_failed_results_mark_the_child_span_and_expected_deferrals_do_not(self):
        run = monitor.Run('goal.plan', demo=True)
        run.record('goal.step_failed', 'ERROR', {'tool': 'PLAN', 'error_code': 'goal_model_budget_exhausted'})
        run.record('monitor.goal_result', 'INFO', {'case_status': 'NEEDS_ATTENTION', 'status': 'NEEDS_ATTENTION', 'error_code': 'x'})
        run.record('monitor.goal_result', 'INFO', {'case_status': None, 'status': 'DECISION_READY', 'recommendations': 2})
        _, _, spans = spans_of(run.payload())
        self.assertEqual(spans[0]['name'], 'inspectbeforebuy.demo.goal.plan')
        by_name = {(s['name'], json.loads(s['attributes']['output.value']).get('status')): s['status'] for s in spans[1:]}
        self.assertEqual(by_name[('goal.step_failed', 'EXPECTED_DEFERRAL')], 1)
        self.assertEqual(by_name[('monitor.goal_result', 'NEEDS_ATTENTION')], 2)
        self.assertEqual(by_name[('monitor.goal_result', 'DECISION_READY')], 1)
        self.assertEqual(sorted(run.failures), ['monitor.goal_result'])

    def test_event_list_is_bounded_but_failures_survive(self):
        run = monitor.Run('tracker')
        for _ in range(300):
            run.record('tool.completed', 'INFO', {'tool': 'read_source', 'status': 'SUCCEEDED'})
        run.record('worker.failed', 'ERROR', {'exception_type': 'RuntimeError'})
        _, _, spans = spans_of(run.payload())
        self.assertEqual(len(spans), 1 + 256 + 1)
        self.assertEqual(spans[-1]['name'], 'worker.failed')


class CaptureTests(unittest.TestCase):
    def setUp(self):
        monitor._active.set(None)
        self.sent = []
        self.publish = patch.object(monitor, '_publish', side_effect=lambda run, key: self.sent.append(run))
        self.publish.start()

    def tearDown(self):
        self.publish.stop()

    def test_without_a_key_nothing_is_recorded_or_published(self):
        with patch.dict(os.environ, {}, clear=True):
            with monitor.monitor_run('investigation'):
                emit('job.started', queue_ms=3)
                emit('job.failed', severity='ERROR', exception_type='ValueError')
            emit('monitor.worker_unavailable', severity='ERROR')
        self.assertEqual(self.sent, [])

    def test_run_collects_emitted_events_and_publishes_once(self):
        with patch.dict(os.environ, {'TRACEROOT_API_KEY': 'tr-test'}):
            with monitor.monitor_run('goal.search'):
                emit('goal.step_started', tool='SEARCH')
                emit('audit.recorded', tool='search_web', status='SUCCEEDED')
                with monitor.monitor_run('nested'):
                    emit('tool.completed', tool='search_web', status='SUCCEEDED')
                emit('request.started', route='/x')
        self.assertEqual(len(self.sent), 1)
        run = self.sent[0]
        self.assertEqual(run.workflow, 'goal.search')
        self.assertEqual([e[0] for e in run.events], ['goal.step_started', 'audit.recorded', 'tool.completed'])
        self.assertEqual(run.failures, {})

    def test_exception_inside_run_is_recorded_and_reraised(self):
        with patch.dict(os.environ, {'TRACEROOT_API_KEY': 'tr-test'}):
            with self.assertRaises(RuntimeError):
                with monitor.monitor_run('tracker'):
                    raise RuntimeError('boom')
        self.assertEqual(sorted(self.sent[0].failures), ['worker.failed'])

    def test_system_events_outside_a_run_become_their_own_trace(self):
        with patch.dict(os.environ, {'TRACEROOT_API_KEY': 'tr-test'}):
            emit('monitor.expired_lease', severity='ERROR')
            emit('job.failed', severity='ERROR', exception_type='ValueError')
        self.assertEqual([r.workflow for r in self.sent], ['system'])
        self.assertEqual(sorted(self.sent[0].failures), ['monitor.expired_lease'])

    def test_investigation_result_flags_fresh_suitable_with_unverified_required_checks(self):
        with patch.dict(os.environ, {'TRACEROOT_API_KEY': 'tr-test'}):
            with monitor.monitor_run('investigation'):
                monitor.investigation_result({'status': 'COMPLETE', 'result_fresh': True, 'result': {'suitability': 'SUITABLE', 'findings': [
                    {'importance': 'required', 'applicability': 'APPLICABLE', 'requirement_status': 'UNKNOWN'},
                    {'importance': 'preferred', 'applicability': 'APPLICABLE', 'requirement_status': 'UNKNOWN'},
                    {'importance': 'required', 'applicability': 'NOT_APPLICABLE', 'requirement_status': 'UNKNOWN'}]}})
            with monitor.monitor_run('investigation'):
                monitor.investigation_result({'status': 'WAITING', 'result_fresh': True, 'result': {'suitability': 'INSUFFICIENTLY_VERIFIED', 'findings': [
                    {'importance': 'required', 'applicability': 'APPLICABLE', 'requirement_status': 'UNKNOWN'}]}})
        flagged, waiting = self.sent
        self.assertEqual(sorted(flagged.failures), ['monitor.unverified_recommendation'])
        self.assertEqual(flagged.events[0][3]['required_unverified'], 1)
        self.assertEqual(waiting.failures, {})


class SendTests(unittest.TestCase):
    def test_endpoint_accepts_cloud_and_loopback_only(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(monitor.endpoint(), 'https://app.traceroot.ai/api/v1/public/traces')
        self.assertEqual(monitor.endpoint('http://127.0.0.1:8000/'), 'http://127.0.0.1:8000/api/v1/public/traces')
        for bad in ('http://example.com', 'https://user:pw@app.traceroot.ai', 'https://app.traceroot.ai/other', 'ftp://x'):
            with self.assertRaises(ValueError):
                monitor.endpoint(bad)

    def test_send_retries_retryable_errors_once_and_never_follows_redirects(self):
        attempts = []
        class Opener:
            def open(self, request, timeout):
                attempts.append((request.full_url, request.get_header('Authorization'), timeout))
                if len(attempts) == 1:
                    raise HTTPError(request.full_url, 503, 'busy', {}, None)
                class Response:
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                return Response()
        with patch.object(monitor, 'build_opener', return_value=Opener()), patch.object(monitor.time, 'sleep'):
            monitor.send('tr-key', b'payload', host='https://app.traceroot.ai')
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0][1], 'Bearer tr-key')
        self.assertIsNone(monitor._NoRedirect().redirect_request(None, None, 302, '', {}, 'https://elsewhere'))

    def test_send_raises_on_client_errors_and_repeated_network_failures(self):
        class Opener:
            def __init__(self, error): self.error = error
            def open(self, request, timeout): raise self.error
        with patch.object(monitor, 'build_opener', return_value=Opener(HTTPError('u', 401, 'no', {}, None))), patch.object(monitor.time, 'sleep') as sleep:
            with self.assertRaises(HTTPError):
                monitor.send('tr-key', b'x')
            sleep.assert_not_called()
        with patch.object(monitor, 'build_opener', return_value=Opener(URLError('down'))), patch.object(monitor.time, 'sleep'):
            with self.assertRaises(URLError):
                monitor.send('tr-key', b'x')

    def test_publish_queues_and_export_loop_tolerates_failures(self):
        calls = []
        def fake_send(key, payload):
            calls.append(key)
            if len(calls) == 1:
                raise URLError('down')
        with patch.object(monitor, 'send', side_effect=fake_send):
            run = monitor.Run('tracker')
            run.record('job.finished', 'INFO', {'case_status': 'WAITING'})
            monitor._publish(run, 'tr-key')
            monitor._publish(run, 'tr-key')
            self.assertTrue(monitor.flush(timeout=5))
        self.assertEqual(calls, ['tr-key', 'tr-key'])

    def test_checkout_credentials_do_not_override_the_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            from pathlib import Path
            root = Path(folder)
            (root / '.env.traceroot').write_text('TRACEROOT_API_KEY=tr-file\nTRACEROOT_GIT_REPO=owner/repo\nOTHER=x\n')
            environment = {'TRACEROOT_API_KEY': 'tr-env'}
            monitor.load_checkout_credentials(root, environment)
            self.assertEqual(environment, {'TRACEROOT_API_KEY': 'tr-env', 'TRACEROOT_GIT_REPO': 'owner/repo'})


if __name__ == '__main__':
    unittest.main()
