"""Isolated, hash-checked preparation, training and evaluation for Vertex jobs.

No serving activation or marketplace calls. Cloud libraries are imported only by
the transport boundary; the ML stages also run locally with the Vision lock.
"""
import argparse
from collections import Counter
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

from .preparation import read_json, sha256, write_json

SPLIT = 'docs/evidence/ms3-expansion-20261108-r1/original-split.json'
ORIGINAL_SPLIT = 'data/manifests/vision_split_v2.json'
CONFIG = 'config/resnet18-layer4-gray-v1.json'
INITIAL = 'artifacts/vision/resnet18-head-v2'
BACKBONE = 'data/cache/vision/resnet18-f37072fd.pth'
COUNTS = {'train': 274, 'val': 59, 'test': 58}


def safe_path(root, name):
    path = (root / name).resolve()
    if Path(name).is_absolute() or not path.is_relative_to(root.resolve()):
        raise ValueError('path outside isolated root')
    return path


def run_id(value):
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,47}', value):
        raise ValueError('run ID must be 1-48 lowercase letters, digits or hyphens, starting with a letter')
    return value


def verify_split(root):
    split = read_json(root / SPLIT)
    originals = {s['sample_id']: s for s in read_json(root / ORIGINAL_SPLIT)['samples']}
    rows = split['samples']
    if len({r['sample_id'] for r in rows}) != len(rows) or set(originals) != {r['sample_id'] for r in rows}:
        raise ValueError('frozen sample identity mismatch')
    if dict(Counter(r['split'] for r in rows)) != COUNTS:
        raise ValueError('frozen split counts changed')
    owners = {}
    for row in rows:
        original = originals[row['sample_id']]
        for key in ('split', 'label', 'group_id'):
            if row[key] != original[key]:
                raise ValueError('frozen membership/label/group changed')
        if row['source_sha256'] != original['sha256']:
            raise ValueError('original source identity changed')
        if sha256(safe_path(root, row['source_path'])) != row['source_sha256']:
            raise ValueError('source image changed: ' + row['sample_id'])
        for key in ('group_id', 'source_sha256', 'source_pixel_sha256'):
            identity = (key, row[key])
            if identity in owners and owners[identity] != row['split']:
                raise ValueError('cross-split overlap: ' + key)
            owners[identity] = row['split']
    return split


def prepare(root):
    from PIL import Image, ImageOps
    from .preprocessing import letterbox
    split = verify_split(root)
    config = read_json(root / CONFIG)
    records = []
    for row in split['samples']:
        with Image.open(root / row['source_path']) as image:
            gray = ImageOps.grayscale(ImageOps.exif_transpose(image)).convert('RGB')
            buffer = io.BytesIO()
            gray.save(buffer, format='PNG')
            raw = buffer.getvalue()
            target = safe_path(root, row['path'])
            if not target.is_file() or sha256(target) != row['sha256']:
                raise ValueError('frozen grayscale image missing or changed: ' + row['sample_id'])
            with Image.open(target) as frozen:
                frozen_rgb = frozen.convert('RGB')
                if gray.size != frozen_rgb.size or gray.tobytes() != frozen_rgb.tobytes():
                    raise ValueError('grayscale pixels differ from frozen recipe: ' + row['sample_id'])
            # PNG compression can differ across zlib/platform builds. Preserve
            # frozen bytes; require exact decoded pixels, never a tolerance.
            processed = letterbox(gray, config['preprocessing'])
            output = root / 'data/processed/vertex224' / (row['sample_id'] + '.png')
            output.parent.mkdir(parents=True, exist_ok=True)
            processed.save(output)
        records.append({'sample_id': row['sample_id'], 'split': row['split'],
                        'source_sha256': row['source_sha256'], 'gray_sha256': row['sha256'],
                        'regenerated_png_sha256': hashlib.sha256(raw).hexdigest(),
                        'pixels_identical': True,
                        'encoding_identical': hashlib.sha256(raw).hexdigest() == row['sha256'],
                        'letterbox_sha256': sha256(output)})
    initial = read_json(root / INITIAL / 'manifest.json')
    if sha256(root / BACKBONE) != initial['backbone_sha256'] or sha256(root / INITIAL / 'classifier_head.pt') != initial['head_sha256']:
        raise ValueError('initial model checksum mismatch')
    report = {'counts': COUNTS, 'images': records, 'split_sha256': sha256(root / SPLIT),
              'preprocessing': config['preprocessing'], 'original_split_sha256': sha256(root / ORIGINAL_SPLIT)}
    write_json(root / 'prepare.json', report)
    return report


