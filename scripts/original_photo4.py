"""Restore/check the exact historical OCR regression input, without network calls."""
import argparse
import hashlib
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from test.original_fixtures import PHOTO4_DEFAULT, PHOTO4_SHA256, photo4_path, read_photo4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['install', 'check'])
    parser.add_argument('source', nargs='?', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'install':
            if args.source is None:
                parser.error('install requires the original image path')
            raw = args.source.read_bytes()
            if hashlib.sha256(raw).hexdigest() != PHOTO4_SHA256:
                raise ValueError('Source does not match the recorded original SHA256; no fixture was written')
            PHOTO4_DEFAULT.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=PHOTO4_DEFAULT.parent, delete=False) as output:
                temporary = Path(output.name)
            try:
                with temporary.open('wb') as output:
                    output.write(raw)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, PHOTO4_DEFAULT)
            finally:
                temporary.unlink(missing_ok=True)
            print('Original photo 4 restored at its stable local path; regression will run automatically.')
        else:
            read_photo4()
            print('Original photo 4: exact SHA256 verified. Path:', photo4_path())
        return 0
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
