import hashlib
import json
import random
from collections import Counter, defaultdict
from pathlib import Path

import PIL
from PIL import Image, ImageDraw, ImageOps

from .dataset import hashes

LABELS = {'cracked': 'crack', 'not_cracked': 'no_crack'}
SPLITS = {'train': 'train', 'valid': 'val', 'test': 'test'}


def difference_hash(image: Image.Image) -> str:
    gray = image.convert('L').resize((9, 8), Image.Resampling.LANCZOS)
    pixels = list(gray.getdata())
    bits = 0
    for row in range(8):
        for column in range(8):
            bits = (bits << 1) | (pixels[row * 9 + column] > pixels[row * 9 + column + 1])
    return f'{bits:016x}'


def duplicate_groups(records: list, field: str) -> list:
    groups = defaultdict(list)
    for record in records:
        groups[record[field]].append(record)
    return [{'sample_ids': [r['sample_id'] for r in items],
             'cross_split': len({r['publisher_split'] for r in items}) > 1,
             'label_conflict': len({r['label'] for r in items}) > 1}
            for items in groups.values() if len(items) > 1]


def perceptual_groups(records: list) -> list:
    parents = list(range(len(records)))

    def find(index):
        while index != parents[index]:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    numbers = [int(r['dhash64'], 16) for r in records]
    for i, number in enumerate(numbers):
        for j in range(i):
            if (number ^ numbers[j]).bit_count() <= 4:
                parents[find(i)] = find(j)
    groups = defaultdict(list)
    for index, record in enumerate(records):
        groups[find(index)].append(record)
    candidates = []
    for items in groups.values():
        group_id = min(r['sample_id'] for r in items)
        for record in items:
            record['candidate_group_id'] = group_id
        if len(items) > 1:
            candidates.append({'sample_ids': [r['sample_id'] for r in items],
                               'cross_split': len({r['publisher_split'] for r in items}) > 1,
                               'label_conflict': len({r['label'] for r in items}) > 1})
    return candidates


def contact_sheets(root: Path, records: list, output: Path) -> dict:
    selected = {}
    for label in ('crack', 'no_crack'):
        items = [r for r in records if r['label'] == label]
        sample = random.Random(42).sample(items, min(20, len(items)))
        selected[label] = [r['sample_id'] for r in sample]
        sheet = Image.new('RGB', (1200, 40 + 285 * ((len(sample) + 4) // 5)), 'white')
        draw = ImageDraw.Draw(sheet)
        draw.text((12, 12), f'{label}: publisher labels; visual review required', fill='black')
        for index, record in enumerate(sample):
            x, y = (index % 5) * 240, 40 + (index // 5) * 285
            with Image.open(root / record['path']) as image:
                image = ImageOps.exif_transpose(image).convert('RGB')
                image.thumbnail((230, 230))
                sheet.paste(image, (x + (240 - image.width) // 2, y + (230 - image.height) // 2))
            draw.text((x + 5, y + 232), f"{index + 1}: {record['publisher_split']} {record['sample_id'][:8]}", fill='black')
            draw.text((x + 5, y + 248), Path(record['path']).name[:32], fill='black')
        sheet.save(output / f'vision_{label}_contact_sheet.png')
    return selected


def audit(root: Path, source: dict) -> dict:
    directory = root / 'data/raw' / source['dataset_version']
    records, rejected, unknown = [], [], []
    metadata_count = 0
    for path in sorted(directory.rglob('*')):
        if not path.is_file():
            continue
        relative = path.relative_to(directory)
        if '__MACOSX' in relative.parts or any(part.startswith('.') for part in relative.parts):
            metadata_count += 1
            continue
        parts = relative.parts
        if len(parts) != 4 or parts[0] != 'project_data' or parts[1] not in SPLITS or parts[2] not in LABELS:
            unknown.append(relative.as_posix())
            continue
        record = {'sample_id': hashlib.sha256(relative.as_posix().encode()).hexdigest()[:16],
                  'path': path.relative_to(root).as_posix(), 'sha256': hashes(path)['sha256'],
                  'label': LABELS[parts[2]], 'publisher_split': SPLITS[parts[1]],
                  'device_id': None, 'original_filename': path.name}
        try:
            with Image.open(path) as image:
                image.verify()
            with Image.open(path) as image:
                rgb = ImageOps.exif_transpose(image).convert('RGB')
                rgb.load()
                record.update(width=rgb.width, height=rgb.height, original_mode=image.mode,
                              pixel_sha256=hashlib.sha256(f'{rgb.width}x{rgb.height}:RGB'.encode() + rgb.tobytes()).hexdigest(),
                              dhash64=difference_hash(rgb))
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            rejected.append({**record, 'reason': str(exc)})
            continue
        records.append(record)
    exact = duplicate_groups(records, 'sha256')
    pixels = duplicate_groups(records, 'pixel_sha256')
    perceptual = perceptual_groups(records)
    output = root / 'test/output'
    output.mkdir(parents=True, exist_ok=True)
    sampled = contact_sheets(root, records, output)
    classes = dict(Counter(r['label'] for r in records))
    split_counts = {split: dict(Counter(r['label'] for r in records if r['publisher_split'] == split))
                    for split in SPLITS.values()}
    report = {'status': 'passed' if all(classes.get(label) for label in LABELS.values()) and not unknown else 'failed',
              'dataset_version': source['dataset_version'], 'archive_sha256': source['sha256'],
              'pillow_version': PIL.__version__, 'valid_images': len(records), 'class_counts': classes,
              'publisher_split_counts': split_counts, 'rejected_images': rejected,
              'metadata_files_ignored': metadata_count, 'unclassified_files': unknown,
              'exact_duplicate_groups': exact, 'decoded_pixel_duplicate_groups': pixels,
              'perceptual_candidate_groups': perceptual, 'perceptual_method': '64-bit dHash, Hamming <= 4, connected components; review candidates only',
              'cross_split_exact_groups': sum(g['cross_split'] for g in exact),
              'cross_split_pixel_groups': sum(g['cross_split'] for g in pixels),
              'label_conflict_pixel_groups': sum(g['label_conflict'] for g in pixels),
              'independent_device_count': None, 'preaugmentation_count': None,
              'training_ready': False, 'publisher_split_accepted': False,
              'next_required': ['review labels and image suitability', 'review duplicate candidates and provenance',
                                'freeze a group-safe split in Step09'],
              'contact_sheet_sample_ids': sampled}
    manifest = {'schema_version': '1.0', 'dataset_version': source['dataset_version'],
                'source_manifest': 'data/manifests/vision_source_v1.json', 'archive_sha256': source['sha256'],
                'label_map': {'no_crack': 0, 'crack': 1}, 'publisher_split_is_frozen_training_split': False,
                'candidate_groups_are_verified_devices': False, 'samples': records,
                'rejected_images': rejected, 'unclassified_files': unknown}
    (root / 'data/manifests/vision_raw_v1.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return report
