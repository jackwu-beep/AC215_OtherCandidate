"""One locked-checkpoint test evaluation, logged separately from model selection."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/vision/src'))


def verify(args):
    import math
    import wandb
    from inspectbeforebuy_vision.preparation import read_json, sha256, write_json
    report = read_json(args.output)
    remote = wandb.Api(timeout=30).run(f'{args.entity}/{args.project}/{args.evaluation_run}')
    if remote.state != 'finished' or remote.config['model_run'] != args.model_run:
        raise ValueError('remote evaluation does not match the selected model')
    for key, value in {'test/accuracy': report['test']['accuracy'],
                       'test/macro_f1': report['test']['macro_f1']}.items():
        if not math.isclose(float(remote.summary[key]), value, rel_tol=1e-8):
            raise ValueError('remote evaluation metric mismatch: ' + key)
    for key in ('head_sha256', 'layer4_sha256', 'split_sha256', 'selected_epoch', 'threshold'):
        if remote.config[key] != report[key]:
            raise ValueError('remote evaluation checkpoint mismatch: ' + key)
    if remote.summary.get('checkpoint_fixed_before_test') is not True:
        raise ValueError('selection lock not recorded')
    artifacts = [a for a in remote.logged_artifacts() if a.type == 'vision-evaluation']
    if len(artifacts) != 1:
        raise ValueError('missing evaluation report artifact')
    temporary_root = ROOT / 'test/output/wandb-verification'
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=temporary_root) as tmp:
        downloaded = artifacts[0].get_entry('evaluation.json').download(root=tmp)
        if sha256(Path(downloaded)) != sha256(Path(args.output)):
            raise ValueError('downloaded evaluation report checksum mismatch')
    proof = {'verified': True, 'verified_at': datetime.now(timezone.utc).isoformat(),
             'run_url': remote.url, 'state': remote.state, 'model_run': args.model_run,
             'selected_epoch': report['selected_epoch'], 'test': report['test'],
             'head_sha256': report['head_sha256'], 'layer4_sha256': report['layer4_sha256'],
             'report_download_verified': True, 'checkpoint_fixed_before_test': True}
    proof_path = Path(args.output).with_name(Path(args.output).stem + '-wandb-verification.json')
    write_json(proof_path, proof)
    print(json.dumps(proof, indent=2))
    return proof


def evaluate(args):
    import torch
    import wandb
    from inspectbeforebuy_vision.finetuning import load_experiment
    from inspectbeforebuy_vision.preparation import read_json, sha256, verified_split, write_json
    from inspectbeforebuy_vision.training import features, metrics
    from inspectbeforebuy_vision.wandb_tracking import scalar_metrics

    for name in (args.model_run, args.evaluation_run):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', name):
            raise ValueError('invalid model/evaluation run ID')
    output = Path(args.output)
    plan_path = output.with_name(output.stem + '-plan.json')
    if output.exists() or plan_path.exists():
        raise ValueError('evaluation already exists; never overwrite a reported test result')
    directory = ROOT / 'artifacts/vision' / args.model_run
    manifest = read_json(directory / 'manifest.json')
    split = verified_split(ROOT)
    if manifest['split_sha256'] != sha256(ROOT / manifest['config']['split_manifest']):
        raise ValueError('test split does not match the selected checkpoint')
    if manifest.get('config_sha256') != sha256(ROOT / 'config/vision_v1.json'):
        raise ValueError('checkpoint configuration differs from the frozen input configuration')
    lock = {
        'locked_at': datetime.now(timezone.utc).isoformat(), 'model_run': args.model_run,
        'selected_epoch': manifest['selected_epoch'], 'threshold': manifest['confidence_threshold'],
        'head_sha256': manifest['head_sha256'], 'layer4_sha256': manifest['layer4_sha256'],
        'split_sha256': manifest['split_sha256'], 'config_sha256': manifest['config_sha256'],
        'selection_data': 'validation_only', 'checkpoint_fixed_before_test': True,
        'original_test_previously_reported': True,
        'scope': 'One final test evaluation of a validation-selected checkpoint; no training or reselection',
    }
    write_json(plan_path, lock)
    pointer = (ROOT / 'artifacts/vision/current.json').read_bytes()
    tracking = ROOT / 'test/output/experiment-tracking'
    tracking.mkdir(parents=True, exist_ok=True)
    run = wandb.init(entity=args.entity, project=args.project, id=args.evaluation_run,
                     name=args.evaluation_run, job_type='vision-locked-test-evaluation',
                     resume='never', dir=str(tracking), config=lock, save_code=False,
                     settings=wandb.Settings(disable_git=True))
    try:
        run.use_artifact(f'{args.entity}/{args.project}/{args.model_run}:v0', type='vision-model')
        torch.set_num_threads(manifest['config']['cpu_threads'])
        backbone, head = load_experiment(ROOT, directory)
        samples = [s for s in split['samples'] if s['split'] == 'test']
        x, y = features(backbone, ROOT, samples, manifest['config'])
        with torch.inference_mode():
            probabilities = head(x).softmax(1)
        predicted = probabilities.argmax(1).tolist()
        gated = [p if float(v.max()) >= lock['threshold'] else -1 for p, v in zip(predicted, probabilities)]
        if (sha256(directory / 'classifier_head.pt') != lock['head_sha256']
                or sha256(directory / 'layer4.pt') != lock['layer4_sha256']
                or (ROOT / 'artifacts/vision/current.json').read_bytes() != pointer):
            raise ValueError('evaluation changed the checkpoint or serving pointer')
        report = {**lock, 'evaluated_at': datetime.now(timezone.utc).isoformat(),
                  'test': metrics(y.tolist(), predicted),
                  'test_with_abstention': metrics(y.tolist(), gated),
                  'historical_baseline_test': read_json(ROOT / 'artifacts/vision/resnet18-head-v2/evaluation.json')['test'],
                  'active_model_unchanged': True, 'wandb_url': run.url}
        write_json(output, report)
        values = {**scalar_metrics(report['test'], 'test'),
                  **scalar_metrics(report['test_with_abstention'], 'test_with_abstention')}
        run.log(values)
        run.summary.update({**values, 'checkpoint_fixed_before_test': True, 'active_model_unchanged': True})
        artifact = wandb.Artifact(args.evaluation_run, type='vision-evaluation', metadata={
            'head_sha256': lock['head_sha256'], 'layer4_sha256': lock['layer4_sha256']})
        artifact.add_file(str(output), name='evaluation.json')
        artifact.add_file(str(plan_path), name='selection-lock.json')
        artifact.add_file(__file__, name='reproduction/evaluate_vision_finetuning.py')
        run.log_artifact(artifact)
        run.finish(exit_code=0)
        print(json.dumps(report, indent=2), flush=True)
        return report
    except BaseException:
        run.finish(exit_code=1)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-run', required=True)
    parser.add_argument('--evaluation-run', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--entity', default='yifanxu322-harvard-university')
    parser.add_argument('--project', default='inspectbeforebuy-ms3')
    parser.add_argument('--verify-only', action='store_true', help='Read back an existing evaluation; do not run inference')
    args = parser.parse_args()
    (verify if args.verify_only else evaluate)(args)
