"""One-CPU Cloud Run Jobs transport for the shared, isolated ML stages."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import tempfile

from .preparation import read_json, write_json
from .vertex_workflow import gs_blob, publish, restore, run_id, secret_login

STAGES = ('prepare', 'train', 'evaluate')


def claim_stage(prefix, stage, execution, binding):
    """Fence direct UI reruns as well as CLI submissions; no automatic retry."""
    if stage not in STAGES:
        raise ValueError('unknown stage')
    if not execution or not binding:
        raise ValueError('workflow execution and input binding required')
    claim = {'workflow_execution': execution, 'binding': binding}
    if stage == 'prepare':
        gs_blob(prefix + '/execution-claim.json').upload_from_string(
            json.dumps(claim), if_generation_match=0, content_type='application/json')
    else:
        existing = json.loads(gs_blob(prefix + '/execution-claim.json').download_as_bytes())
        if existing != claim:
            raise ValueError('stage belongs to a different workflow execution or release')
    gs_blob(prefix + '/' + stage + '-claim.json').upload_from_string(
        json.dumps(claim), if_generation_match=0, content_type='application/json')


def local_stage(stage, root, identifier):
    from .vertex_workflow import prepare, train, evaluate
    if stage == 'prepare':
        prepare(root)
    elif stage == 'train':
        config = read_json(root / 'config/vertex.json')
        train(root, identifier, entity=config['wandb_entity'], project=config['wandb_project'],
              context=read_json(root / 'train-context.json'), threads=1)
    else:
        evaluate(root, identifier, threads=1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('stage', choices=STAGES)
    parser.add_argument('--local-root', type=Path)
    parser.add_argument('--run-id')
    args = parser.parse_args()
    identifier = run_id(args.run_id or os.environ['IBB_RUN_ID'])
    if args.local_root:
        local_stage(args.stage, args.local_root, identifier)
        return
    stage = args.stage
    config = read_json(Path('/app/config/vertex.json'))
    provenance = read_json(Path('/app/build-provenance.json'))
    image = os.environ['IBB_IMAGE_DIGEST']
    execution = os.environ['IBB_WORKFLOW_EXECUTION']
    prefix = config['prefix'] + '/cloudrun-runs/' + identifier
    binding = {'image': image, 'input': provenance['input']}
    claim_stage(prefix, stage, execution, binding)
    if stage == 'prepare':
        descriptor = provenance['input']
    else:
        previous = STAGES[STAGES.index(stage) - 1]
        descriptor = json.loads(gs_blob(prefix + '/' + previous + '/descriptor.json').download_as_bytes())
    context = {**provenance, 'execution': 'cloud_run_job', 'stage': stage, 'run_id': identifier,
               'input': descriptor, 'image': image, 'workflow_execution': execution,
               'cloud_run_job': os.environ['CLOUD_RUN_JOB'],
               'cloud_run_execution': os.environ['CLOUD_RUN_EXECUTION'],
               'task_index': os.environ.get('CLOUD_RUN_TASK_INDEX'), 'cpu_limit': 1,
               'memory_limit': '4Gi', 'torch_threads': 1}
    print(json.dumps({'severity': 'INFO', 'message': 'stage.started', **context}), flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / 'workspace'
        root.mkdir()
        try:
            restore(descriptor, root)
            for relative in ('services/vision/src', 'services/vision/pyproject.toml', 'services/vision/uv.lock'):
                source, dest = Path('/app') / relative, root / relative
                if source.is_dir():
                    shutil.copytree(source, dest, dirs_exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, dest)
            write_json(root / (stage + '-context.json'), context)
            if stage == 'train':
                secret_login(config)
            subprocess.run(['/app/services/vision/.venv/bin/python', '-m',
                            'inspectbeforebuy_vision.cloudrun_workflow', stage,
                            '--local-root', str(root), '--run-id', identifier], check=True)
            usage = {'child_max_rss_kib': resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss}
            peak = Path('/sys/fs/cgroup/memory.peak')
            if peak.exists():
                usage['cgroup_peak_bytes_before_archive'] = int(peak.read_text())
            write_json(root / (stage + '-resources.json'), usage)
            output = publish(root, prefix + '/' + stage)
            # The next stage only starts after this final descriptor exists.
            gs_blob(prefix + '/' + stage + '/descriptor.json').upload_from_string(
                json.dumps(output), if_generation_match=0, content_type='application/json')
            print(json.dumps({'severity': 'INFO', 'message': 'stage.completed', 'stage': stage,
                              'run_id': identifier, 'output': output, 'resources': usage,
                              'completed_at': datetime.now(timezone.utc).isoformat()}), flush=True)
        except BaseException as error:
            print(json.dumps({'severity': 'ERROR', 'message': 'stage.failed', 'stage': stage,
                              'run_id': identifier, 'error_type': type(error).__name__}), flush=True)
            try:
                write_json(root / 'failure.json', {'stage': stage, 'error_type': type(error).__name__})
                publish(root, prefix + '/failed-' + stage)
            except Exception:
                print('{"severity":"ERROR","message":"failure_backup.failed"}', flush=True)
            raise SystemExit(1) from None


if __name__ == '__main__':
    main()
