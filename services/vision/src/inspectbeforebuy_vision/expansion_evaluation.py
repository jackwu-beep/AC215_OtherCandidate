"""Read-only evaluation of the selected grayscale layer4 experiment."""
import hashlib
import json
from pathlib import Path

from PIL import ImageChops
import torch
from torch.utils.data import DataLoader, Dataset

from .finetuning import load_experiment
from .model import state_digest
from .preparation import read_json, sha256
from .preprocessing import decode_image, transform
from .training import metrics

LABEL_MAP = {'no_crack': 0, 'crack': 1}


def inside(root, name):
    path = (Path(root) / name).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError('evaluation input is outside the repository')
    return path


def selected_arm(comparison):
    rank = lambda arm: (comparison['results'][arm]['validation']['macro_f1'],
                        comparison['results'][arm]['validation']['coverage'])
    winner = 'expanded' if rank('expanded') > rank('original') else 'original'
    if comparison['validation_preferred_arm'] != winner or comparison['test_evaluated'] is not False:
        raise ValueError('selection must match the completed validation-only comparison')
    return winner


def context(root, comparison_path, arm):
    root, comparison_path = Path(root).resolve(), Path(comparison_path).resolve()
    comparison = read_json(comparison_path)
    run_id = comparison['arms'][arm]
    model_dir = inside(root, 'artifacts/vision/' + run_id)
    manifest_path, training_path = model_dir / 'manifest.json', model_dir / 'training.json'
    manifest, training = read_json(manifest_path), read_json(training_path)
    receipt_path = comparison_path.parent / (arm + '-receipt.json')
    config_path = comparison_path.parent / (arm + '-config.json')
    receipt, config = read_json(receipt_path), read_json(config_path)
    if (manifest['schema_version'] != 'vision-layer4-experiment-v1'
            or manifest['model_version'] != run_id or manifest['config'] != config
            or not config.get('dataset_files_are_grayscale_rgb') or config['label_map'] != LABEL_MAP):
        raise ValueError('checkpoint does not declare the matching grayscale layer4 configuration')
    if training['test_used_in_training_or_selection'] is not False or receipt['test_evaluated'] is not False:
        raise ValueError('training used test data or has already reported test evaluation')
    split_path = inside(root, config['split_manifest'])
    paths = [comparison_path, manifest_path, training_path, receipt_path, config_path, split_path,
             model_dir / 'classifier_head.pt', model_dir / 'layer4.pt']
    fingerprints = {p.relative_to(root).as_posix(): sha256(p) for p in paths}
    expected = {'config_sha256': sha256(config_path), 'split_sha256': sha256(split_path),
                'head_sha256': sha256(model_dir / 'classifier_head.pt'),
                'layer4_sha256': sha256(model_dir / 'layer4.pt')}
    if any(manifest[k] != v or receipt[k] != v for k, v in expected.items()):
        raise ValueError('configuration, split or checkpoint checksum mismatch')
    result = comparison['results'][arm]
    if (manifest['selected_epoch'] != training['selected_epoch']
            or manifest['selected_epoch'] != result['selected_epoch']
            or manifest['confidence_threshold'] != training['selected_threshold']
            or training['selected_validation_metrics'] != result['validation']
            or receipt['validation'] != result['validation']):
        raise ValueError('selected checkpoint differs from the validation decision')
    return {'arm': arm, 'run_id': run_id, 'model_dir': model_dir, 'manifest': manifest,
            'config': config, 'split': read_json(split_path), 'fingerprints': fingerprints}


def partition_samples(split, legacy, partition):
    if partition not in ('val', 'test'):
        raise ValueError('evaluation only accepts validation or test')
    samples = split['samples']
    if len({r['sample_id'] for r in samples}) != len(samples):
        raise ValueError('duplicate sample IDs in the evaluation split')
    for field in ('group_id', 'sha256', 'pixel_sha256'):
        owners = {}
        for row in samples:
            value = row[field]
            if value in owners and owners[value] != row['split']:
                raise ValueError('cross-split overlap: ' + field)
            owners[value] = row['split']
    original = {r['sample_id']: r for r in legacy['samples'] if r['split'] == partition}
    selected = [r for r in samples if r['split'] == partition]
    if {r['sample_id'] for r in selected} != set(original):
        raise ValueError('evaluation identities differ from the frozen original partition')
    for row in selected:
        old = original[row['sample_id']]
        if (row['label'] != old['label'] or row['source_id'] != 'screen_crack_v1'
                or row['source_path'] != old['path'] or row['source_sha256'] != old['sha256']):
            raise ValueError('evaluation labels or source photographs changed')
    return sorted(selected, key=lambda r: r['sample_id'])


class GrayscaleInputs(Dataset):
    def __init__(self, root, samples, config):
        self.root, self.samples, self.config = root, samples, config
        if not config.get('dataset_files_are_grayscale_rgb') or config['label_map'] != LABEL_MAP:
            raise ValueError('explicit grayscale preprocessing and label map are required')

    def __len__(self):
        return len(self.samples)

    def __getitem__(self, index):
        row = self.samples[index]
        raw = inside(self.root, row['path']).read_bytes()
        if hashlib.sha256(raw).hexdigest() != row['sha256']:
            raise ValueError('evaluation image checksum mismatch')
        image = decode_image(raw, max_bytes=20 * 1024 * 1024)
        r, g, b = image.split()
        if ImageChops.difference(r, g).getbbox() or ImageChops.difference(r, b).getbbox():
            raise ValueError('expected the exact grayscale RGB export used by training')
        return transform(image, self.config['preprocessing']), LABEL_MAP[row['label']]


def classify(samples, probabilities, threshold):
    if len(samples) != len(probabilities) or not 0.5 <= threshold <= 1:
        raise ValueError('prediction count or locked threshold is invalid')
    result = []
    for row, p in zip(samples, probabilities):
        values = [float(v) for v in p]
        if len(values) != 2 or any(not 0 <= v <= 1 for v in values) or abs(sum(values) - 1) > 1e-5:
            raise ValueError('invalid binary class probabilities')
        predicted = 0 if values[0] >= values[1] else 1
        gated = predicted if max(values) >= threshold else -1
        result.append({**row, 'true_index': LABEL_MAP[row['label']], 'predicted_index': predicted,
                       'predicted_label': ('no_crack', 'crack')[predicted], 'gated_index': gated,
                       'probabilities': dict(zip(('no_crack', 'crack'), values)), 'score': max(values)})
    return result


def summarize(records, gated=False):
    return metrics([r['true_index'] for r in records],
                   [r['gated_index'] if gated else r['predicted_index'] for r in records])


@torch.inference_mode()
def predict(root, ctx, samples):
    config = ctx['config']
    torch.set_num_threads(config['cpu_threads'])
    backbone, head = load_experiment(root, ctx['model_dir'])
    if state_digest(backbone) != ctx['manifest']['backbone_state_sha256']:
        raise ValueError('restored backbone state differs from the trained checkpoint')
    probabilities = []
    for images, _ in DataLoader(GrayscaleInputs(root, samples, config),
                                batch_size=config['batch_size'], num_workers=0):
        probabilities.extend(head(backbone(images)).softmax(1).tolist())
    return classify(samples, probabilities, ctx['manifest']['confidence_threshold'])


def identities_sha256(samples):
    identity = [{k: r[k] for k in ('sample_id', 'label', 'sha256', 'source_sha256')} for r in samples]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def assert_fingerprints(root, fingerprints):
    if any(sha256(inside(root, name)) != expected for name, expected in fingerprints.items()):
        raise ValueError('locked input changed; do not evaluate or reselect a checkpoint')
