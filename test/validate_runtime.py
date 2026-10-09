import argparse
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from test.validate_scaffold import main as validate_scaffold

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ('api', 'rag', 'vision', 'app')
REPORT = ROOT / 'test/output/step01-runtime.json'


def docker_socket_denied(detail):
    lower=detail.lower()
    socket='docker daemon socket' in lower or 'dial unix' in lower and 'docker.sock' in lower
    denied='permission denied' in lower or 'operation not permitted' in lower
    return socket and denied


def run(args: list[str], timeout: int = 60) -> str:
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode:
        detail = result.stderr.strip()
        if docker_socket_denied(detail):
            raise PermissionError('Docker socket access denied by this execution session. Run this script in your Mac terminal.')
        raise RuntimeError(f'Command failed ({result.returncode}): {args[:4]}; {detail[:1000]}')
    return result.stdout.strip()


def compose(*args: str, timeout: int = 60) -> str:
    return run(['docker', 'compose', *args], timeout)


def inside(service: str, code: str) -> str:
    return compose('exec', '-T', service, 'python', '-c', code)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--start', action='store_true', help='Start existing images; do not rebuild or remove volumes')
    args = parser.parse_args()
    report = {
        'checked_at': datetime.now(timezone.utc).isoformat(),
        'scope': 'current service runtime, communication, OCR and dependency locks',
        'host': {'os': platform.system(), 'architecture': platform.machine()},
        'repository': str(ROOT),
        'checks': {},
        'lock_sha256': {s: hashlib.sha256((ROOT / 'services' / s / 'uv.lock').read_bytes()).hexdigest() for s in SERVICES},
    }
    checks = report['checks']

    def check(name, action):
        try:
            value = action()
        except (OSError, RuntimeError, AssertionError, subprocess.SubprocessError, ValueError) as exc:
            checks[name] = {'status': 'blocked' if isinstance(exc, PermissionError) else 'failed', 'detail': str(exc)}
            raise
        checks[name] = {'status': 'passed', 'detail': value}
        print(f'{name}: PASS', flush=True)
        return value

    try:
        check('scaffold_and_git_ignores', validate_scaffold)
        uv = shutil.which('uv')
        observed = run([uv, '--version']) if uv else 'missing'
        expected = (ROOT / '.uv-version').read_text().strip()
        match = re.match(r'uv (\S+)', observed)
        report['host_uv'] = {'observed': observed, 'expected': expected, 'matches_pin': bool(match and match.group(1) == expected)}
        print(f'Host uv: {observed}; container uv must match {expected}', flush=True)
        check('compose_configuration', lambda: compose('config', '--quiet'))
        info = json.loads(check('docker_access', lambda: run(['docker', 'info', '--format', '{{json .}}'])))
        report['docker_server'] = {'os': info['OSType'], 'architecture': info['Architecture']}
        arch = {'arm64': 'arm64', 'aarch64': 'arm64', 'x86_64': 'amd64', 'amd64': 'amd64', 'AMD64': 'amd64'}
        expected_arch = arch.get(platform.machine())
        assert expected_arch and info['OSType'] == 'linux' and arch.get(info['Architecture']) == expected_arch
        if args.start:
            check('compose_start', lambda: compose('up', '-d', '--no-build', '--wait', '--wait-timeout', '180', timeout=240))
        states = [json.loads(line) for line in compose('ps', '-a', '--format', 'json').splitlines() if line.strip()]
        for service in (*SERVICES, 'qdrant'):
            state = next((s for s in states if s['Service'] == service), None)
            assert state and state['State'] == 'running', f'{service} is not running'
            assert service == 'qdrant' or state.get('Health') == 'healthy', f'{service} is not healthy'
            image = json.loads(run(['docker', 'inspect', '--format', '{{json .Image}}', state['ID']]))
            image_arch = run(['docker', 'image', 'inspect', '--format', '{{.Os}}/{{.Architecture}}', image])
            assert image_arch == f'linux/{expected_arch}', f'{service}: unexpected image platform {image_arch}'
            checks[f'{service}_container'] = {'status': 'passed', 'image_platform': image_arch, 'health': state.get('Health', '')}
            print(f'{service}: running; {image_arch}; {state.get("Health") or "no Docker healthcheck"}', flush=True)
        for service, port in (('api', 8000), ('rag', 8001), ('vision', 8002)):
            check(f'{service}_health', lambda s=service, p=port: inside(s,
                f'import json, urllib.request; d=json.load(urllib.request.urlopen("http://127.0.0.1:{p}/health", timeout=5)); '
                f'assert d["service"] == "{s}" and d["status"] == "ok"; print(json.dumps(d))'))
        check('api_to_rag_and_vision', lambda: inside('api',
            'import os, json, urllib.request\n'
            'for name in ("rag", "vision"):\n'
            ' d=json.load(urllib.request.urlopen(os.environ[name.upper()+"_URL"]+"/health", timeout=5))\n'
            ' assert d["service"] == name and d["status"] == "ok"\n'
            'print("rag and vision reachable")'))
        check('qdrant_ready', lambda: inside('rag',
            'import os, urllib.request; r=urllib.request.urlopen(os.environ["QDRANT_URL"]+"/readyz", timeout=5); assert r.status == 200; print("ready")'))
        check('app_button_to_api', lambda: inside('app',
            'import json\nfrom streamlit.testing.v1 import AppTest\n'
            'a=AppTest.from_file("src/inspectbeforebuy_app/main.py").run(timeout=20)\n'
            'assert not a.exception\n'
            'next(b for b in a.button if b.label == "Check API connection").click().run(timeout=20)\n'
            'assert not a.exception and not a.error\n'
            'values=[json.loads(j.value) if isinstance(j.value,str) else j.value for j in a.json]\n'
            'd=next(v for v in values if isinstance(v,dict) and v.get("service")=="api")\n'
            'assert d["service"] == "api" and d["status"] == "ok" and d["stage"] == "tracking-mvp"\n'
            'print(json.dumps(d))'))
        check('tesseract_english_ocr', lambda: inside('api',
            'import pytesseract\nfrom PIL import Image, ImageDraw, ImageFont\n'
            'assert "eng" in pytesseract.get_languages(config="")\n'
            'im=Image.new("RGB", (650, 140), "white")\n'
            'ImageDraw.Draw(im).text((20, 25), "HELLO 123", fill="black", font=ImageFont.load_default(size=60))\n'
            'text=pytesseract.image_to_string(im, lang="eng", config="--psm 7").strip()\n'
            'assert "HELLO" in text.upper() and "123" in text, repr(text)\n'
            'print(str(pytesseract.get_tesseract_version())+"; eng; "+text)'))
        for service in SERVICES:
            check(f'{service}_pinned_uv_and_lock', lambda s=service: inside(s,
                'import subprocess\n'
                'v=subprocess.check_output(["/bin/uv", "--version"], text=True).strip()\n'
                f'assert v.split()[1] == "{expected}", v\n'
                'subprocess.run(["/bin/uv", "lock", "--check", "--offline", "--cache-dir", "/tmp/uv-check"], check=True)\n'
                'print(v+"; lock unchanged")'))
        for service, port in (('api', 8000), ('app', 8501)):
            binding = compose('port', service, str(port)).splitlines()[0]
            host, host_port = binding.rsplit(':', 1)
            host = '127.0.0.1' if host in ('0.0.0.0', '[::]') else host
            endpoint = '/health' if service == 'api' else '/_stcore/health'
            def host_health(h=host, p=host_port, e=endpoint):
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(f'http://{h}:{p}{e}', timeout=5) as response:
                    assert response.status == 200
                    return response.read().decode()
            check(f'{service}_host_access', host_health)
        report['status'] = 'passed'
        return 0
    except (OSError, RuntimeError, AssertionError, subprocess.SubprocessError, ValueError, KeyError, StopIteration) as exc:
        report['status'] = 'blocked' if isinstance(exc, PermissionError) else 'failed'
        report['error'] = str(exc)
        print(f'{report["status"].upper()}: {exc}', file=sys.stderr, flush=True)
        return 1
    finally:
        report['lockfiles_unchanged'] = all(
            hashlib.sha256((ROOT / 'services' / s / 'uv.lock').read_bytes()).hexdigest() == report['lock_sha256'][s] for s in SERVICES)
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(report, indent=2) + '\n')
        print(f'Report: {REPORT}', flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