def train(root, identifier, *, entity, project, mode='online', context=None, threads=4):
    import torch
    from .expansion_training import fit
    from .finetuning import PROTOCOL, trunk_features, load_experiment
    from .model import load_backbone, state_digest
    from .wandb_tracking import run_experiment
    identifier = run_id(identifier)
    if threads not in (1, 4):
        raise ValueError('supported CPU thread settings are 1 and 4')
    split = verify_split(root)
    config = read_json(root / CONFIG)
    # Record the actual optimizer, not the historical generic learning_rate field.
    config.update(model_version=identifier, learning_rate=PROTOCOL['head_learning_rate'],
                  layer4_learning_rate=PROTOCOL['layer4_learning_rate'],
                  optimizer_steps=160, validation_rounds=10, early_stopping=False)
    config_path = 'config/vertex-training.json'
    write_json(root / config_path, config)
    initial = read_json(root / INITIAL / 'manifest.json')
    protocol = {**PROTOCOL, 'optimizer_steps': 160, 'validation_rounds': 10,
                'examples_seen': 5120, 'early_stopping': False, 'torch_threads': threads,
                'class_weight_rule': 'N/(2*class_count) from training only'}

    def trainer(workspace, name, *, on_epoch):
        torch.set_num_threads(threads)
        torch.use_deterministic_algorithms(True)
        torch.manual_seed(42)
        backbone = load_backbone(workspace, initial['backbone_sha256'])
        head = torch.nn.Linear(512, 2)
        head.load_state_dict(torch.load(workspace / INITIAL / 'classifier_head.pt', map_location='cpu', weights_only=True))
        # Test files are hashed by verification, never passed to feature extraction.
        x, y = trunk_features(backbone, workspace, [s for s in split['samples'] if s['split'] == 'train'], config)
        vx, vy = trunk_features(backbone, workspace, [s for s in split['samples'] if s['split'] == 'val'], config)
        history = fit(backbone, head, x, y, vx, vy, config, steps_per_round=16, rounds=10, on_epoch=on_epoch)
        directory = workspace / 'artifacts/vision' / name
        directory.mkdir(parents=True, exist_ok=False)
        torch.save(head.state_dict(), directory / 'classifier_head.pt')
        torch.save(backbone.layer4.state_dict(), directory / 'layer4.pt')
        manifest = {
            'schema_version': 'vision-layer4-experiment-v1', 'runtime_compatible': False,
            'model_version': name, 'architecture': 'resnet18', 'config': config,
            'config_sha256': sha256(workspace / config_path), 'dataset_version': config['dataset_version'],
            'split_sha256': sha256(workspace / SPLIT), 'backbone_weights': 'IMAGENET1K_V1',
            'backbone_sha256': initial['backbone_sha256'], 'backbone_state_sha256': state_digest(backbone),
            'head_sha256': sha256(directory / 'classifier_head.pt'), 'layer4_sha256': sha256(directory / 'layer4.pt'),
            'confidence_threshold': history['selected_threshold'], 'selected_epoch': history['selected_epoch'],
            'score_type': 'softmax_uncalibrated', 'scope': 'image', 'training_experiment': protocol,
        }
        write_json(directory / 'manifest.json', manifest)
        loaded, loaded_head = load_experiment(workspace, directory)
        if state_digest(loaded) != state_digest(backbone) or state_digest(loaded_head) != state_digest(head):
            raise ValueError('checkpoint reload mismatch')
        history['checkpoint_roundtrip_verified'] = True
        write_json(directory / 'training.json', history)

    return run_experiment(root, identifier, entity=entity, project=project, mode=mode,
                          trainer=trainer, split_reader=lambda _: split, config_file=config_path,
                          evaluate_test=False, training_mode='layer4_finetune',
                          experiment_parameters=protocol, execution_context=context)


