"""Build a reviewed, training-only expansion without changing the frozen baseline.

The review pins all source photographs. Publisher splits are deliberately ignored:
all added photographs belong to training, including repeated views of a device.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/vision/src'))

from inspectbeforebuy_vision.data_audit import difference_hash
from inspectbeforebuy_vision.dataset import safe_members, verify_extracted
from inspectbeforebuy_vision.preparation import read_json, sha256, verified_split, write_json

REVIEW = 'data/manifests/vision_white_review_v1.json'
MANIFEST = 'data/manifests/vision_split_expanded_v1.json'
EXPORT = 'data/processed/vision_expanded_v1'
LABELS = {'cracked-phones': 'crack', 'not-cracked-phones': 'no_crack'}


def install_source(root, source, archive_path=None):
    package = root / source['cached_archive']
    supplied = Path(archive_path) if archive_path else package
    if supplied.stat().st_size != source['archive_size_bytes'] or sha256(supplied) != source['archive_sha256']:
        raise ValueError('source ZIP does not match the reviewed archive')
    directory = root / source['local_directory']
    with zipfile.ZipFile(supplied) as archive:
        files = safe_members(archive)
        if sum(e.file_size for e in files) > 100 * 1024 * 1024:
            raise ValueError('unexpected expanded archive size')
        if directory.exists():
            verify_extracted(directory, files)
        else:
            directory.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=directory.parent, prefix='.white-unpack-') as temporary:
                staging = Path(temporary) / 'source'
                staging.mkdir()
                for entry in files:
                    target = staging / entry.filename
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(entry) as src, target.open('wb') as dst:
                        shutil.copyfileobj(src, dst)
                verify_extracted(staging, files)
                staging.rename(directory)
    if supplied.resolve() != package.resolve():
        if package.exists() and sha256(package) != source['archive_sha256']:
            raise ValueError('cached source ZIP differs')
        package.parent.mkdir(parents=True, exist_ok=True)
        if not package.exists():
            shutil.copy2(supplied, package)
    return directory


def inventory(root, directory, *, source_id='roboflow_crack_detection_white_v1',
              sample_prefix='white_', label_map=None):
    label_map = LABELS if label_map is None else label_map
    result = []
    for annotation_file in sorted(directory.rglob('_annotations.coco.json')):
        coco = read_json(annotation_file)
        categories = {c['id']: c['name'] for c in coco['categories']}
        annotations = defaultdict(list)
        for annotation in coco['annotations']:
            annotations[annotation['image_id']].append(annotation)
        for item in sorted(coco['images'], key=lambda r: r['file_name']):
            path = (annotation_file.parent / item['file_name']).resolve()
            if not path.is_relative_to(directory.resolve()) or not path.is_file():
                raise ValueError('COCO image missing or outside the source directory')
            labels = {categories[a['category_id']] for a in annotations[item['id']]}
            if len(labels) != 1 or not labels <= label_map.keys():
                raise ValueError('source photograph needs one explicit binary class')
            with Image.open(path) as opened:
                if opened.format not in ('JPEG', 'PNG') or opened.width * opened.height > 20_000_000:
                    raise ValueError('unsupported source image')
                image = ImageOps.exif_transpose(opened).convert('RGB')
                image.load()
            key = path.relative_to(directory).as_posix()
            result.append({
                'sample_id': sample_prefix + hashlib.sha256(key.encode()).hexdigest()[:16],
                'source_id': source_id,
                'path': path.relative_to(root).as_posix(), 'sha256': sha256(path),
                'pixel_sha256': hashlib.sha256(
                    f'{image.width}x{image.height}:RGB'.encode() + image.tobytes()).hexdigest(),
                'width': image.width, 'height': image.height, 'dhash64': difference_hash(image),
                'dhash_variants': sorted({difference_hash(view)
                    for turn in (0, 90, 180, 270)
                    for view in (image.rotate(turn, expand=True),
                                 ImageOps.mirror(image.rotate(turn, expand=True)))}),
                'label': label_map[next(iter(labels))], 'publisher_split': annotation_file.parent.name,
                'original_filename': item['file_name'],
            })
    return result


def reviewed_additions(records, review, legacy):
    decisions = {r['sample_id']: r for r in review['samples']}
    if (len(decisions) != len(review['samples']) or len(records) != len(decisions)
            or set(decisions) != {r['sample_id'] for r in records}):
        raise ValueError('review must cover every source photograph exactly once')
    old_hashes = {r['sha256'] for r in legacy}
    old_pixels = {r['pixel_sha256'] for r in legacy}
    reviewed_pairs = {(r['new_sample_id'], r['legacy_sample_id']): r
                      for r in review['legacy_pair_reviews']}
    added, seen_sha, seen_pixels = [], set(), set()
    for record in records:
        decision = decisions[record['sample_id']]
        if (record['sha256'] != decision['sha256'] or record['label'] != decision['source_label']
                or decision['decision'] not in ('include', 'exclude') or not decision['reason']):
            raise ValueError('review checksum, label or decision differs')
        if decision['decision'] == 'exclude':
            continue
        if decision['reviewed_label'] != record['label'] or not decision['capture_group']:
            raise ValueError('included sample lacks a matching reviewed label or capture group')
        if record['sha256'] in old_hashes or record['pixel_sha256'] in old_pixels:
            raise ValueError('expansion contains an existing photograph')
        if record['sha256'] in seen_sha or record['pixel_sha256'] in seen_pixels:
            raise ValueError('expansion contains an exact duplicate')
        seen_sha.add(record['sha256'])
        seen_pixels.add(record['pixel_sha256'])
        for old in legacy:
            distance = min((int(h, 16) ^ int(old['dhash64'], 16)).bit_count()
                           for h in record['dhash_variants'])
            if distance > review['legacy_dhash_review_distance']:
                continue
            pair = reviewed_pairs.get((record['sample_id'], old['sample_id']), {})
            if (pair.get('decision') != 'different_photograph'
                    or pair.get('new_sha256') != record['sha256']
                    or pair.get('legacy_sha256') != old['sha256']):
                raise ValueError('unresolved legacy overlap candidate; do not add it to training')
        row = {k: v for k, v in record.items() if k != 'dhash_variants'}
        row.update(split='train', group_id=decision['capture_group'],
                   candidate_group_id=decision['capture_group'], device_id=None)
        added.append(row)
    return added


def combined_manifest(baseline, additions, review_sha256):
    samples = sorted(baseline['samples'] + additions, key=lambda r: r['sample_id'])
    if len({r['sample_id'] for r in samples}) != len(samples):
        raise ValueError('sample ID collision')
    for field in ('sha256', 'pixel_sha256', 'group_id'):
        owners = {}
        for row in samples:
            token = row[field]
            if token in owners and owners[token] != row['split']:
                raise ValueError(f'cross-split leakage: {field}')
            owners[token] = row['split']
    return {
        'schema_version': 'vision-expanded-split-v1', 'dataset_version': 'screen_crack_expanded_v1',
        'samples': samples,
        'counts': {part: dict(Counter(r['label'] for r in samples if r['split'] == part))
                   for part in ('train', 'val', 'test')},
        'added_counts': dict(Counter(r['label'] for r in additions)),
        'review_manifest': REVIEW, 'review_sha256': review_sha256,
        'publisher_split_used': False, 'new_source_training_only': True,
        'legacy_validation_and_test_unchanged': True, 'verified_device_ids': False,
        'preprocessing_config': 'config/vision_v1.json',
        'leakage_checks': {'group_overlap': 0, 'sha256_overlap': 0, 'pixel_overlap': 0},
        'limitations': [
            'Additional files include repeated physical devices; these are not 66 independent devices.',
            'New examples predominantly show white displays; seller-photo generalization is unproven.',
            'Existing validation/test were used in prior experiments; no new independent benchmark was created.',
            'Perceptual screening and visual review cannot prove the absence of every duplicate device.',
        ],
    }


def build(root, archive_path=None):
    review = read_json(root / REVIEW)
    directory = install_source(root, review['source'], archive_path)
    for path, expected in review['protected_hashes'].items():
        if sha256(root / path) != expected:
            raise ValueError(f'protected baseline input changed: {path}')
    baseline = verified_split(root)
    legacy = read_json(root / 'data/manifests/vision_raw_v1.json')['samples']
    records = inventory(root, directory)
    additions = reviewed_additions(records, review, legacy)
    result = combined_manifest(baseline, additions, sha256(root / REVIEW))
    result['input_hashes'] = dict(review['protected_hashes'])
    destination = root / EXPORT
    manifest_path = root / MANIFEST
    if manifest_path.exists() and read_json(manifest_path) != result:
        raise ValueError('expanded split is frozen; create a new version instead of overwriting')
    files = {f"{s['split']}/{s['label']}/{s['sample_id']}{Path(s['path']).suffix.lower()}": s
             for s in result['samples']}
    if destination.exists():
        actual = {p.relative_to(destination).as_posix() for p in destination.rglob('*') if p.is_file()}
        if actual != set(files) | {'manifest.json'} or read_json(destination / 'manifest.json') != result:
            raise ValueError('existing expanded export differs')
        if any(sha256(destination / name) != row['sha256'] for name, row in files.items()):
            raise ValueError('existing exported photograph changed')
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.vision-expand-') as temporary:
            staging = Path(temporary) / 'dataset'
            for name, row in files.items():
                target = staging / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / row['path'], target)
                if sha256(target) != row['sha256']:
                    raise ValueError('exported photograph checksum differs')
            write_json(staging / 'manifest.json', result)
            staging.rename(destination)
    write_json(manifest_path, result)
    print(json.dumps({k: result[k] for k in ('dataset_version', 'counts', 'added_counts', 'leakage_checks')}, indent=2))
    print(f'Dataset: {EXPORT}\nManifest: {MANIFEST}')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, help='local, checksum-pinned White Version COCO ZIP')
    build(ROOT, parser.parse_args().archive)
