"""Train and verify a run-scoped Vision release without editing the local serving pointer."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/vision/src'))
from inspectbeforebuy_vision.preparation import make_split, read_json, sha256, verified_split, write_json

CONFIG = 'config/resnet18-layer4-gray-v1.json'
INITIAL = 'artifacts/vision/resnet18-head-v2'
LIMITS = {'macro_f1': 0.95, 'crack_recall': 0.95, 'coverage': 0.95}
FILES = ('manifest.json', 'classifier_head.pt', 'layer4.pt', 'training.json', 'evaluation.json')


def revision(root):
    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()


def gate(metrics):
    values = {'macro_f1': metrics['macro_f1'], 'crack_recall': metrics['classes']['crack']['recall'],
              'coverage': metrics['coverage']}
    for key, value in values.items():
        if type(value) not in (float, int) or not math.isfinite(value) or not LIMITS[key] <= value <= 1:
            raise ValueError(f'Vision validation gate rejected {key}={value}, minimum {LIMITS[key]}')
    return values


def inputs(root):
    split_path = read_json(root / 'config/vision_v1.json')['split_manifest']
    paths = [CONFIG, 'config/vision_v1.json', split_path, 'data/manifests/vision_source_v1.json',
             'data/manifests/vision_raw_v1.json', 'data/manifests/vision_review_v1.json',
             'data/manifests/vision_backbone_v1.json', INITIAL + '/classifier_head.pt',
             INITIAL + '/manifest.json', 'services/vision/uv.lock', 'scripts/ci_vision.py']
    paths.extend(str(p.relative_to(root)) for p in sorted((root / 'services/vision/src').rglob('*.py')))
    return {p: sha256(root / p) for p in paths}


def checked_rows(root):
    config = read_json(root / 'config/vision_v1.json')
    split = verified_split(root)
    regenerated = make_split(read_json(root / 'data/manifests/vision_raw_v1.json')['samples'],
                             read_json(root / 'data/manifests/vision_review_v1.json')['samples'], config)
    if regenerated['samples'] != split['samples']:
        raise ValueError('split differs from reviewed and deduplicated inputs')
    return split['samples']


def pin(model):
    return {k: model[k] for k in ('model_version', 'dataset_version', 'head_sha256', 'backbone_sha256')} | {
        'preprocessing_version': model['config']['preprocessing']['version'],
        'threshold': model['confidence_threshold'], 'execution_mode': 'live'}


def train(root, output):
    import torch
    from inspectbeforebuy_vision.expansion_training import fit
    from inspectbeforebuy_vision.finetuning import PROTOCOL, trunk_features
    from inspectbeforebuy_vision.model import Predictor, bootstrap, load_backbone, state_digest
    from inspectbeforebuy_vision.training import features, metrics

    output.mkdir(parents=True, exist_ok=False)
    bootstrap(root)
    source = inputs(root)
    rows = checked_rows(root)
    parts = {part: [s for s in rows if s['split'] == part] for part in ('train', 'val', 'test')}
    config = read_json(root / CONFIG)
    split = read_json(root / 'config/vision_v1.json')['split_manifest']
    config.update(split_manifest=split, dataset_files_are_grayscale_rgb=False,
                  dataset_version='gray-' + source[split][:16], early_stopping=False,
                  learning_rate=PROTOCOL['head_learning_rate'], layer4_learning_rate=PROTOCOL['layer4_learning_rate'])
    config.pop('recommended_class_weights', None)
    config.pop('patience', None)
    torch.set_num_threads(config['cpu_threads'])
    torch.use_deterministic_algorithms(True)
    torch.manual_seed(config['seed'])
    initial = read_json(root / INITIAL / 'manifest.json')
    if source[INITIAL + '/classifier_head.pt'] != initial['head_sha256']:
        raise ValueError('initial head checksum mismatch')
    backbone = load_backbone(root, initial['backbone_sha256'])
    head = torch.nn.Linear(512, 2)
    # A new split may place former training rows in the holdout. Never reuse
    # a supervised initializer across split versions.
    config['warm_start'] = initial['split_sha256'] == source[split]
    if config['warm_start']:
        head.load_state_dict(torch.load(root / INITIAL / 'classifier_head.pt', weights_only=True, map_location='cpu'))
    # Images applies the same EXIF, grayscale, letterbox and normalization as HTTP inference.
    x, y = trunk_features(backbone, root, parts['train'], config)
    vx, vy = trunk_features(backbone, root, parts['val'], config)
    history = fit(backbone, head, x, y, vx, vy, config, steps_per_round=16, rounds=config['validation_rounds'])
    write_json(output / 'training.json', history)
    scores = gate(history['selected_validation_metrics'])
    torch.save(head.state_dict(), output / 'classifier_head.pt')
    torch.save(backbone.layer4.state_dict(), output / 'layer4.pt')
    head_hash, block_hash = sha256(output / 'classifier_head.pt'), sha256(output / 'layer4.pt')
    identity = json.dumps([source, head_hash, block_hash, history['selected_threshold']], sort_keys=True)
    config['model_version'] = 'ms5-gray-' + hashlib.sha256(identity.encode()).hexdigest()[:20]
    model = {'schema_version': 'vision-layer4-model-v1', 'runtime_compatible': True,
             'architecture': 'resnet18', 'config': config, 'model_version': config['model_version'],
             'dataset_version': config['dataset_version'], 'split_sha256': source[split],
             'backbone_weights': 'IMAGENET1K_V1', 'backbone_sha256': initial['backbone_sha256'],
             'backbone_state_sha256': state_digest(backbone), 'head_sha256': head_hash,
             'layer4_sha256': block_hash, 'confidence_threshold': history['selected_threshold'],
             'selected_epoch': history['selected_epoch'], 'scope': 'image', 'score_type': 'softmax_uncalibrated'}
    write_json(output / 'manifest.json', model)
    loaded = Predictor(root, output)
    if state_digest(loaded.head) != state_digest(head):
        raise ValueError('head reload mismatch')

    def score(part):
        x, y = features(loaded.backbone, root, parts[part], config)
        with torch.inference_mode():
            probabilities = loaded.head(x).softmax(1)
        return metrics(y.tolist(), [int(p.argmax()) if float(p.max()) >= model['confidence_threshold']
                                   else -1 for p in probabilities])

    validation = score('val')
    if validation != history['selected_validation_metrics']:
        raise ValueError('reloaded model does not reproduce validation')
    # Fixed weights and threshold. Test results are reporting only.
    report = {'validation': validation, 'test': score('test'), 'counts': {k: len(v) for k, v in parts.items()},
              'torch': str(torch.__version__), 'python': sys.version.split()[0]}
    write_json(output / 'evaluation.json', report)
    receipt = {'schema': 'ibb-vision-promotion-v1', 'revision': revision(root), 'inputs': source,
               'files': {p: sha256(output / p) for p in FILES}, 'pin': pin(model),
               'minimum': LIMITS, 'validation': scores}
    write_json(output / 'release.json', receipt)
    return verify(root, output)


def verify(root, output):
    receipt = read_json(output / 'release.json')
    model = read_json(output / 'manifest.json')
    history = read_json(output / 'training.json')
    evaluation = read_json(output / 'evaluation.json')
    files = {p: sha256(output / p) for p in FILES}
    if (receipt['schema'] != 'ibb-vision-promotion-v1' or receipt['revision'] != revision(root)
            or receipt['inputs'] != inputs(root) or receipt['files'] != files
            or model['layer4_sha256'] != files['layer4.pt'] or model['head_sha256'] != files['classifier_head.pt']
            or receipt['pin'] != pin(model) or receipt['minimum'] != LIMITS
            or receipt['validation'] != gate(evaluation['validation'])
            or evaluation['validation'] != history['selected_validation_metrics']
            or model['confidence_threshold'] != history['selected_threshold']
            or model['selected_epoch'] != history['selected_epoch']
            or history['test_used_in_training_or_selection'] is not False
            or not all(history[k] is True for k in ('frozen_trunk_unchanged', 'batchnorm_unchanged',
                                                    'layer4_changed', 'head_changed'))):
        raise ValueError('Vision release differs from approved inputs or checkpoint')
    return receipt


def candidate(root):
    path = os.environ.get('IBB_CI_VISION_BUNDLE')
    if not path:
        return None
    directory = Path(path).resolve()
    return directory, verify(root, directory)['pin']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['train', 'verify'])
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    result = (train if args.command == 'train' else verify)(ROOT, args.directory)
    print(json.dumps(result, indent=2))
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as stream:
            stream.write('### Vision validation passed\n\n```json\n' + json.dumps({
                'model': result['pin'], 'minimum': LIMITS, 'validation': result['validation'],
                'test_report_only': read_json(args.directory / 'evaluation.json')['test']}, indent=2) + '\n```\n')
