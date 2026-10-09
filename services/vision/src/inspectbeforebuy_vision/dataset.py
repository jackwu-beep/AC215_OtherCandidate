import hashlib
import json
import shutil
import ssl
import stat
import sys
import tempfile
import urllib.request
import zipfile
import zlib
from pathlib import Path, PurePosixPath


def hashes(path: Path) -> dict:
    sha256, md5 = hashlib.sha256(), hashlib.md5()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            sha256.update(block)
            md5.update(block)
    return {'sha256': sha256.hexdigest(), 'md5': md5.hexdigest()}


def verify_archive(path: Path, source: dict) -> None:
    if path.is_symlink() or path.stat().st_size != source['size_bytes']:
        raise ValueError('archive size or file type does not match the pinned source')
    observed = hashes(path)
    if any(observed[k] != source[k] for k in ('sha256', 'md5')):
        raise ValueError('archive checksum does not match the pinned source')


def download(path: Path, source: dict) -> None:
    if path.exists():
        verify_archive(path, source)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    context = ssl.create_default_context()
    if sys.platform == 'darwin' and ssl.get_default_verify_paths().cafile is None:
        context = ssl.create_default_context(cafile='/etc/ssl/cert.pem')
    request = urllib.request.Request(source['download_url'], headers={'User-Agent': 'InspectBeforeBuy/0.1'})
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.part', delete=False) as temporary:
            pending = Path(temporary.name)
            with urllib.request.urlopen(request, timeout=60, context=context) as response:
                total = 0
                for block in iter(lambda: response.read(1024 * 1024), b''):
                    total += len(block)
                    if total > source['size_bytes']:
                        raise ValueError('download exceeds the pinned archive size')
                    temporary.write(block)
        verify_archive(pending, source)
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def safe_members(archive: zipfile.ZipFile) -> list:
    files, seen = [], set()
    for entry in archive.infolist():
        path = PurePosixPath(entry.filename)
        mode = entry.external_attr >> 16
        if (path.is_absolute() or '..' in path.parts or '\\' in entry.filename
                or any(':' in part for part in path.parts) or '\x00' in entry.orig_filename
                or stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)
                or entry.flag_bits & 1):
            raise ValueError(f'unsafe archive member: {entry.filename}')
        if not entry.is_dir():
            if not path.parts or path.as_posix() in seen:
                raise ValueError(f'duplicate or empty archive member: {entry.filename}')
            seen.add(path.as_posix())
            files.append(entry)
    if not files:
        raise ValueError('archive contains no files')
    return files


def verify_extracted(directory: Path, files: list) -> None:
    expected = {entry.filename for entry in files}
    actual = set()
    for path in directory.rglob('*'):
        if path.is_symlink():
            raise ValueError(f'symlink in installed dataset: {path.name}')
        if path.is_file():
            actual.add(path.relative_to(directory).as_posix())
    if actual != expected:
        raise ValueError('installed files differ from the archive inventory')
    for entry in files:
        path = directory / entry.filename
        if path.stat().st_size != entry.file_size:
            raise ValueError(f'installed file size mismatch: {entry.filename}')
        crc = 0
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                crc = zlib.crc32(block, crc)
        if crc != entry.CRC:
            raise ValueError(f'installed file checksum mismatch: {entry.filename}')


def install(root: Path, source: dict) -> dict:
    raw = root / 'data/raw'
    raw.mkdir(parents=True, exist_ok=True)
    package = raw / f"{source['dataset_version']}.zip"
    destination = raw / source['dataset_version']
    if destination.is_symlink():
        raise ValueError('dataset destination must not be a symlink')
    download(package, source)
    with zipfile.ZipFile(package) as archive:
        files = safe_members(archive)
        expanded_size = sum(entry.file_size for entry in files)
        cached = destination.exists()
        if cached:
            verify_extracted(destination, files)
        else:
            if shutil.disk_usage(raw).free < expanded_size + 512 * 1024 * 1024:
                raise ValueError('insufficient disk space for extraction and a 512 MiB reserve')
            with tempfile.TemporaryDirectory(dir=raw, prefix='.unpack-') as temporary:
                staging = Path(temporary) / 'dataset'
                staging.mkdir()
                for entry in files:
                    target = staging / entry.filename
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(entry) as src, target.open('wb') as dst:
                        shutil.copyfileobj(src, dst)
                verify_extracted(staging, files)
                staging.rename(destination)
    return {'status': 'passed', 'dataset_version': source['dataset_version'],
            'archive_sha256': source['sha256'], 'files': len(files),
            'expanded_bytes': expanded_size, 'cached': cached,
            'directory': destination.relative_to(root).as_posix()}
