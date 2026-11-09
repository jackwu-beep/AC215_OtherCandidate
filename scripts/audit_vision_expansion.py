"""Inventory new public images, flag overlap and prepare blind label-review sheets.

No labels are accepted automatically and no original split/config/model is changed.
COCO box absence is not evidence that a screen is intact.
"""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import sys

from PIL import Image, ImageDraw, ImageOps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/vision/src'))
from inspectbeforebuy_vision.data_audit import difference_hash
from inspectbeforebuy_vision.preparation import grouped_samples, read_json, sha256, write_json


def coco_records(directory):
    directory = Path(directory).resolve()
    result = []
    for annotations in sorted(directory.rglob('_annotations.coco.json')):
        content = read_json(annotations)
        categories = {item['id']: item['name'] for item in content['categories']}
        by_image = defaultdict(list)
        for annotation in content['annotations']:
            by_image[annotation['image_id']].append(annotation)
        for image in sorted(content['images'], key=lambda row: row['file_name']):
            path = (annotations.parent / image['file_name']).resolve()
            if not path.is_relative_to(directory) or not path.is_file():
                raise ValueError('COCO image missing or outside source directory')
            labels = sorted({categories[a['category_id']] for a in by_image[image['id']]})
            key = path.relative_to(directory).as_posix()
            result.append({
                'sample_id': 'mdd11_' + hashlib.sha256(key.encode()).hexdigest()[:16],
                'source_id': 'mobile_damage_diagnosis_v11', 'path': path.relative_to(ROOT).as_posix(),
                'publisher_split': annotations.parent.name, 'source_labels': labels,
                'suggested_label': 'crack' if 'screen crack' in labels else None,
                'review_bucket': 'annotated_crack' if 'screen crack' in labels else
                                 'other_damage' if labels else 'unannotated',
                'annotation_file': annotations.relative_to(ROOT).as_posix(),
                'annotation_image_id': image['id'],
            })
    return result


def research_records(directory):
    result = []
    directory = Path(directory).resolve()
    for path in sorted((directory / 'phone_originals').iterdir()):
        if not path.is_file():
            continue
        result.append({
            'sample_id': 'broken_' + path.stem, 'source_id': 'broken_interfaces',
            'path': path.relative_to(ROOT).as_posix(), 'publisher_split': 'none',
            'source_labels': ['display_damage_research'], 'suggested_label': None,
            'review_bucket': 'research_originals',
        })
    return result


def image_metadata(record):
    path = ROOT / record['path']
    record['sha256'] = sha256(path)
    try:
        if path.stat().st_size > 20 * 1024 * 1024:
            raise ValueError('above_20_MiB_training_input_limit')
        with Image.open(path) as opened:
            if opened.format not in ('JPEG', 'PNG'):
                raise ValueError('unsupported_format_' + str(opened.format))
            if min(opened.size) < 64 or opened.width * opened.height > 20_000_000:
                raise ValueError('unsupported_image_dimensions')
            image = ImageOps.exif_transpose(opened).convert('RGB')
            image.load()
        record.update(width=image.width, height=image.height,
                      pixel_sha256=hashlib.sha256(f'{image.width}x{image.height}:RGB'.encode() + image.tobytes()).hexdigest(),
                      dhash64=difference_hash(image), mirrored_dhash64=difference_hash(ImageOps.mirror(image)))
        record['dhash_variants'] = sorted({difference_hash(view) for turn in (0, 90, 180, 270)
                                           for view in (image.rotate(turn, expand=True),
                                                        ImageOps.mirror(image.rotate(turn, expand=True)))})
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        record['reject_reason'] = str(error)
    record.update(label=None, review_status='pending', device_id=None)
    return record


def candidate_groups(records):
    """Exact/pixel/perceptual connected components; these are candidate identities."""
    parent = list(range(len(records)))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    def union(a, b):
        a, b = find(a), find(b)
        parent[max(a, b)] = min(a, b)
    seen = {}
    for i, row in enumerate(records):
        for key in ('sha256', 'pixel_sha256'):
            token = key, row[key]
            if token in seen:
                union(i, seen[token])
            seen[token] = i
        if row.get('legacy_candidate_group_id'):
            token = 'legacy_group', row['legacy_candidate_group_id']
            if token in seen:
                union(i, seen[token])
            seen[token] = i
    hashes = [[int(value, 16) for value in row.get('dhash_variants', [row['dhash64']])] for row in records]
    ordinary = [int(row['dhash64'], 16) for row in records]
    for i, values in enumerate(hashes):
        for j in range(i):
            if any((a ^ ordinary[j]).bit_count() <= 4 for a in values):
                union(i, j)
    result = defaultdict(list)
    for i, row in enumerate(records):
        result[find(i)].append(row)
    return list(result.values())