def evaluate(root, identifier, *, threads=4):
    import torch
    from .finetuning import load_experiment
    from .training import features, metrics
    directory = root / 'artifacts/vision' / run_id(identifier)
    manifest = read_json(directory / 'manifest.json')
    config = manifest['config']
    if sha256(root / SPLIT) != manifest['split_sha256'] or sha256(root / 'config/vertex-training.json') != manifest['config_sha256']:
        raise ValueError('evaluation inputs differ from training')
    if (root / 'locked-test.json').exists():
        raise ValueError('test evaluation already exists')
    lock = {key: manifest[key] for key in ('head_sha256', 'layer4_sha256', 'split_sha256', 'config_sha256', 'selected_epoch', 'confidence_threshold')}
    lock.update(model_run=identifier, checkpoint_fixed_before_test=True, original_test_previously_reported=True)
    write_json(root / 'selection-lock.json', lock)
    if threads not in (1, 4):
        raise ValueError('supported CPU thread settings are 1 and 4')
    torch.set_num_threads(threads)
    backbone, head = load_experiment(root, directory)
    rows = [r for r in verify_split(root)['samples'] if r['split'] == 'test']
    x, y = features(backbone, root, rows, config)
    with torch.inference_mode():
        probabilities = head(x).softmax(1)
    predicted = probabilities.argmax(1).tolist()
    gated = [p if float(v.max()) >= manifest['confidence_threshold'] else -1 for p, v in zip(predicted, probabilities)]
    report = {**lock, 'test': metrics(y.tolist(), predicted), 'test_with_abstention': metrics(y.tolist(), gated),
              'predictions': [{'sample_id': r['sample_id'], 'label': int(label), 'prediction': p, 'gated': g}
                              for r, label, p, g in zip(rows, y.tolist(), predicted, gated)],
              'activation': 'not_activated'}
    write_json(root / 'locked-test.json', report)
    return report


def gs_blob(uri):
    from google.cloud import storage
    if not uri.startswith('gs://') or '/' not in uri[5:]:
        raise ValueError('expected gs://bucket/object')
    bucket, key = uri[5:].split('/', 1)
    return storage.Client().bucket(bucket).blob(key)


def publish(root, prefix):
    """Create-only archive plus completion manifest, published last."""
    # W&B creates convenience symlinks (latest-run/debug.log). Their regular
    # targets are retained; never follow a link into unrelated private files.
    files = sorted(p for p in root.rglob('*') if p.is_file() and not p.is_symlink())
    hashes = {p.relative_to(root).as_posix(): sha256(p) for p in files}
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / 'bundle.tar.gz'
        with tarfile.open(archive, 'w:gz') as tar:
            for path in files:
                if path.is_symlink():
                    raise ValueError('symlinks are not allowed')
                tar.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)
        blob = gs_blob(prefix + '/bundle.tar.gz')
        blob.upload_from_filename(str(archive), if_generation_match=0)
        record = {'archive_uri': prefix + '/bundle.tar.gz', 'archive_sha256': sha256(archive),
                  'files': hashes, 'file_count': len(hashes)}
        raw = json.dumps(record, sort_keys=True).encode()
        gs_blob(prefix + '/manifest.json').upload_from_string(raw, content_type='application/json', if_generation_match=0)
    return {'uri': prefix + '/manifest.json', 'sha256': hashlib.sha256(raw).hexdigest()}


