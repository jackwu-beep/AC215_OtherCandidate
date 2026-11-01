from concurrent.futures import ThreadPoolExecutor
from io import StringIO
import json
import logging
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from inspectbeforebuy_api.llm import JsonModel, ModelError, ModelSettings
from inspectbeforebuy_api.monitoring import summarize
from inspectbeforebuy_api.observability import JsonFormatter, bound, context, emit, threaded, usage_fields
from inspectbeforebuy_api.provider_budget import ProviderBudget
from test import test_investigator as fixtures


class ObservabilityTests(unittest.TestCase):
    def capture(self, operation):
        stream = StringIO()
        logger = logging.getLogger('inspectbeforebuy.events')
        previous = logger.handlers[:]
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter())
        logger.handlers = [handler]
        try:
            operation()
        finally:
            logger.handlers = previous
        return [json.loads(line) for line in stream.getvalue().splitlines()]

    def test_json_allowlist_excludes_private_bodies_and_query_strings(self):
        rows = self.capture(lambda: emit('test.event', prompt='SECRET-PROMPT', authorization='SECRET-TOKEN',
            error_code='invalid_input', route='/investigations/{case_id}', status='FAILED'))
        self.assertEqual(rows[0]['error_code'], 'invalid_input')
        self.assertNotIn('SECRET', json.dumps(rows))

    def test_context_is_reset_after_exceptions(self):
        with self.assertRaises(ValueError), bound(case_id='case-a'):
            raise ValueError('fixture')
        self.assertNotIn('case_id', context())

    def test_parallel_jobs_and_child_threads_keep_their_own_context(self):
        barrier = threading.Barrier(2)
        def task(name):
            with bound(case_id=name):
                barrier.wait()
                child = threading.Thread(target=threaded(lambda: emit('test.child')))
                child.start(); child.join()
                emit('test.parent')
        def run():
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(task, ['case-a', 'case-b']))
        rows = self.capture(run)
        self.assertEqual(sorted(r['case_id'] for r in rows), ['case-a', 'case-a', 'case-b', 'case-b'])
        self.assertNotIn('case_id', context())

    def test_cloud_trace_is_written_only_for_valid_identifiers(self):
        with patch.dict('os.environ', {'GOOGLE_CLOUD_PROJECT': 'fixture-project'}):
            rows = self.capture(lambda: emit('test.trace', trace_id='a' * 32))
        self.assertEqual(rows[0]['logging.googleapis.com/trace'], 'projects/fixture-project/traces/' + 'a' * 32)

    def test_unknown_partial_invalid_and_zero_usage_are_distinct(self):
        self.assertEqual(usage_fields(None)['total_tokens'], None)
        self.assertFalse(usage_fields('invalid')['usage_known'])
        self.assertFalse(usage_fields({'total_tokens': True})['usage_known'])
        self.assertFalse(usage_fields({'total_tokens': -1})['usage_known'])
        self.assertTrue(usage_fields({'completion_tokens': 0})['usage_known'])
        self.assertIsNone(usage_fields({'completion_tokens': 5})['total_tokens'])

    def test_malformed_response_preserves_usage_without_logging_raw_content(self):
        model = JsonModel(ModelSettings('openai_compatible', 'https://fixture.invalid', 'fixture-model', 'secret'),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json={'id': 'provider-1',
                'choices': [{'finish_reason': 'length', 'message': {'content': 'PRIVATE-PARTIAL'}}],
                'usage': {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15}})))
        def run():
            with self.assertRaises(ModelError) as caught:
                model.complete([])
            self.assertEqual(caught.exception.receipt['usage']['total_tokens'], 15)
        rows = self.capture(run)
        self.assertNotIn('PRIVATE', json.dumps(rows))
        self.assertEqual(rows[-1]['total_tokens'], 15)
        self.assertEqual(rows[-1]['status'], 'FAILED')
        self.assertEqual(rows[-1]['origin'], 'fixture')

    def test_authentication_failure_has_no_dispatch_event(self):
        model = JsonModel(ModelSettings())
        def run():
            with self.assertRaises(ModelError):
                model.complete([])
        rows = self.capture(run)
        self.assertFalse(rows[-1]['dispatched'])
        self.assertFalse(any(r['event'] == 'model.dispatched' for r in rows))

    def test_http_error_and_timeout_have_unknown_usage(self):
        for failure in ('http', 'timeout'):
            def respond(request):
                if failure == 'timeout':
                    raise httpx.ReadTimeout('PRIVATE-URL', request=request)
                return httpx.Response(503, text='PRIVATE-PROVIDER-BODY')
            model = JsonModel(ModelSettings('openai_compatible', 'https://fixture.invalid', 'fixture-model', 'secret'),
                transport=httpx.MockTransport(respond))
            def run():
                with self.assertRaises(ModelError):model.complete([])
            rows = self.capture(run)
            self.assertIsNone(rows[-1]['total_tokens'])
            self.assertNotIn('PRIVATE', json.dumps(rows))

    def test_budget_retains_error_receipt_and_reservation_is_not_refunded(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ProviderBudget(Path(tmp) / 'budget.sqlite3', limit=1)
            def fail(messages):
                raise ModelError('model_output_incomplete', receipt={'provider_request_id': 'provider-1',
                    'usage': {'completion_tokens': 5}, 'raw_content': 'PRIVATE', 'dispatched': True, 'origin': 'live_provider'})
            with self.assertRaises(ModelError), bound(case_id='case-a'):
                ledger.complete(fail, [], 1, 'fixture')
            with ledger.connect() as db:
                status, body = db.execute('SELECT status,payload FROM provider_requests').fetchone()
            payload = json.loads(body)
            self.assertEqual(status, 'FAILED')
            self.assertEqual(payload['usage'], {'completion_tokens': 5})
            self.assertEqual(payload['correlation']['case_id'], 'case-a')
            self.assertNotIn('PRIVATE', body)
            self.assertEqual(ledger.remaining, 0)

    def test_logging_failure_does_not_change_business_outcome(self):
        with patch('inspectbeforebuy_api.observability.configure', side_effect=RuntimeError('sink unavailable')):
            emit('test.event')

    def test_invalid_json_preserves_provider_receipt_and_usage(self):
        model = JsonModel(ModelSettings('openai_compatible', 'https://fixture.invalid', 'fixture-model', 'secret'),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json={'id': 'provider-bad-json',
                'choices': [{'message': {'content': '{PRIVATE'}}], 'usage': {'total_tokens': 11}})))
        with self.assertRaises(ModelError) as caught:
            model.complete([])
        self.assertEqual(caught.exception.receipt['usage']['total_tokens'], 11)
        self.assertEqual(caught.exception.receipt['provider_request_id'], 'provider-bad-json')

    def test_budget_block_happens_before_provider_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ProviderBudget(Path(tmp) / 'budget.sqlite3', limit=1)
            ledger.reserve(1, 'already-spent')
            with patch.object(JsonModel, '_complete', side_effect=AssertionError('no_dispatch')):
                with self.assertRaises(ModelError):ledger.complete(JsonModel(ModelSettings())._complete, [], 1, 'blocked')

    def test_framework_exception_formatter_never_serializes_private_error_text(self):
        try:
            raise RuntimeError('PRIVATE-ERROR-TEXT')
        except RuntimeError:
            import sys
            record = logging.LogRecord('uvicorn.error', logging.ERROR, __file__, 1, 'PRIVATE-URL', (), sys.exc_info())
        value = JsonFormatter().format(record)
        self.assertNotIn('PRIVATE', value)
        self.assertEqual(json.loads(value)['exception_type'], 'RuntimeError')

    def test_http_failure_preserves_provider_request_id_and_returned_usage(self):
        model = JsonModel(ModelSettings('openai_compatible', 'https://fixture.invalid', 'fixture-model', 'secret'),
            transport=httpx.MockTransport(lambda r: httpx.Response(429, headers={'x-request-id': 'limited-1'},
                json={'error': 'PRIVATE', 'usage': {'total_tokens': 3}})))
        with self.assertRaises(ModelError) as caught:model.complete([])
        self.assertEqual(caught.exception.receipt['provider_request_id'], 'limited-1')
        self.assertEqual(caught.exception.receipt['usage']['total_tokens'], 3)


