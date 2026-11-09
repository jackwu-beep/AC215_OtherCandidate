"""Read back a completed W&B run and verify its metrics and uploaded weights."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def verify(receipt_path, output):
    import wandb
    receipt = json.loads(receipt_path.read_text())
    if receipt['status'] != 'FINISHED':
        raise ValueError('local training did not finish')
    run_path = f"{receipt['entity']}/{receipt['project']}/{receipt['wandb_run_id']}"
    api = wandb.Api(timeout=30)
    remote = api.run(run_path)
    if remote.state != 'finished':
        raise ValueError(f'remote run is not finished: {remote.state}')
    expected = {
        'selected_epoch': receipt['selected_epoch'],
        'selected_threshold': receipt['selected_threshold'],
        'selected_validation/macro_f1': receipt['validation']['macro_f1'],
    }
    if receipt.get('test') is not None:
        expected.update({'test/accuracy': receipt['test']['accuracy'],
                         'test/macro_f1': receipt['test']['macro_f1']})
    else:
        if any(key.startswith('test/') for key in remote.summary.keys()):
            raise ValueError('validation-only experiment unexpectedly logged test metrics')
        if remote.summary.get('test_evaluated') is not False:
            raise ValueError('validation-only evaluation scope not recorded remotely')
    for key, value in expected.items():
        actual = remote.summary.get(key)
        if actual is None or not math.isclose(float(actual), value, rel_tol=1e-7, abs_tol=1e-9):
            raise ValueError(f'remote metric mismatch: {key}')
    if remote.config['split_sha256'] != receipt['split_sha256']:
        raise ValueError('remote split does not match training')
    if remote.summary.get('test_used_in_training_or_selection') is not False:
        raise ValueError('test/selection isolation not recorded')
    history = list(remote.scan_history(keys=['epoch', 'train/loss', 'validation/macro_f1'], use_cache=False))
    epochs = sorted(int(row['epoch']) for row in history)
    if epochs != list(range(1, receipt['epoch_count'] + 1)):
        raise ValueError(f'remote epoch history incomplete: received epochs {epochs}')
    models = [a for a in remote.logged_artifacts() if a.type == 'vision-model']
    if len(models) != 1 or models[0].metadata.get('head_sha256') != receipt['head_sha256']:
        raise ValueError('uploaded model provenance does not match training')
    artifact = models[0]
    temporary_root = ROOT / 'test/output/wandb-verification'
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=temporary_root) as tmp:
        checkpoint = Path(artifact.get_entry('model/classifier_head.pt').download(root=tmp))
        if hashlib.sha256(checkpoint.read_bytes()).hexdigest() != receipt['head_sha256']:
            raise ValueError('downloaded checkpoint checksum mismatch')
        if receipt.get('layer4_sha256'):
            if artifact.metadata.get('layer4_sha256') != receipt['layer4_sha256']:
                raise ValueError('uploaded layer4 provenance mismatch')
            block = Path(artifact.get_entry('model/layer4.pt').download(root=tmp))
            if hashlib.sha256(block.read_bytes()).hexdigest() != receipt['layer4_sha256']:
                raise ValueError('downloaded layer4 checksum mismatch')
    result = {
        'verified_at': datetime.now(timezone.utc).isoformat(), 'verified': True,
        'run_path': run_path, 'run_url': remote.url, 'remote_state': remote.state,
        'epoch_count': len(history), 'metrics': expected,
        'model_artifact': {'name': artifact.name, 'digest': artifact.digest,
                           'head_sha256': receipt['head_sha256'], 'download_verified': True},
        'split_sha256': receipt['split_sha256'], 'source_hashes': receipt['source_hashes'],
        'training_mode': receipt['mode'],
        'upload_method': 'wandb sync' if receipt['mode'] == 'offline' else 'online SDK',
        'scope': receipt['scope'], 'test_evaluated': receipt.get('test') is not None,
    }
    if receipt.get('layer4_sha256'):
        result['model_artifact']['layer4_sha256'] = receipt['layer4_sha256']
        result['model_artifact']['layer4_download_verified'] = True
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + '\n')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(verify(args.receipt, args.output), indent=2))
