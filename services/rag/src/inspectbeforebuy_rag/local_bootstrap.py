import json
import os
from pathlib import Path
import shutil
import time

import httpx
from qdrant_client.http.exceptions import ApiException

from .retrieval import Retrieval


def initialize(root=Path('/workspace'), seed=Path('/opt/ibb-rag')):
    for folder in ('config', 'data/manifests', 'data/processed'):
        source = seed / folder
        for path in source.rglob('*'):
            if path.is_file() and path.name != 'rag_index_v2.json':
                target = root / path.relative_to(seed)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
    cache = root / 'data/cache'
    if not cache.exists():
        cache.symlink_to(seed / 'data/cache', target_is_directory=True)
    deadline = time.monotonic() + 120
    url = os.environ.get('QDRANT_URL', 'http://qdrant:6333')
    with httpx.Client(timeout=2, trust_env=False) as client:
        while True:
            try:
                client.get(url + '/readyz').raise_for_status()
                break
            except httpx.HTTPError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.5)
    engine = Retrieval(root)
    try:
        try:
            result = {**engine.verify(), 'reused': True}
        except (OSError, ValueError, ApiException):
            engine.index()
            result = {**engine.verify(), 'reused': False}
        (root / 'bootstrap.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps(result))
    finally:
        engine.close()


if __name__ == '__main__':
    initialize()
