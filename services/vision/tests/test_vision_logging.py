"""Structured request logs for Cloud Logging: correlation IDs, outcomes and no image content."""
import asyncio
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'services/vision/src')]

from inspectbeforebuy_vision.main import create_app


async def request(app, path, method='GET', body=None, headers=()):
    messages = []
    async def receive():
        return {'type': 'http.request', 'body': json.dumps(body).encode() if body is not None else b'', 'more_body': False}
    async def send(message):
        messages.append(message)
    scope = {'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1', 'method': method,
             'path': path, 'raw_path': path.encode(), 'query_string': b'',
             'headers': [(b'content-type', b'application/json'), *headers],
             'server': ('test', 8002), 'client': ('test', 123), 'scheme': 'http', 'root_path': ''}
    await app(scope, receive, send)
    return messages[0]['status'], dict(messages[0]['headers'])


def logged(app, *calls):
    """Run requests against an app without model assets; return responses and parsed stdout log lines."""
    output = io.StringIO()
    async def run():
        async with app.router.lifespan_context(app):
            return [await request(app, *c) for c in calls]
    with contextlib.redirect_stdout(output):
        responses = asyncio.run(run())
    return responses, [json.loads(line) for line in output.getvalue().splitlines()]


class RequestLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_model_is_logged_once_at_startup(self):
        _, events = logged(self.app)
        self.assertEqual([(e['severity'], e['message'], e['service']) for e in events],
                         [('ERROR', 'model.unavailable', 'vision')])

    def test_successful_health_probes_are_not_logged(self):
        (response,), events = logged(self.app, ('/health',))
        self.assertEqual(response[0], 200)
        self.assertEqual([e['message'] for e in events], ['model.unavailable'])

    def test_failed_request_is_logged_with_status_duration_and_echoed_id(self):
        supplied = 'trace-1234abcd'
        (response,), events = logged(self.app, ('/predict', 'POST', {'data_base64': 'YQ=='}, [(b'x-request-id', supplied.encode())]))
        self.assertEqual(response[0], 503)
        self.assertEqual(response[1][b'x-request-id'], supplied.encode())
        event = events[-1]
        self.assertEqual((event['severity'], event['message'], event['route'], event['method'], event['http_status'], event['request_id']),
                         ('ERROR', 'request.completed', '/predict', 'POST', 503, supplied))
        self.assertGreaterEqual(event['duration_ms'], 0)
        self.assertNotIn('YQ==', json.dumps(events))

    def test_invalid_request_id_is_replaced_and_validation_errors_are_warnings(self):
        (response,), events = logged(self.app, ('/predict', 'POST', {'data_base64': 'YQ==', 'extra': 1}, [(b'x-request-id', b'bad id!')]))
        self.assertEqual(response[0], 422)
        event = events[-1]
        self.assertEqual((event['severity'], event['http_status']), ('WARNING', 422))
        self.assertRegex(event['request_id'], r'^[0-9a-f]{32}$')
        self.assertEqual(response[1][b'x-request-id'], event['request_id'].encode())


if __name__ == '__main__':
    unittest.main()
