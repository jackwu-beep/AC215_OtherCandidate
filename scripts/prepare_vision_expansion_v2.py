"""Combine both reviewed sources with the baseline, using grayscale for BOTH classes.

All new photographs enter training. Baseline validation/test membership and original
files remain fixed. The new PNG export applies the same grayscale conversion to
every split, then existing RGB letterbox / ImageNet normalization can be applied.
"""
import argparse
from collections import Counter
import hashlib
from pathlib import Path
import sys
import tempfile

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'services/vision/src')]

from prepare_vision_expansion import build as build_white, install_source, inventory, reviewed_additions
from inspectbeforebuy_vision.preparation import read_json, sha256, write_json

REVIEW = 'data/manifests/vision_cracked_screen_review_v1.json'
MANIFEST = 'data/manifests/vision_split_expanded_v2.json'
EXPORT = 'data/processed/vision_expanded_v2'
CONFIG = 'config/vision_expanded_v2.json'


def gray_image(path):
    with Image.open(path) as opened:
        return ImageOps.grayscale(ImageOps.exif_transpose(opened)).convert('RGB')


def check_partitions(samples):
    for field in ('sample_id', 'sha256', 'pixel_sha256', 'group_id'):
        owners = {}
        for row in samples:
            value = row[field]
            if value in owners and owners[value] != row['split']:
                raise ValueError(f'cross-split leakage after grayscale conversion: {field}')
            owners[value] = row['split']


def verify_frozen_export(root, destination, expected):
    if read_json(destination / 'manifest.json') != expected:
        raise ValueError('expanded v2 is frozen; use a new version rather than overwriting')
    names = {'manifest.json'} | {Path(r['path']).relative_to(EXPORT).as_posix() for r in expected['samples']}
    actual = {p.relative_to(destination).as_posix() for p in destination.rglob('*') if p.is_file()}
    if actual != names or any(sha256(root / r['path']) != r['sha256'] for r in expected['samples']):
        raise ValueError('expanded v2 exported photograph inventory or checksum changed')


