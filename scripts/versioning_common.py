"""Small, dependency-free integrity primitives shared by release and recovery tools."""
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path


def identifier(value):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", value):
        raise ValueError("IDs must contain only letters, digits, underscores and hyphens")
    return value


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')


def inside(root, relative):
    path = Path(relative)
    if path.is_absolute() or '..' in path.parts or not path.parts:
        raise ValueError('unsafe artifact path')
    target = Path(root) / path
    # Symlinks are not portable release inputs and can escape the bundle.
    cursor = Path(root)
    for part in path.parts:
        cursor = cursor / part
        if cursor.is_symlink(): raise ValueError('symlink artifact is forbidden')
    if not target.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError('artifact escapes bundle')
    return target


def inventory(root):
    result = {}
    for path in sorted(Path(root).rglob('*')):
        relative = path.relative_to(root).as_posix()
        inside(root, relative)
        if path.is_file() and relative != 'manifest.json':
            result[relative] = {'sha256': digest(path), 'bytes': path.stat().st_size}
    return result


def seal(root, metadata):
    write(Path(root) / 'manifest.json', {**metadata, 'files': inventory(root)})


def verify(root, schema=None):
    manifest = read(Path(root) / 'manifest.json')
    if schema and manifest['schema_version'] != schema:
        raise ValueError('unsupported manifest schema')
    for relative in manifest['files']:
        inside(root, relative)
    if inventory(root) != manifest['files']:
        raise ValueError('artifact inventory/hash mismatch (missing, extra or changed file)')
    return manifest