class RequestCorrelationTests(unittest.TestCase):
    setUp = fixtures.InvestigatorTests.setUp
    tearDown = fixtures.InvestigatorTests.tearDown

    def test_queue_worker_and_tools_keep_origin_request_after_http_returns(self):
        with self.assertLogs('inspectbeforebuy.events', level='INFO') as logs:
            response = self.client.post('/investigations', json={**fixtures.payload(), 'event_id': 'http-case'},
                headers={'X-Request-ID': 'a' * 32})
            identity = response.json()['case_id']
            self.engine.run_once()
        rows = [r.telemetry for r in logs.records]
        jobs = [r for r in rows if r['event'] == 'job.started']
        self.assertEqual(jobs[0]['origin_request_id'], 'a' * 32)
        self.assertEqual(jobs[0]['case_id'], identity)
        self.assertTrue(any(r['event'] == 'tool.finished' and r['case_id'] == identity for r in rows))
        self.assertEqual(response.headers['x-request-id'], 'a' * 32)
        self.assertNotIn('request_id', context())
        self.assertTrue(any(r['event'] == 'tool.completed' and r['duration_ms'] >= 0 for r in rows))
        with self.assertLogs('inspectbeforebuy.events') as reads:
            self.client.get('/investigations/' + identity)
        self.assertEqual(reads.records[-1].telemetry['case_id'], identity)

    def test_untrusted_request_id_and_query_do_not_enter_logs(self):
        with self.assertLogs('inspectbeforebuy.events', level='INFO') as logs:
            response = self.client.get('/health?code=PRIVATE-CODE', headers={'X-Request-ID': 'PRIVATE-HEADER'})
        self.assertNotIn('PRIVATE', json.dumps([r.telemetry for r in logs.records]))
        self.assertEqual(len(response.headers['x-request-id']), 32)

    def test_validation_errors_have_status_without_body(self):
        with self.assertLogs('inspectbeforebuy.events', level='INFO') as logs:
            self.assertEqual(self.client.post('/investigations', json={'private': 'PRIVATE-BODY'}).status_code, 422)
        self.assertEqual(logs.records[-1].telemetry['http_status'], 422)
        self.assertNotIn('PRIVATE', json.dumps([r.telemetry for r in logs.records]))

    def test_monitoring_is_readonly_and_fixtures_are_not_live_model_requests(self):
        record = self.engine.repo.create(fixtures.payload(), 'monitor')
        self.engine.run_once()
        before = self.engine.repo.trace(record['case_id'])
        value = summarize(self.app.state.store.root, case_id=record['case_id'])
        self.assertEqual(value['fixture_completions'], 2)
        self.assertEqual(value['confirmed_live_dispatches'], 0)
        self.assertEqual(value['case_statuses'], {'COMPLETE': 1})
        self.assertEqual(before, self.engine.repo.trace(record['case_id']))

    def test_usage_snapshot_separates_unknown_partial_fixture_and_other_case(self):
        record = self.engine.repo.create(fixtures.payload(), 'usage')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'budget.sqlite3'
            ledger = ProviderBudget(path, limit=4)
            def error(messages):
                raise ModelError('model_output_incomplete', receipt={'origin': 'live_provider', 'dispatched': True,
                    'usage': {'completion_tokens': 5}, 'provider_request_id': 'fixture-receipt'})
            with bound(case_id=record['case_id']), self.assertRaises(ModelError):ledger.complete(error, [], 1, 'partial')
            with bound(case_id=record['case_id']), self.assertRaises(ModelError):
                ledger.complete(lambda m: (_ for _ in ()).throw(ModelError('model_timeout',
                    receipt={'origin': 'live_provider', 'dispatched': True})), [], 1, 'timeout')
            with bound(case_id='different-case'):
                ledger.complete(lambda m: SimpleNamespace(request_id='fixture', usage={'total_tokens': 900},
                    telemetry={'origin': 'fixture', 'dispatched': True}), [], 1, 'fixture')
            ledger.reserve(2, 'crashed-before-receipt')
            result = summarize(self.app.state.store.root, budget_path=path, case_id=record['case_id'])
            self.assertEqual(result['budget_reservations'], 2)
            self.assertEqual(result['confirmed_live_dispatches'], 2)
            self.assertEqual(result['known_token_subtotals']['completion_tokens'], 5)
            self.assertEqual(result['unknown_token_fields']['total_tokens'], 2)
            self.assertEqual(result['budget_unattributed_rows'], 1)

    def test_unhandled_http_failure_is_correlated_without_exception_body(self):
        @self.app.get('/fixture-error')
        def fail():raise RuntimeError('PRIVATE-EXCEPTION-TEXT')
        with TestClient(self.app, raise_server_exceptions=False) as client, self.assertLogs('inspectbeforebuy.events') as logs:
            response = client.get('/fixture-error')
        self.assertEqual(response.status_code, 500)
        self.assertEqual(logs.records[-1].telemetry['exception_type'], 'RuntimeError')
        self.assertNotIn('PRIVATE', json.dumps([r.telemetry for r in logs.records]))