def restore(descriptor, root):
    raw = gs_blob(descriptor['uri']).download_as_bytes()
    if hashlib.sha256(raw).hexdigest() != descriptor['sha256']:
        raise ValueError('bundle manifest checksum mismatch')
    record = json.loads(raw)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / 'bundle.tar.gz'
        gs_blob(record['archive_uri']).download_to_filename(str(path))
        if sha256(path) != record['archive_sha256']:
            raise ValueError('archive checksum mismatch')
        with tarfile.open(path) as tar:
            members = tar.getmembers()
            if len(members) != len(record['files']) or {m.name for m in members} != set(record['files']):
                raise ValueError('archive file inventory mismatch')
            for member in members:
                if not member.isfile():
                    raise ValueError('non-file archive member')
                destination = safe_path(root, member.name)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as source, destination.open('xb') as out:
                    shutil.copyfileobj(source, out)
                if sha256(destination) != record['files'][member.name]:
                    raise ValueError('file checksum mismatch: ' + member.name)
    return record


def secret_login(config):
    from google.cloud import secretmanager
    response = secretmanager.SecretManagerServiceClient().access_secret_version(name=config['wandb_secret'])
    os.environ['WANDB_API_KEY'] = response.payload.data.decode().strip()
    os.environ['WANDB_BASE_URL'] = config['wandb_base_url']


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('stage', choices=['prepare', 'train', 'evaluate'])
    parser.add_argument('--input')
    parser.add_argument('--output')
    parser.add_argument('--local-root', type=Path)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--prefix')
    args = parser.parse_args()
    identifier = run_id(args.run_id)
    if args.local_root:
        root = args.local_root
        if args.stage == 'prepare':
            prepare(root)
        elif args.stage == 'train':
            config = read_json(root / 'config/vertex.json')
            train(root, identifier, entity=config['wandb_entity'], project=config['wandb_project'],
                  context=read_json(root / 'train-context.json'))
        else:
            evaluate(root, identifier)
        return
    descriptor = json.loads(args.input) if args.stage == 'prepare' else read_json(Path(args.input))
    config = read_json(Path('/app/config/vertex.json'))
    context = {**read_json(Path('/app/build-provenance.json')), 'execution': 'vertex_custom_job',
               'run_id': identifier, 'stage': args.stage, 'input': descriptor,
               'cloud_job_resource': os.getenv('CLOUD_ML_JOB_ID'), 'project': config['project'], 'region': config['region']}
    print(json.dumps({'severity': 'INFO', 'message': 'stage.started', **context}), flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / 'workspace'
        root.mkdir()
        try:
            restore(descriptor, root)
            # Source files come from the pinned training image, not the input data.
            for relative in ('services/vision/src', 'services/vision/pyproject.toml', 'services/vision/uv.lock'):
                source, dest = Path('/app') / relative, root / relative
                if source.is_dir():
                    shutil.copytree(source, dest, dirs_exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, dest)
            write_json(root / (args.stage + '-context.json'), context)
            if args.stage == 'train':
                secret_login(config)
            subprocess.run(['/app/services/vision/.venv/bin/python', '-m',
                            'inspectbeforebuy_vision.vertex_workflow', args.stage,
                            '--local-root', str(root), '--run-id', identifier], check=True)
            output = publish(root, args.prefix + '/' + identifier + '/' + args.stage)
            write_json(Path(args.output), output)
            print(json.dumps({'severity': 'INFO', 'message': 'stage.completed', 'stage': args.stage,
                              'run_id': identifier, 'output': output}), flush=True)
        except BaseException as error:
            print(json.dumps({'severity': 'ERROR', 'message': 'stage.failed', 'stage': args.stage,
                              'run_id': identifier, 'error_type': type(error).__name__}), flush=True)
            # Recoverable W&B files and partial weights stay in the private bucket.
            try:
                write_json(root / 'failure.json', {'stage': args.stage, 'error_type': type(error).__name__})
                publish(root, args.prefix + '/' + identifier + '/failed-' + args.stage)
            except Exception:
                print('{"severity":"ERROR","message":"failure_backup.failed"}', flush=True)
            raise SystemExit(1) from None


if __name__ == '__main__':
    main()
