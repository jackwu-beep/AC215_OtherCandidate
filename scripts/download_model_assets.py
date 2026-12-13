"""Fetch hash-locked model files in a Docker layer independent of serving code."""
import argparse
import hashlib
import json
from pathlib import Path
import urllib.parse
import urllib.request


def child(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('model path is outside its root')
    return path


def download(url, path, expected):
    if not url.startswith('https://'):
        raise ValueError('model download requires HTTPS')
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == expected:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.download')
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(url, timeout=120) as response, temporary.open('wb') as output:
            for block in iter(lambda: response.read(1024 * 1024), b''):
                digest.update(block)
                output.write(block)
        if digest.hexdigest() != expected:
            raise ValueError('downloaded model hash differs from its lock')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def install(kind, root):
    root = Path(root)
    if kind == 'vision':
        lock = json.loads((root / 'data/manifests/vision_backbone_v1.json').read_text())
        download(lock['url'], child(root, lock['path']), lock['sha256'])
    else:
        lock = json.loads((root / 'data/manifests/rag_models_v1.json').read_text())
        for entry in lock.values():
            snapshot = child(root, entry['snapshot_path'])
            for name, digest in entry['files'].items():
                url = 'https://huggingface.co/' + entry['model_id'] + '/resolve/' + entry['revision'] + '/' + urllib.parse.quote(name)
                download(url, child(snapshot, name), digest)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=('vision', 'rag'))
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    install(args.kind, args.root)
