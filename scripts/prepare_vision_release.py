"""Package the validation-selected checkpoint and replay saved predictions.

This does not train, select a model, repeat model evaluation, or activate a model.
The original experiment, locked evaluation and previous serving bundle stay intact.
"""
import argparse
import copy
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sys
import time
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/vision/src'))

from inspectbeforebuy_vision.model import Predictor
from inspectbeforebuy_vision.preparation import read_json, sha256, write_json
from inspectbeforebuy_vision.preprocessing import MAX_BYTES, decode_image, transform

EVIDENCE = 'docs/evidence/ms3-expansion-20261108-r1'
VERSION = 'resnet18-layer4-gray-v1'


def prepare(root=ROOT):
    evidence = root / EVIDENCE
    report_path = evidence / 'locked-test-evaluation.json'
    report = read_json(report_path)
    verification = read_json(evidence / 'locked-test-wandb-verification.json')
    if not verification['verified'] or verification['report_sha256'] != sha256(report_path):
        raise ValueError('locked evaluation must have a verified remote report')
    # The pointer may legitimately change after evaluation. All immutable inputs must match.
    for name, digest in report['fingerprints'].items():
        if name != 'artifacts/vision/current.json' and sha256(root / name) != digest:
            raise ValueError('locked evaluation input changed: ' + name)
    source = root / 'artifacts/vision' / report['model_run']
    manifest = read_json(source / 'manifest.json')
    if (manifest['schema_version'] != 'vision-layer4-experiment-v1'
            or report['selected_arm'] != 'original'
            or manifest['confidence_threshold'] != report['threshold']):
        raise ValueError('unsupported or changed selected experiment')
    for component in ('head', 'layer4'):
        filename = 'classifier_head.pt' if component == 'head' else 'layer4.pt'
        if sha256(source / filename) != report[component + '_sha256']:
            raise ValueError('selected checkpoint changed')
    config = copy.deepcopy(manifest['config'])
    config['model_version'] = VERSION
    config['preprocessing'].update(version='gray-letterbox-imagenet-v1', color_mode='grayscale_rgb')
    config_path = root / 'config' / (VERSION + '.json')
    output = root / 'artifacts/vision' / VERSION
    if output.exists() or config_path.exists():
        raise FileExistsError('release already exists; verify it instead of overwriting it')
    write_json(config_path, config)
    release = {key: copy.deepcopy(value) for key, value in manifest.items() if key != 'training_experiment'}
    release.update(schema_version='vision-layer4-model-v1', runtime_compatible=True,
                   model_version=VERSION, config=config, config_sha256=sha256(config_path),
                   config_path=config_path.relative_to(root).as_posix(),
                   created_at=datetime.now(timezone.utc).isoformat(),
                   source_experiment=report['model_run'], source_manifest_sha256=sha256(source / 'manifest.json'),
                   locked_evaluation=report_path.relative_to(root).as_posix(),
                   locked_evaluation_sha256=sha256(report_path),
                   weights_artifact='https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/' + report['model_run'],
                   input_preprocessing='EXIF transpose -> grayscale RGB -> 224px letterbox -> ImageNet normalization')
    output.mkdir(parents=True)
    for name in ('classifier_head.pt', 'layer4.pt'):
        shutil.copyfile(source / name, output / name)
    write_json(output / 'manifest.json', release)
    Predictor(root, output)  # Includes reconstructed backbone hash and strict state loading.
    return {'prepared': VERSION, 'active_model_unchanged': True}


def verify(root=ROOT):
    model = Predictor(root, root / 'artifacts/vision' / VERSION)
    saved_path = root / 'test/output/vision-expansion-evaluation/test-predictions.json'
    records = read_json(saved_path)
    report_path = root / EVIDENCE / 'locked-test-evaluation.json'
    report = read_json(report_path)
    if sha256(report_path) != model.manifest['locked_evaluation_sha256']:
        raise ValueError('locked evaluation changed')
    if len(records) != report['test_samples'] or len({r['sample_id'] for r in records}) != len(records):
        raise ValueError('saved regression records are incomplete')
    split = read_json(root / model.config['split_manifest'])
    expected = {s['sample_id']: s for s in split['samples'] if s['split'] == 'test'}
    if set(expected) != {r['sample_id'] for r in records}:
        raise ValueError('saved prediction identities differ from locked split')
    differences, timings, tensors, expected_probs, http_supported = [], [], [], [], 0
    for row in records:
        s = expected[row['sample_id']]
        if any(row[k] != s[k] for k in ('path', 'sha256', 'source_path', 'source_sha256', 'label')):
            raise ValueError('saved input provenance changed')
        for path_key, hash_key in (('source_path', 'source_sha256'), ('path', 'sha256')):
            if sha256(root / row[path_key]) != row[hash_key]:
                raise ValueError('regression image changed')
        raw = (root / row['source_path']).read_bytes()
        image = decode_image(raw, max_bytes=20 * 1024 * 1024)
        exported = decode_image((root / row['path']).read_bytes(), max_bytes=20 * 1024 * 1024)
        tensor = transform(image, model.config['preprocessing'])
        if not tensor.equal(transform(exported, model.config['preprocessing'])):
            raise ValueError('raw photo and evaluated grayscale input differ')
        tensors.append(tensor)
        expected_probs.append([row['probabilities'][label] for label in ('no_crack', 'crack')])
        started = time.perf_counter()
        probs = model.probabilities(image).tolist()
        timings.append((time.perf_counter() - started) * 1000)
        differences.extend(abs(probs[i] - row['probabilities'][label]) for i, label in enumerate(('no_crack', 'crack')))
        # CPU float32 convolutions differ slightly between batch=1 HTTP and batch=32 evaluation.
        if max(differences) > 1e-5:
            raise ValueError('serving probabilities differ from fixed evaluation')
        result = model.predict(raw, image_id=row['sample_id'])
        if len(raw) <= MAX_BYTES:
            http_supported += 1
            if result['finding'] != row['predicted_label']:
                raise ValueError('serving decision differs from fixed evaluation')
        elif result['finding'] != 'abstain':
            raise ValueError('oversized image must abstain')
    with torch.inference_mode():
        size = model.config['batch_size']
        batched = torch.cat([model.head(model.backbone(torch.stack(tensors[i:i+size]))).softmax(1)
                             for i in range(0, len(tensors), size)])
    batch_difference = float((batched - torch.tensor(expected_probs)).abs().max())
    if batch_difference > 1e-5:
        raise ValueError('batch serving replay differs from saved evaluation')
    result = {'verified': True, 'model_version': VERSION, 'kind': 'serving regression replay; no model selection',
              'records': len(records), 'raw_input_tensor_matches_gray_export': True,
              'maximum_probability_difference': max(differences), 'api_size_compatible_photos': http_supported,
              'batch_probability_difference': batch_difference, 'float32_probability_tolerance': 1e-5,
              'model_inference_ms': {'median': sorted(timings)[len(timings)//2], 'max': max(timings)},
              'saved_predictions_sha256': sha256(saved_path), 'locked_evaluation_sha256': sha256(report_path),
              'manifest_sha256': sha256(root / 'artifacts/vision' / VERSION / 'manifest.json'),
              'verified_at': datetime.now(timezone.utc).isoformat()}
    write_json(root / EVIDENCE / 'serving-parity.json', result)
    return result


if __name__ == '__main__':
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['prepare', 'verify'])
    args = parser.parse_args()
    print(json.dumps(prepare() if args.command == 'prepare' else verify(), indent=2))