def build(root, cracked_archive=None):
    baseline = build_white(root)
    review = read_json(root / REVIEW)
    for path, expected in review['protected_hashes'].items():
        if sha256(root / path) != expected:
            raise ValueError(f'protected expansion input changed: {path}')
    source = review['source']
    directory = root / source['local_directory']
    if cracked_archive is not None or not directory.exists():
        directory = install_source(root, source, cracked_archive)
    for path, expected in source['metadata_sha256'].items():
        if sha256(directory / path) != expected:
            raise ValueError('cracked-screen source annotations or attribution changed')
    records = inventory(root, directory, source_id=source['source_id'],
                        sample_prefix='cs_', label_map={'cracked': 'crack'})
    original_names = {}
    for annotation_path in directory.rglob('_annotations.coco.json'):
        for row in read_json(annotation_path)['images']:
            path = (annotation_path.parent / row['file_name']).relative_to(root).as_posix()
            original_names[path] = row['extra']['name']
    decisions = {r['sample_id']: r for r in review['samples']}
    selected_names = []
    for record in records:
        decision = decisions.get(record['sample_id'], {})
        if decision.get('original_source_name') != original_names[record['path']]:
            raise ValueError('original source identity changed')
        if decision.get('decision') == 'include':
            selected_names.append(original_names[record['path']])
    if len(set(selected_names)) != len(selected_names):
        raise ValueError('multiple augmented copies of a source photograph were selected')
    # Compare against ALL legacy raw files, including images excluded from its split.
    legacy = read_json(root / 'data/manifests/vision_raw_v1.json')['samples']
    legacy += [r for r in baseline['samples'] if r.get('source_id') == 'roboflow_crack_detection_white_v1']
    additions = reviewed_additions(records, review, legacy)
    raw_samples = sorted(baseline['samples'] + additions, key=lambda r: r['sample_id'])
    if len({r['sample_id'] for r in raw_samples}) != len(raw_samples):
        raise ValueError('combined source sample ID collision')
    # Validate the frozen membership before changing the file representation.
    original = read_json(root / 'data/manifests/vision_split_v2.json')['samples']
    for partition in ('val', 'test'):
        expected = {(r['sample_id'], r['label']) for r in original if r['split'] == partition}
        actual = {(r['sample_id'], r['label']) for r in raw_samples if r['split'] == partition}
        if actual != expected:
            raise ValueError('original validation/test membership changed')
    destination = root / EXPORT
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.vision-expand-gray-') as temporary:
        staging = Path(temporary) / 'dataset'
        exported = []
        for row in raw_samples:
            image = gray_image(root / row['path'])
            relative = f"{row['split']}/{row['label']}/{row['sample_id']}.png"
            target = staging / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            image.save(target, format='PNG')
            exported.append({**row, 'source_path': row['path'], 'source_sha256': row['sha256'],
                             'source_pixel_sha256': row['pixel_sha256'],
                             'source_id': row.get('source_id', 'screen_crack_v1'),
                             'path': f'{EXPORT}/{relative}', 'sha256': sha256(target),
                             'pixel_sha256': hashlib.sha256(
                                 f'{image.width}x{image.height}:RGB'.encode() + image.tobytes()).hexdigest()})
        check_partitions(exported)
        counts = {part: dict(Counter(r['label'] for r in exported if r['split'] == part))
                  for part in ('train', 'val', 'test')}
        train_counts = counts['train']
        training_total = sum(train_counts.values())
        result = {
            'schema_version': 'vision-expanded-split-v2', 'dataset_version': 'screen_crack_expanded_gray_v2',
            'samples': exported, 'counts': counts,
            'source_counts': dict(Counter(r['source_id'] for r in exported)),
            'new_source_training_only': True, 'publisher_split_used': False,
            'legacy_validation_test_membership_and_labels_unchanged': True,
            'legacy_original_files_unchanged': True, 'verified_device_ids': False,
            'file_preprocessing': 'EXIF transpose -> PIL grayscale -> RGB (3 identical channels) -> lossless PNG, all classes and splits',
            'model_preprocessing_config': CONFIG,
            'review_manifests': ['data/manifests/vision_white_review_v1.json', REVIEW],
            'input_hashes': {**review['protected_hashes'], REVIEW: sha256(root / REVIEW)},
            'leakage_checks': {'group_overlap': 0, 'sha256_overlap': 0, 'pixel_overlap': 0},
            'recommended_training_class_weights': {
                label: training_total / (2 * train_counts[label]) for label in ('no_crack', 'crack')},
            'limitations': [
                'Added photographs are reviewed source views, not verified independent physical devices.',
                'Class imbalance increases; the recommended class weights have not yet been used in a training run.',
                'Grayscale addresses color availability as a label shortcut; prior stretching/contrast/capture differences remain.',
                'New photographs are training-only; expanded-domain generalization has not been measured.',
                'Baseline evaluation membership is preserved, but its exported input pixels are now grayscale.',
                'Visual and similarity checks reduce overlap risk but cannot establish complete device independence.',
            ],
        }
        manifest_path = root / MANIFEST
        if manifest_path.exists() and read_json(manifest_path) != result:
            raise ValueError('expanded v2 manifest differs; create a new version')
        config = read_json(root / 'config/vision_v1.json')
        config.update(version='vision-expanded-gray-config-v2', model_version='resnet18-expanded-gray-v2',
                      split_manifest=MANIFEST, dataset_version=result['dataset_version'],
                      dataset_files_are_grayscale_rgb=True,
                      recommended_class_weights=result['recommended_training_class_weights'])
        if (root / CONFIG).exists() and read_json(root / CONFIG) != config:
            raise ValueError('expanded v2 configuration differs; create a new version')
        write_json(staging / 'manifest.json', result)
        if destination.exists():
            verify_frozen_export(root, destination, result)
        else:
            staging.rename(destination)
        write_json(manifest_path, result)
        write_json(root / CONFIG, config)
    print('Combined grayscale dataset: ' + EXPORT)
    print('Counts: ' + str(counts))
    print('Sources: ' + str(result['source_counts']))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cracked-archive', type=Path, help='optional pinned cracked screen v1 COCO ZIP for fresh installs')
    build(ROOT, parser.parse_args().cracked_archive)
