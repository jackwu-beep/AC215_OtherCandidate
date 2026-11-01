"""Verified original regression assets have stable local paths.

An explicit override is tested as supplied: a missing file or a changed digest
must fail, rather than silently skipping the regression.
"""
import hashlib
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PHOTO4_SHA256 = '026844a0880acfb7f72655658072f87b7e4a5426415c3e23a0d062c3bda45e09'
PHOTO4_DEFAULT = ROOT / 'data/raw/regression/photo4-original.image'


def photo4_path():
    return Path(os.environ['IBB_PHOTO4_PATH']).expanduser() if os.getenv('IBB_PHOTO4_PATH') else PHOTO4_DEFAULT


def photo4_enabled():
    return bool(os.getenv('IBB_PHOTO4_PATH')) or PHOTO4_DEFAULT.exists()


def read_photo4(path=None):
    path = Path(path) if path is not None else photo4_path()
    if not path.is_file():
        raise FileNotFoundError('Original photo 4 is unavailable. Restore its unchanged bytes with '
                                'python scripts/original_photo4.py install /path/to/original-image')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != PHOTO4_SHA256:
        raise ValueError('Photo 4 bytes do not match the recorded original SHA256; do not use a substitute image')
    return raw
