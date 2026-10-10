"""Reviewed, deduplicated, stratified group splits with verifiable input hashes."""
import hashlib
import json
import random
from collections import Counter, defaultdict
from pathlib import Path


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')


def read_json(path: Path):
    return json.loads(path.read_text())


def grouped_samples(samples):
    """Union all known hashes/candidate clusters before filtering anything."""
    parent = {s['sample_id']: s['sample_id'] for s in samples}
    def find(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key
    seen = {}
    for s in samples:
        # Publisher filenames such as download.jpeg are not reliable image identities.
        for kind, value in [('sha', s['sha256']), ('pixel', s['pixel_sha256']),
                            ('candidate', s['candidate_group_id'])]:
            if not value:
                continue
            token = kind, value
            if token in seen:
                a, b = find(s['sample_id']), find(seen[token])
                parent[max(a, b)] = min(a, b)
            seen[token] = s['sample_id']
    groups = defaultdict(list)
    for s in samples:
        groups[find(s['sample_id'])].append(s)
    return dict(groups)


def make_split(samples, reviews, config):
    review = {r['sample_id']: r for r in reviews}
    if len(review) != len(samples) or set(review) != {s['sample_id'] for s in samples}:
        raise ValueError('review must cover every raw sample exactly once')
    groups = defaultdict(list)
    excluded, duplicates = [], []
    for gid, members in sorted(grouped_samples(samples).items()):
        conflict = len({s['label'] for s in members}) != 1
        pixels = set()
        for s in sorted(members, key=lambda x: x['sample_id']):
            r = review[s['sample_id']]
            if r['sha256'] != s['sha256'] or r['decision'] not in ('include', 'exclude'):
                raise ValueError('review hash or decision is invalid')
            reason = 'conflicting_label_group' if conflict else r['reason'] if r['decision'] == 'exclude' else None
            if reason:
                excluded.append({'sample_id': s['sample_id'], 'reason': reason, 'group_id': gid})
            elif s['pixel_sha256'] in pixels:
                duplicates.append({'sample_id': s['sample_id'], 'group_id': gid, 'reason': 'duplicate_decoded_pixels'})
            else:
                pixels.add(s['pixel_sha256'])
                groups[s['label']].append({**s, 'group_id': gid})
    result = []
    for label in sorted(config['label_map']):
        by_group = defaultdict(list)
        for s in groups[label]:
            by_group[s['group_id']].append(s)
        items = list(sorted(by_group.items()))
        random.Random(config['seed']).shuffle(items)
        items.sort(key=lambda x: -len(x[1]))
        n = len(items)
        minimum = config['minimum_eval_groups_per_class']
        if 2 * minimum >= n:
            raise ValueError(f'not enough independent candidate groups for {label}: {n}')
        total = sum(len(v) for _, v in items)
        counts = Counter()
        allocated_groups = Counter()
        required = {'train': 1, 'val': minimum, 'test': minimum}
        for index, (_, members) in enumerate(items):
            deficits = {k: max(0, required[k] - allocated_groups[k]) for k in required}
            choices = [k for k in required if deficits[k]] if n - index <= sum(deficits.values()) else list(required)
            split = max(choices,
                        key=lambda k: total * config['split_fractions'][k] - counts[k])
            allocated_groups[split] += 1
            counts[split] += len(members)
            result.extend({**s, 'split': split} for s in members)
    result.sort(key=lambda s: s['sample_id'])
    for key in ('group_id', 'pixel_sha256', 'sha256'):
        owners = {}
        for s in result:
            if key in s and s[key] in owners and owners[s[key]] != s['split']:
                raise ValueError(f'cross-split leakage: {key}')
            owners[s[key]] = s['split']
    counts = {split: dict(Counter(s['label'] for s in result if s['split'] == split))
              for split in ('train', 'val', 'test')}
    group_counts = {split: {label: len({s['group_id'] for s in result if s['split'] == split and s['label'] == label})
                            for label in config['label_map']} for split in counts}
    return {'schema_version': 'vision-split-v1', 'samples': result, 'excluded': excluded,
            'deduplicated': duplicates, 'counts': counts, 'group_counts': group_counts,
            'verified_device_ids': False, 'publisher_split_used': False,
            'leakage_checks': {'group_overlap': 0, 'sha256_overlap': 0, 'pixel_overlap': 0}}


def prepare(root: Path):
    paths = {'raw': root / 'data/manifests/vision_raw_v1.json',
             'review': root / 'data/manifests/vision_review_v1.json', 'config': root / 'config/vision_v1.json'}
    raw, review, config = (read_json(paths[k]) for k in ('raw', 'review', 'config'))
    for s in raw['samples']:
        if sha256(root / s['path']) != s['sha256']:
            raise ValueError(f"raw image changed: {s['sample_id']}")
    result = make_split(raw['samples'], review['samples'], config)
    result['input_hashes'] = {k: sha256(p) for k, p in paths.items()}
    output = root / config['split_manifest']
    if output.exists() and read_json(output) != result:
        raise ValueError('frozen split differs; create a new split version rather than overwriting')
    write_json(output, result)
    return {k: v for k, v in result.items() if k not in ('samples', 'excluded', 'deduplicated')} | {
        'included': len(result['samples']), 'excluded': len(result['excluded']), 'deduplicated': len(result['deduplicated'])}


def verified_split(root: Path):
    split = read_json(root / read_json(root / 'config/vision_v1.json')['split_manifest'])
    paths = {'raw': 'data/manifests/vision_raw_v1.json', 'review': 'data/manifests/vision_review_v1.json', 'config': 'config/vision_v1.json'}
    if any(sha256(root / p) != split['input_hashes'][k] for k, p in paths.items()):
        raise ValueError('split inputs changed; freeze a new version')
    for s in split['samples']:
        if sha256(root / s['path']) != s['sha256']:
            raise ValueError(f"raw image changed: {s['sample_id']}")
    return split
