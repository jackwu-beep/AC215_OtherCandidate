"""Review validation errors, then evaluate one validation-selected grayscale model.

Local inference and W&B upload are separate so upload retries never rerun a test.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

from PIL import Image, ImageDraw, ImageOps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/vision/src'))

from inspectbeforebuy_vision.expansion_evaluation import (
    assert_fingerprints, context, identities_sha256, partition_samples, predict,
    selected_arm, summarize,
)
from inspectbeforebuy_vision.preparation import read_json, sha256, verified_split, write_json
from inspectbeforebuy_vision.preprocessing import decode_image, letterbox


def gallery(root, errors, output):
    """Local review only: source photograph beside the actual 224px model input."""
    if not errors:
        return
    sheet = Image.new('RGB', (1100, 370 * len(errors)), 'white')
    draw = ImageDraw.Draw(sheet)
    for index, row in enumerate(errors):
        y = index * 370
        with Image.open(root / row['source_path']) as opened:
            original = ImageOps.contain(ImageOps.exif_transpose(opened).convert('RGB'), (480, 330))
            sheet.paste(original, (0, y))
        actual = decode_image((root / row['path']).read_bytes(), max_bytes=20 * 1024 * 1024)
        sheet.paste(letterbox(actual, row['preprocessing']), (490, y))
        draw.text((725, y + 10), f"{row['sample_id']}\nLabel: {row['label']}\n" + '\n'.join(row['model_predictions']), fill='black')
        draw.text((4, y + 338), 'Source RGB photograph', fill='black')
        draw.text((490, y + 238), 'Actual grayscale model input', fill='black')
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output, quality=94)


def review(root, comparison_path):
    root, comparison_path = Path(root), Path(comparison_path)
    output = comparison_path.parent / 'validation-error-review.json'
    contexts = {arm: context(root, comparison_path, arm) for arm in ('original', 'expanded')}
    fingerprints = {p: value for ctx in contexts.values() for p, value in ctx['fingerprints'].items()}
    if output.exists():
        saved = read_json(output)
        assert_fingerprints(root, saved['fingerprints'])
        if any(saved['fingerprints'].get(p) != value for p, value in fingerprints.items()):
            raise ValueError('validation review inputs differ')
        return saved
    legacy = verified_split(root)
    comparison = read_json(comparison_path)
    records, results = {}, {}
    for arm, ctx in contexts.items():
        samples = partition_samples(ctx['split'], legacy, 'val')
        fingerprints.update({r['path']: r['sha256'] for r in samples})
        records[arm] = predict(root, ctx, samples)
        results[arm] = summarize(records[arm], gated=True)
        if results[arm] != comparison['results'][arm]['validation']:
            raise ValueError('reloaded validation predictions do not reproduce the recorded result')
    error_ids = sorted({r['sample_id'] for rows in records.values() for r in rows
                        if r['true_index'] != r['gated_index']})
    by_arm = {arm: {r['sample_id']: r for r in rows} for arm, rows in records.items()}
    errors = []
    for sid in error_ids:
        row = dict(by_arm['original'][sid])
        row['preprocessing'] = contexts['original']['config']['preprocessing']
        row['model_predictions'] = [f"{arm}: {by_arm[arm][sid]['predicted_label']} "
                                    f"({by_arm[arm][sid]['score']:.1%})" for arm in contexts]
        row['predictions_by_arm'] = {arm: {k: by_arm[arm][sid][k] for k in
                                    ('predicted_label', 'predicted_index', 'gated_index', 'probabilities', 'score')}
                                     for arm in contexts}
        errors.append(row)
    local = root / 'test/output/vision-expansion-evaluation'
    local.mkdir(parents=True, exist_ok=True)
    write_json(local / 'validation-predictions.json', records)
    image_path = local / 'validation-errors.jpg'
    gallery(root, errors, image_path)
    assert_fingerprints(root, fingerprints)
    result = {'scope': 'validation only; no relabeling, retraining or checkpoint reselection',
              'validation': results, 'unique_error_images': len(errors), 'errors': errors,
              'gallery': image_path.relative_to(root).as_posix(), 'fingerprints': fingerprints,
              'test_evaluated': False}
    write_json(output, result)
    return result


def selection_lock(root, comparison_path):
    root, comparison_path = Path(root), Path(comparison_path)
    comparison = read_json(comparison_path)
    arm = selected_arm(comparison)
    ctx = context(root, comparison_path, arm)
    legacy = verified_split(root)
    samples = partition_samples(ctx['split'], legacy, 'test')
    pointer_path = root / 'artifacts/vision/current.json'
    serving_dir = root / read_json(pointer_path)['model_dir']
    reference = serving_dir / 'evaluation.json'
    reference_manifest = read_json(serving_dir / 'manifest.json')
    reference_report = read_json(reference)
    if sha256(serving_dir / 'classifier_head.pt') != reference_manifest['head_sha256']:
        raise ValueError('serving reference checkpoint changed')
    original_config = read_json(root / 'config/vision_v1.json')
    if (reference_report['head_sha256'] != reference_manifest['head_sha256']
            or reference_report['model_version'] != reference_manifest['model_version']
            or reference_report['split_sha256'] != sha256(root / original_config['split_manifest'])):
        raise ValueError('historical serving result does not use the same original test split')
    fingerprints = {**ctx['fingerprints'], **{r['path']: r['sha256'] for r in samples},
                    'artifacts/vision/current.json': sha256(pointer_path),
                    reference.relative_to(root).as_posix(): sha256(reference),
                    (serving_dir / 'classifier_head.pt').relative_to(root).as_posix(): reference_manifest['head_sha256']}
    manifest = ctx['manifest']
    lock = {
        'model_run': ctx['run_id'], 'selected_arm': arm,
        'comparison_path': comparison_path.relative_to(root).as_posix(),
        'selected_epoch': manifest['selected_epoch'], 'threshold': manifest['confidence_threshold'],
        **{key: manifest[key] for key in ('head_sha256', 'layer4_sha256', 'split_sha256', 'config_sha256')},
        'test_samples': len(samples), 'test_identities_sha256': identities_sha256(samples),
        'selection_data': 'validation_only', 'checkpoint_fixed_before_test': True,
        'original_test_previously_reported': True,
        'preprocessing': 'verified grayscale RGB export, followed by training letterbox/ImageNet normalization',
        'serving_reference_report': reference.relative_to(root).as_posix(),
        'fingerprints': fingerprints,
        'scope': 'One locked checkpoint; previously used historical test set; no training or reselection',
    }
    path = comparison_path.parent / 'locked-test-selection.json'
    if path.exists():
        saved = read_json(path)
        if any(saved.get(k) != value for k, value in lock.items()):
            raise ValueError('existing test selection lock differs; never reselect from test outcomes')
        assert_fingerprints(root, saved['fingerprints'])
        return saved, ctx, samples
    lock['locked_at'] = datetime.now(timezone.utc).isoformat()
    assert_fingerprints(root, fingerprints)
    write_json(path, lock)
    return lock, ctx, samples


def evaluate(root, comparison_path):
    root, comparison_path = Path(root), Path(comparison_path)
    output = comparison_path.parent / 'locked-test-evaluation.json'
    if output.exists():
        raise ValueError('test result already exists; use upload/verify without rerunning inference')
    lock, ctx, samples = selection_lock(root, comparison_path)
    # The lock is on disk before any test image is passed through the model.
    records = predict(root, ctx, samples)
    assert_fingerprints(root, lock['fingerprints'])
    baseline = read_json(root / lock['serving_reference_report'])
    if baseline['test']['samples'] != len(samples):
        raise ValueError('historical baseline test count differs')
    report = {**lock, 'evaluated_at': datetime.now(timezone.utc).isoformat(),
              'test': summarize(records), 'test_with_abstention': summarize(records, gated=True),
              'historical_serving_test': baseline['test'], 'active_model_unchanged': True,
              'limitations': ['The same 58 images were used in earlier experiments; this is not a new independent benchmark.',
                             'Model and threshold were fixed using validation; no test-driven reselection.',
                             'Historical serving model uses RGB; this candidate uses grayscale as trained.']}
    local = root / 'test/output/vision-expansion-evaluation'
    write_json(local / 'test-predictions.json', records)
    errors = [{**r, 'preprocessing': ctx['config']['preprocessing'],
               'model_predictions': [f"selected: {r['predicted_label']} ({r['score']:.1%})"]}
              for r in records if r['true_index'] != r['gated_index']]
    gallery(root, errors, local / 'test-errors.jpg')
    write_json(output, report)
    return report


def upload(root, comparison_path, evaluation_run, entity, project):
    import wandb
    from inspectbeforebuy_vision.wandb_tracking import scalar_metrics
    root, comparison_path = Path(root), Path(comparison_path)
    output = comparison_path.parent / 'locked-test-evaluation.json'
    receipt_path = comparison_path.parent / 'locked-test-upload.json'
    report = read_json(output)
    assert_fingerprints(root, report['fingerprints'])
    if receipt_path.exists():
        raise ValueError('evaluation upload receipt exists; use verify instead')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', evaluation_run):
        raise ValueError('invalid evaluation run ID')
    tracking = root / 'test/output/vision-expansion-evaluation/wandb-tracking'
    tracking.mkdir(parents=True, exist_ok=True)
    params = {k: v for k, v in report.items() if k not in ('test', 'test_with_abstention', 'historical_serving_test', 'fingerprints')}
    params['report_sha256'] = sha256(output)
    run = wandb.init(entity=entity, project=project, id=evaluation_run, name=evaluation_run,
                     job_type='vision-locked-test-evaluation', resume='never', dir=str(tracking),
                     config=params, save_code=False, settings=wandb.Settings(disable_git=True))
    try:
        run.use_artifact(f"{entity}/{project}/{report['model_run']}:v0", type='vision-model')
        values = {**scalar_metrics(report['test'], 'test'),
                  **scalar_metrics(report['test_with_abstention'], 'test_with_abstention')}
        run.log(values)
        run.summary.update({**values, 'checkpoint_fixed_before_test': True,
                            'active_model_unchanged': True, 'original_test_previously_reported': True})
        artifact = wandb.Artifact(evaluation_run, type='vision-evaluation', metadata={
            'report_sha256': sha256(output), 'head_sha256': report['head_sha256'],
            'layer4_sha256': report['layer4_sha256']})
        for name in ('locked-test-evaluation.json', 'locked-test-selection.json', 'validation-error-review.json'):
            path = comparison_path.parent / name
            if path.is_file():
                artifact.add_file(str(path), name=name)
        for name in ('scripts/evaluate_vision_expansion.py',
                     'services/vision/src/inspectbeforebuy_vision/expansion_evaluation.py'):
            artifact.add_file(str(root / name), name='reproduction/' + name)
        run.log_artifact(artifact)
        url = run.url
        run.finish(exit_code=0)
        receipt = {'status': 'FINISHED', 'run_url': url, 'evaluation_run': evaluation_run,
                   'entity': entity, 'project': project, 'report_sha256': sha256(output)}
        write_json(receipt_path, receipt)
        return receipt
    except BaseException:
        run.finish(exit_code=1)
        raise


def verify(root, comparison_path):
    import math
    import tempfile
    import wandb
    root, comparison_path = Path(root), Path(comparison_path)
    output = comparison_path.parent / 'locked-test-evaluation.json'
    receipt = read_json(comparison_path.parent / 'locked-test-upload.json')
    report = read_json(output)
    run = wandb.Api(timeout=30).run(f"{receipt['entity']}/{receipt['project']}/{receipt['evaluation_run']}")
    if run.state != 'finished' or run.config['report_sha256'] != sha256(output):
        raise ValueError('remote test run is incomplete or mismatched')
    for key in ('model_run', 'head_sha256', 'layer4_sha256', 'split_sha256', 'config_sha256', 'selected_epoch', 'threshold'):
        if run.config[key] != report[key]:
            raise ValueError('remote checkpoint or threshold mismatch')
    for key in ('accuracy', 'macro_f1'):
        if not math.isclose(run.summary['test/' + key], report['test'][key], rel_tol=1e-8):
            raise ValueError('remote metric mismatch')
    if run.summary.get('checkpoint_fixed_before_test') is not True:
        raise ValueError('remote selection lock is missing')
    artifacts = [a for a in run.logged_artifacts() if a.type == 'vision-evaluation']
    if len(artifacts) != 1:
        raise ValueError('evaluation artifact missing')
    temporary_root = root / 'test/output/vision-expansion-evaluation'
    with tempfile.TemporaryDirectory(dir=temporary_root) as temporary:
        downloaded = Path(artifacts[0].get_entry('locked-test-evaluation.json').download(root=temporary))
        if sha256(downloaded) != sha256(output):
            raise ValueError('downloaded evaluation report checksum mismatch')
    assert_fingerprints(root, report['fingerprints'])
    proof = {'verified': True, 'run_url': run.url, 'report_download_verified': True,
             'checkpoint_fixed_before_test': True, 'active_model_unchanged': True,
             'report_sha256': sha256(output), 'model_run': report['model_run'], 'test': report['test']}
    write_json(comparison_path.parent / 'locked-test-wandb-verification.json', proof)
    return proof


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['review', 'evaluate', 'upload', 'verify'])
    parser.add_argument('--comparison', type=Path, default=ROOT / 'docs/evidence/ms3-expansion-20261108-r1/comparison.json')
    parser.add_argument('--evaluation-run', default='ms3-expansion-20261108-r1-test')
    parser.add_argument('--entity', default='yifanxu322-harvard-university')
    parser.add_argument('--project', default='inspectbeforebuy-ms3')
    args = parser.parse_args()
    if args.command == 'upload':
        result = upload(ROOT, args.comparison, args.evaluation_run, args.entity, args.project)
    else:
        result = globals()[args.command](ROOT, args.comparison)
    print(json.dumps({k: v for k, v in result.items() if k not in ('fingerprints', 'errors')}, indent=2))