def contact_sheets(records, output):
    pages = {}
    for bucket in sorted({row['review_bucket'] for row in records}):
        rows = [r for r in records if r['review_bucket'] == bucket and not r.get('reject_reason')]
        # Every image remains represented, including possible duplicates/overlap.
        for page, start in enumerate(range(0, len(rows), 20), 1):
            sheet = Image.new('RGB', (1200, 1130), 'white')
            draw = ImageDraw.Draw(sheet)
            draw.text((8, 6), f'{bucket}: suitability/visible-crack review required; no model predictions shown', fill='black')
            selected = rows[start:start + 20]
            for index, row in enumerate(selected):
                x, y = index % 5 * 240, 30 + index // 5 * 275
                with Image.open(ROOT / row['path']) as opened:
                    image = ImageOps.exif_transpose(opened).convert('RGB')
                    image.thumbnail((230, 230))
                    sheet.paste(image, (x + (230 - image.width) // 2, y))
                draw.text((x + 4, y + 232), row['review_id'] + ': ' + row['sample_id'][:23], fill='black')
                draw.text((x + 4, y + 247), 'legacy=' + ','.join(row['legacy_partitions']) +
                          ' group=' + str(row['group_size']), fill='black')
            name = f'{bucket}-{page:03d}.jpg'
            sheet.save(output / name)
            pages[name] = [r['sample_id'] for r in selected]
    return pages


def audit(coco_dir, research_dir, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    records = [image_metadata(row) for row in coco_records(coco_dir) + research_records(research_dir)]
    old = read_json(ROOT / 'data/manifests/vision_raw_v1.json')['samples']
    owners = {r['sample_id']: r['split'] for r in read_json(ROOT / 'data/manifests/vision_split_v2.json')['samples']}
    for members in grouped_samples(old).values():
        partitions = sorted({owners[r['sample_id']] for r in members if r['sample_id'] in owners})
        for row in members:
            row.update(source_id='legacy', legacy_partitions=partitions,
                       legacy_candidate_group_id=row['candidate_group_id'])
    valid = [r for r in records if not r.get('reject_reason')]
    old_hashes = {r['sha256'] for r in old}
    old_pixels = {r['pixel_sha256'] for r in old}
    for members in candidate_groups(old + valid):
        group_id = min(r['sample_id'] for r in members)
        partitions = sorted({part for r in members if r['source_id'] == 'legacy' for part in r['legacy_partitions']})
        for row in members:
            if row['source_id'] != 'legacy':
                row.update(candidate_group_id=group_id, group_size=len(members), legacy_partitions=partitions,
                           exact_legacy_duplicate=row['sha256'] in old_hashes or row['pixel_sha256'] in old_pixels,
                           protected_legacy_overlap=bool(set(partitions) & {'val', 'test'}))
    for i, row in enumerate(records, 1):
        row['review_id'] = f'R{i:04d}'
        row.setdefault('legacy_partitions', [])
    pages = contact_sheets(records, output)
    with (output / 'review.csv').open('w', newline='') as stream:
        fields = ['review_id', 'sample_id', 'sha256', 'path', 'source_id', 'source_labels', 'suggested_label',
                  'candidate_group_id', 'legacy_partitions', 'protected_legacy_overlap', 'reject_reason',
                  'decision', 'reviewed_label', 'device_group', 'reviewer', 'reason']
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in records:
            item = {key: row.get(key, '') for key in fields}
            item['source_labels'] = ';'.join(row['source_labels'])
            item['legacy_partitions'] = ';'.join(row['legacy_partitions'])
            writer.writerow(item)
    summary = {
        'status': 'audited_pending_review', 'training_ready': False,
        'source_image_counts': dict(Counter(r['source_id'] for r in records)),
        'source_annotation_buckets': dict(Counter(r['review_bucket'] for r in records)),
        'valid_images': len(valid), 'rejected_images': sum('reject_reason' in r for r in records),
        'exact_legacy_duplicate_images': sum(r.get('exact_legacy_duplicate', False) for r in records),
        'protected_legacy_overlap_candidate_images': sum(r.get('protected_legacy_overlap', False) for r in records),
        'candidate_groups_with_new_images': len({r['candidate_group_id'] for r in valid}),
        'reviewed_images': 0, 'samples': records, 'contact_sheets': pages,
        'legacy_split_sha256': sha256(ROOT / 'data/manifests/vision_split_v2.json'),
        'limitations': ['No source labels have been accepted without review.',
                       'Missing crack annotations do not establish no_crack.',
                       'Perceptual clusters are candidates, not verified device IDs.',
                       'The existing data/configuration/model are unchanged.'],
    }
    write_json(output / 'inventory.json', summary)
    print(json.dumps({key: value for key, value in summary.items() if key not in ('samples', 'contact_sheets')}, indent=2))
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--coco-dir', type=Path, default=ROOT / 'data/raw/vision_expansion_v1/mobile_damage_diagnosis_v11')
    parser.add_argument('--research-dir', type=Path, default=ROOT / '.cache/vision-dataset-expansion/broken-interfaces')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    audit(args.coco_dir, args.research_dir, args.output)
