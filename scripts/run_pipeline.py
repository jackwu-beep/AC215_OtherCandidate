import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(command, root=ROOT, **kwargs):
    return subprocess.run(command, cwd=root, check=True, **kwargs)


def job_user():
    return f"{getattr(os, 'getuid', lambda: 10001)()}:{getattr(os, 'getgid', lambda: 10001)()}"


def job(service, *args, environment=None):
    variables = [part for key, value in (environment or {}).items() for part in ('-e', key + '=' + value)]
    return ['docker', 'compose', '-f', 'compose.yaml', '-f', f'config/compose.{service}-tools.yaml',
            'run', '--rm', '--no-deps', '--entrypoint', 'python', '--user',
            job_user(), *variables, '-w', '/workspace', service, *args]


def smoke(root=ROOT):
    code = '''import base64,json,urllib.request
from pathlib import Path
def call(url,body=None):
    data=None if body is None else json.dumps(body).encode()
    request=urllib.request.Request(url,data,{'Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=90) as response:
        return json.load(response)
for service,port in [('rag',8001),('vision',8002)]:
    call(f'http://{service}:{port}/ready')
call('http://api:8000/health')
with urllib.request.urlopen('http://app:8501/_stcore/health',timeout=10) as response:
    assert response.status==200
query={'query':'How do I check carrier lock?','top_k':3}
retrieval=call('http://api:8000/retrieve',query)
assert retrieval['evidence_scope']=='general_guidance_only'
assert len(retrieval['results'])==3
assert any('carrier' in p['section_id'] for p in retrieval['results'])
asset=Path('/workspace/services/app/src/inspectbeforebuy_app/demo_assets/screen_cracked.jpg')
vision=call('http://api:8000/vision/predict',{'data_base64':base64.b64encode(asset.read_bytes()).decode(),
    'image_id':'ms2-readonly-sample','view_type':'front_screen'})
assert vision['execution_mode']=='live' and vision['finding'] in ('crack','no_crack')
assert vision['independent_device_verification'] is False
print(json.dumps({'query':query,'retrieval':retrieval,'vision':vision},indent=2))
'''
    run(['docker', 'compose', 'run', '--rm', '--no-deps', '--entrypoint', 'python',
         '-v', f'{root}:/workspace:ro', 'api', '-c', code], root)


def pipeline(root=ROOT, skip_build=False):
    run(['docker', 'compose', 'config', '--quiet'], root)
    if not skip_build:
        run([sys.executable, 'scripts/build_native.py'], root)
    for service, command in (('rag', ['scripts/rag.py', 'collect']),
                             ('rag', ['scripts/rag.py', 'models']),
                             ('vision', ['scripts/vision.py', 'models'])):
        run(job(service, *command), root)
    run(['docker', 'compose', 'up', '-d', 'qdrant'], root)
    run(job('rag', 'scripts/rag.py', 'ensure-index'), root)
    run(['docker', 'compose', 'up', '-d', '--no-build', '--wait', '--wait-timeout', '180'], root)
    smoke(root)
    print('Pipeline: PASS. Open the App at the published port shown by docker compose ps.', flush=True)
    run(['docker', 'compose', 'ps'], root)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--skip-build', action='store_true', help='Reuse images already built from this source')
    args = parser.parse_args()
    try:
        pipeline(skip_build=args.skip_build)
        return 0
    except (OSError, subprocess.SubprocessError) as error:
        print(f'Pipeline failed: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
