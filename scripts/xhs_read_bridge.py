import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]
from inspectbeforebuy_api.community_sources import note_id

BRIDGE_VERSION = 'xhs-read-bridge-v2'


class Bridge:
    def __init__(self, command, token, gate):
        self.command, self.token, self.gate = command, token, gate
        self.lock = threading.Lock()
        self.unavailable_until = {}

    def execute(self, action, body):
        if action not in ('search', 'read', 'comments') or not isinstance(body, dict) or set(body) != {'value'}:
            raise ValueError('read_only_action_required')
        gate = json.loads(self.gate.read_text())
        if gate.get('passed') is not True or gate.get('scope') != 'search_note_loaded_comments':
            raise ValueError('experiment_gate_not_passed')
        if self.unavailable_until.get(action, 0) > time.monotonic():
            return {'ok': False, 'channel': 'xiaohongshu', 'action': action, 'items': [],
                'error': {'code': 'NEED_LOGIN', 'message': 'This action is temporarily unavailable; operator check pending'},
                'meta': {'cached_unavailable': True, 'buyer_login_required': False}}
        value = body['value']
        if action == 'search':
            if not isinstance(value, str) or not 3 <= len(value) <= 500 or value.startswith('-'):
                raise ValueError('query_invalid')
        else:
            note_id(value)
        args = [str(self.command), 'xiaohongshu', action, value, '--backend', 'opencli', '--timeout', '40']
        if action == 'search':
            args += ['--limit', '5']
        elif action == 'comments':
            args += ['--limit', '10']
        if not self.lock.acquire(blocking=False):
            raise ValueError('browser_busy')
        try:
            result = subprocess.run(args, capture_output=True, timeout=46, check=False)
            if len(result.stdout) > 2 * 1024 * 1024:
                raise ValueError('response_size_limit')
            data = json.loads(result.stdout)
            if isinstance(data, dict) and (data.get('error') or {}).get('code') == 'NEED_LOGIN':
                self.unavailable_until[action] = time.monotonic() + 300
            elif isinstance(data, dict) and data.get('ok') is True:
                self.unavailable_until.pop(action, None)
            return data
        finally:
            self.lock.release()


def serve(command, token_file, gate, port):
    bridge = Bridge(command, token_file.read_text().strip(), gate)
    if len(bridge.token) < 32:
        raise ValueError('bridge_token_invalid')
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if not hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + bridge.token):
                self.send_error(401)
                return
            if self.path != '/health':
                self.send_error(404)
                return
            gate_data = json.loads(bridge.gate.read_text())
            raw = json.dumps({'service': 'inspectbeforebuy-xhs-read-bridge', 'ready': gate_data.get('passed') is True,
                'version': BRIDGE_VERSION, 'buyer_login_required': False, 'session_owner': 'operator_dedicated_profile',
                'unavailable_actions': [a for a, until in bridge.unavailable_until.items() if until > time.monotonic()],
                'scope': gate_data.get('scope'), 'actions': ['search', 'read', 'comments']}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            if not hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + bridge.token):
                self.send_error(401)
                return
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 8192:
                    raise ValueError('request_size_invalid')
                body = json.loads(self.rfile.read(size))
                result = bridge.execute(self.path.lstrip('/'), body)
                raw = json.dumps(result, ensure_ascii=False).encode()
                self.send_response(200)
            except (ValueError, OSError, subprocess.TimeoutExpired):
                raw = json.dumps({'ok': False, 'error': {'code': 'BRIDGE_UNAVAILABLE'}}).encode()
                self.send_response(503)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    ThreadingHTTPServer(('127.0.0.1', port), Handler).serve_forever()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--command', type=Path, required=True)
    parser.add_argument('--token-file', type=Path, required=True)
    parser.add_argument('--gate', type=Path, required=True)
    parser.add_argument('--port', type=int, default=18861)
    args = parser.parse_args()
    serve(args.command, args.token_file, args.gate, args.port)
