import json
import platform
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / 'test/output/step02-contracts.json'


def main() -> int:
    report = {'checked_at': datetime.now(timezone.utc).isoformat(), 'scope': 'MS2 Step02 contracts and synthetic fixtures',
              'host': {'os': platform.system(), 'architecture': platform.machine()}, 'checks': {},
              'ocr_and_verifier_executed': False}
    commands = [
        ('api_build', ['docker', 'compose', 'build', 'api']),
        ('api_contract_import', ['docker', 'compose', 'run', '--rm', '--no-deps', '--entrypoint', 'python', 'api',
                                 '-c', 'from contracts.models import EvidenceBundle; print(EvidenceBundle.__name__)']),
    ]
    lock = tomllib.loads((ROOT / 'services/api/uv.lock').read_text())
    expected = {p['name']: p['version'] for p in lock['package'] if p['name'] in ('pydantic', 'pillow')}
    code = ('import importlib.metadata as m, json; '
            'versions={n:m.version(n) for n in ("pydantic", "pillow")}; '
            f'assert versions == {expected!r}, versions; print(json.dumps(versions))')
    commands.insert(2, ('locked_test_dependencies', ['docker', 'compose', 'run', '--rm', '--no-deps', '--entrypoint', 'python', 'api', '-c', code]))
    mount = f'{ROOT}:/workspace:ro'
    for name, service, arguments in (
        ('contract_fixtures', 'api', ['-m', 'test.validate_contracts']),
        ('negative_and_regression_tests', 'api', ['-m', 'unittest', 'test.test_contracts', 'services.vision.tests.test_vision_data', '-v']),
        ('independent_json_schema_validation', 'app', ['-m', 'test.validate_json_schemas']),
    ):
        commands.append((name, ['docker', 'compose', 'run', '--rm', '--no-deps', '--entrypoint', 'python',
                               '-e', 'PYTHONPATH=/workspace', '-v', mount, '-w', '/workspace', service, *arguments]))
    try:
        result = subprocess.run(['docker', 'info', '--format', '{{.OSType}}/{{.Architecture}}'], cwd=ROOT, capture_output=True, text=True, check=False)
        if result.returncode:
            report.update(status='blocked', error='Docker is unavailable or socket access is denied; run this command in your Mac terminal')
            print(report['error'], file=sys.stderr)
            return 1
        for name, command in commands:
            print(f'Running {name}', flush=True)
            result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
            text = (result.stdout + result.stderr).strip()
            report['checks'][name] = {'status': 'passed' if result.returncode == 0 else 'failed', 'output': text}
            print(text, flush=True)
            if result.returncode:
                report['status'] = 'failed'
                return 1
        report['status'] = 'passed'
        return 0
    except OSError as exc:
        report.update(status='blocked', error=str(exc))
        return 1
    finally:
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(report, indent=2) + '\n')
        print(f'Report: {REPORT}', flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
