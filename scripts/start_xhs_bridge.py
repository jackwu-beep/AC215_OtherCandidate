import os
from pathlib import Path
import subprocess
import signal
import sys
import time
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]
from inspectbeforebuy_api.config_env import runtime_env
from scripts.xhs_read_bridge import BRIDGE_VERSION


def start():
    env = runtime_env()
    if env.get('XHS_RETRIEVAL_ENABLED') != '1':
        return
    command = Path(env['XHS_AGENT_REACH_BIN'])
    gate = Path(env['XHS_ACCEPTANCE_GATE'])
    token = env['XHS_BRIDGE_TOKEN']
    port = urlsplit(env['XHS_BRIDGE_URL']).port or 18861
    def ready():
        try:
            r = httpx.get(f'http://127.0.0.1:{port}/health', headers={'Authorization': 'Bearer ' + token}, timeout=2, trust_env=False)
            body = r.json()
            return r.status_code == 200 and body.get('service') == 'inspectbeforebuy-xhs-read-bridge' and body.get('ready') is True and body.get('version') == BRIDGE_VERSION
        except (ValueError, httpx.HTTPError):
            return False
    if ready():
        print('Read-only community bridge ready', flush=True)
        return
    folder = ROOT / 'data/runtime/xhs-retrieval'
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    if (folder / 'bridge.pid').exists():
        try:
            old = httpx.get(f'http://127.0.0.1:{port}/health', headers={'Authorization': 'Bearer ' + token}, timeout=2, trust_env=False)
            pid = int((folder / 'bridge.pid').read_text())
            command_line = subprocess.check_output(['ps', '-p', str(pid), '-o', 'command='], text=True).strip()
            if old.status_code == 200 and old.json().get('service') == 'inspectbeforebuy-xhs-read-bridge' and str(ROOT / 'scripts/xhs_read_bridge.py') in command_line:
                os.kill(pid, signal.SIGTERM)
                time.sleep(.3)
        except (OSError, ValueError, subprocess.CalledProcessError, httpx.HTTPError):
            pass
    token_file = folder / 'bridge.token'
    token_file.write_text(token)
    token_file.chmod(0o600)
    with (folder / 'bridge.log').open('a') as log:
        child = subprocess.Popen([sys.executable, str(ROOT / 'scripts/xhs_read_bridge.py'), '--command', str(command),
            '--token-file', str(token_file), '--gate', str(gate), '--port', str(port)], cwd=ROOT,
            stdout=log, stderr=log, start_new_session=True)
    (folder / 'bridge.pid').write_text(str(child.pid))
    for _ in range(30):
        if ready():
            print('Read-only community bridge ready', flush=True)
            return
        if child.poll() is not None:
            break
        time.sleep(.1)
    raise ValueError('community_bridge_start_failed')


if __name__ == '__main__':
    start()
