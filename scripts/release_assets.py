"""Freeze ML assets with the existing locked Vision environment; no network access."""
import argparse
import shutil
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'services/vision/src')]

from scripts.versioning_common import digest, read, write


def build(root, output):
    import torch
    from PIL import Image
    from torchvision.transforms.functional import normalize, pil_to_tensor
    from inspectbeforebuy_vision.preparation import verified_split
    from inspectbeforebuy_vision.preprocessing import decode_image, letterbox, transform

    split = verified_split(root)
    config = read(root / 'config/vision_v1.json')
    counts = dict(Counter(s['split'] for s in split['samples']))
    if counts != {'train': 274, 'val': 59, 'test': 58}:
        raise ValueError('MS2 baseline split changed; publish a separately reviewed release format')

    def copy(relative, expected=None):
        source = root / relative
        if expected and digest(source) != expected:
            raise ValueError('source hash mismatch: ' + relative)
        dest = output / 'workspace' / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)

    # Save every original, not only retained examples.
    raw = read(root / 'data/manifests/vision_raw_v1.json')
    for sample in raw['samples']:
        copy(sample['path'], sample['sha256'])
    source = read(root / 'data/manifests/vision_source_v1.json')
    archive = root / 'data/raw/screen_crack_v1.zip'
    copy(archive.relative_to(root).as_posix(), source['sha256'])
    # The archive manifest schema is independently checked by the existing data auditor.
    write(output / 'archive_provenance.json', source)
    for folder in ('data/manifests', 'config'):
        for p in sorted((root / folder).glob('*.json')):
            copy(p.relative_to(root).as_posix())
    corpus = read(root / 'data/manifests/iphone_guidance_v2.json')
    for p in sorted((root / 'data/corpus/raw/iphone_guidance_v2').iterdir()):
        if p.is_file(): copy(p.relative_to(root).as_posix())
    for doc in corpus['documents']:
        if digest(root / doc['raw_path']) != doc['sha256']:
            raise ValueError('raw guidance hash mismatch')
    copy(corpus['sections_path'], corpus['sections_sha256'])
    index = read(root / 'data/manifests/rag_index_v2.json')
    for kind in ('chunks', 'vectors'):
        copy(index[kind + '_path'], index[kind + '_sha256'])
    locks = read(root / 'data/manifests/rag_models_v1.json')
    for spec in locks.values():
        for name, sha in spec['files'].items():
            copy(spec['snapshot_path'] + '/' + name, sha)
    backbone = read(root / 'data/manifests/vision_backbone_v1.json')
    copy(backbone['path'], backbone['sha256'])
    comparison = read(root / 'artifacts/vision/comparison-v1/comparison.json')
    mobile = read(root / 'artifacts/vision/mobilenetv3-small-head-v1/manifest.json')
    copy(mobile['backbone_path'], mobile['backbone_sha256'])
    for p in sorted((root / 'artifacts/vision').rglob('*')):
        if p.is_file() and p.name != '.gitkeep': copy(p.relative_to(root).as_posix())

    cleaned = []
    for sample in split['samples']:
        original = root / sample['path']
        target = output / 'cleaned/originals' / (sample['sample_id'] + original.suffix.lower())
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, target)
        image = decode_image(original.read_bytes(), max_bytes=20 * 1024 * 1024)
        processed = output / 'cleaned/processed' / (sample['sample_id'] + '.png')
        processed.parent.mkdir(parents=True, exist_ok=True)
        letterbox(image, config['preprocessing']).save(processed)
        with Image.open(processed) as saved:
            tensor = normalize(pil_to_tensor(saved).to(torch.float32).div(255),
                               config['preprocessing']['mean'], config['preprocessing']['std'])
        if not torch.equal(tensor, transform(image, config['preprocessing'])):
            raise ValueError('materialized preprocessing changed model input')
        cleaned.append({**sample, 'original_path': target.relative_to(output).as_posix(),
                        'processed_path': processed.relative_to(output).as_posix(),
                        'processed_sha256': digest(processed),
                        'preprocessing_version': config['preprocessing']['version']})
    write(output / 'cleaned/index.json', {'samples': cleaned, 'counts': counts,
                                        'tensor_equivalence_verified': True})
    write(output / 'asset_summary.json', {'raw_images': len(raw['samples']), 'cleaned_images': len(cleaned),
          'splits': counts, 'rag_chunks': index['chunks'], 'index_hash': index['index_hash'],
          'comparison_version': comparison['comparison_version']})


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    build(ROOT, args.output)
