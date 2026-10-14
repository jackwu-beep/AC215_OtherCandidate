import os
import json
from pathlib import Path

from .corpus import sha256, write_json

MODEL_SPECS = {
    'embedding': {'model_id': 'sentence-transformers/all-MiniLM-L6-v2',
                  'revision': '1110a243fdf4706b3f48f1d95db1a4f5529b4d41'},
    'reranker': {'model_id': 'cross-encoder/ms-marco-MiniLM-L6-v2',
                 'revision': '233902d25c440f23af6f7d6e94d2946bac0bee0a'},
}


def bootstrap(root: Path) -> dict:
    lock_path = root / 'data/manifests/rag_models_v1.json'
    if lock_path.exists():
        previous = json.loads(lock_path.read_text())
        if set(previous) != set(MODEL_SPECS):
            raise ValueError('model lock must include embedding and reranker')
        for role, entry in previous.items():
            if any(entry[key] != value for key, value in MODEL_SPECS[role].items()):
                raise ValueError('model specifications changed; use a new model lock version')
            snapshot = root / entry['snapshot_path']
            for name, expected in entry['files'].items():
                if (snapshot / name).exists() and sha256(snapshot / name) != expected:
                    raise ValueError(f'cached model hash mismatch: {name}')
        if all((root / entry['snapshot_path'] / name).is_file()
               for entry in previous.values() for name in entry['files']):
            return previous
    os.environ.setdefault('HF_HUB_DISABLE_TELEMETRY', '1')
    os.environ.setdefault('HF_HUB_DISABLE_XET', '1')
    from huggingface_hub import snapshot_download
    lock = {}
    for role, spec in MODEL_SPECS.items():
        snapshot = Path(snapshot_download(**{'repo_id': spec['model_id'], 'revision': spec['revision']},
            cache_dir=root / 'data/cache/huggingface',
            allow_patterns=['*.json', 'model.safetensors', 'vocab.txt', '1_Pooling/config.json']))
        required = ['config.json', 'model.safetensors', 'tokenizer.json', 'tokenizer_config.json', 'vocab.txt']
        if role == 'embedding':
            required += ['modules.json', '1_Pooling/config.json', 'sentence_bert_config.json']
        if any(not (snapshot / name).is_file() for name in required):
            raise ValueError(f'{role}: incomplete model snapshot')
        files = {p.relative_to(snapshot).as_posix(): sha256(p) for p in sorted(snapshot.rglob('*')) if p.is_file()}
        lock[role] = {**spec, 'license': 'Apache-2.0', 'snapshot_path': snapshot.relative_to(root).as_posix(),
                      'files': files}
    if lock_path.exists() and previous != lock:
        raise ValueError('downloaded model files differ from the frozen model lock')
    write_json(root / 'data/manifests/rag_models_v1.json', lock)
    return lock


def verified_snapshot(root: Path, entry: dict) -> Path:
    snapshot = root / entry['snapshot_path']
    for name, expected in entry['files'].items():
        if not (snapshot / name).is_file() or sha256(snapshot / name) != expected:
            raise ValueError(f'model file missing or changed: {entry["model_id"]}/{name}')
    return snapshot
