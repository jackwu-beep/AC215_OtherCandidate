"""Opt-in W&B tracking. Serving does not import or require the W&B SDK."""
from collections import Counter
from datetime import datetime, timezone
import importlib.metadata
import math
import os
from pathlib import Path
import re
import subprocess

from .preparation import read_json, sha256, verified_split, write_json


def scalar_metrics(value, prefix):
    """Log finite numeric leaves; keep matrices and other structures as artifacts."""
    result = {}
    for key, item in value.items():
        name = f'{prefix}/{key}'
        if isinstance(item, dict):
            result.update(scalar_metrics(item, name))
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            if not math.isfinite(item):
                raise ValueError(f'nonfinite tracking metric: {name}')
            result[name] = float(item)
    return result


def git_state(root):
    try:
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root,
                                           stderr=subprocess.DEVNULL, text=True).strip()
        dirty = bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=root,
                                            stderr=subprocess.DEVNULL, text=True))
        return {'revision': revision, 'dirty': dirty}
    except (OSError, subprocess.CalledProcessError):
        return {'revision': None, 'dirty': None}


def environment_versions():
    return dict(sorted((dist.metadata['Name'], dist.version)
                       for dist in importlib.metadata.distributions() if dist.metadata['Name']))


def run_experiment(root, run_id, *, entity=None, project='inspectbeforebuy-ms3', mode='online',
                   tracking_root=None, sdk=None, trainer=None, evaluator=None,
                   split_reader=verified_split, evaluate_test=True, experiment_parameters=None,
                   training_mode='frozen_backbone', config_file='config/vision_v1.json', execution_context=None):
    """One real train/evaluate workflow in one W&B run, with an immutable local receipt.

    Offline runs are explicitly labelled and are not evidence of a cloud upload.
    Injectable boundaries are for unit tests, not substitute training evidence.
    """
    root = Path(root).resolve()
    if training_mode not in ('frozen_backbone', 'layer4_finetune'):
        raise ValueError('unsupported training mode')
    if training_mode == 'layer4_finetune' and (evaluate_test or trainer is None):
        raise ValueError('layer4 experiments require their own trainer and validation-only evaluation')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', run_id):
        raise ValueError('run ID must contain 1-64 letters, digits, underscores or hyphens')
    if mode not in ('online', 'offline'):
        raise ValueError('tracking mode must be online or offline')
    entity = entity or os.getenv('WANDB_ENTITY')
    if not entity or not entity.strip() or '/' in entity:
        raise ValueError('set --entity to your W&B workspace/team name (not an API key)')
    if not project.strip() or '/' in project:
        raise ValueError('project must be a W&B project name, not a URL')
    model_dir = root / 'artifacts/vision' / run_id
    if model_dir.exists():
        raise ValueError('run already exists; choose a new run ID')
    tracking_root = Path(tracking_root or root / 'test/output/experiment-tracking').resolve()
    receipt_path = tracking_root / 'reports' / f'{run_id}.json'
    if receipt_path.exists():
        raise ValueError('run ID already has a tracking receipt; choose a new run ID')
    split = split_reader(root)
    config_path = (root / config_file).resolve()
    if not config_path.is_relative_to(root):
        raise ValueError('tracked configuration must be inside the repository')
    config = read_json(config_path)
    pointer = root / 'artifacts/vision/current.json'
    original_pointer = pointer.read_bytes() if pointer.exists() else None
    tracking_root.mkdir(parents=True, exist_ok=True)
    if sdk is None:
        try:
            import wandb as sdk
        except ImportError as error:
            raise RuntimeError('W&B SDK missing. Use make vision-track or install wandb in the training environment.') from error
    provenance = git_state(root)
    if execution_context:
        provenance = execution_context['git']
    source_paths = [
        'services/vision/src/inspectbeforebuy_vision/training.py',
        'services/vision/src/inspectbeforebuy_vision/wandb_tracking.py',
        'services/vision/src/inspectbeforebuy_vision/preprocessing.py',
        'scripts/track_vision_experiment.py', 'services/vision/pyproject.toml',
        'services/vision/uv.lock',
        'services/vision/src/inspectbeforebuy_vision/augmentation.py',
        'scripts/compare_vision_augmentation.py',
        'services/vision/src/inspectbeforebuy_vision/finetuning.py',
        'services/vision/src/inspectbeforebuy_vision/model.py',
        'scripts/compare_vision_finetuning.py',
        'services/vision/src/inspectbeforebuy_vision/expansion_training.py',
        'scripts/compare_vision_expansion.py',
        'services/vision/src/inspectbeforebuy_vision/vertex_workflow.py',
    ]
    source_hashes = {name: sha256(root / name) for name in source_paths if (root / name).is_file()}
    params = {
        **config, 'model_version': run_id, 'architecture': 'resnet18',
        'backbone_frozen': training_mode == 'frozen_backbone', 'trainable_head': '512_to_2_linear',
        'training_mode': training_mode,
        'dataset_version': config.get('dataset_version') or read_json(root / 'data/manifests/vision_raw_v1.json')['dataset_version'],
        'sample_counts': dict(Counter(sample['split'] for sample in split['samples'])),
        'split_sha256': sha256(root / config['split_manifest']),
        'config_sha256': sha256(config_path), 'git_revision': provenance['revision'],
        'git_dirty': provenance['dirty'], 'selection_data': 'validation_only',
        'evaluation_scope': 'held_out_test' if evaluate_test else 'validation_only',
        'experiment': experiment_parameters or {},
        'execution_context': execution_context,
    }
    if experiment_parameters and 'head_learning_rate' in experiment_parameters:
        params['learning_rate'] = experiment_parameters['head_learning_rate']
        params['layer4_learning_rate'] = experiment_parameters['layer4_learning_rate']
    run = sdk.init(entity=entity, project=project, id=run_id, name=run_id,
                   job_type='vision-train-evaluate', resume='never', mode=mode,
                   dir=str(tracking_root), config=params, save_code=False,
                   settings=sdk.Settings(disable_git=True))
    receipt = {
        'run_id': run_id, 'wandb_run_id': run.id, 'wandb_url': run.url if mode == 'online' else None,
        'entity': entity, 'project': project, 'mode': mode, 'status': 'RUNNING',
        'started_at': datetime.now(timezone.utc).isoformat(),
        'scope': ('local CPU training and held-out evaluation; not serverless training' if evaluate_test
                  else 'local CPU training and validation-only selection; test not evaluated'),
        'git': provenance, 'source_hashes': source_hashes,
        'split_sha256': params['split_sha256'], 'config_sha256': params['config_sha256'],
        'epoch_count': 0, 'activation': 'not_activated', 'online_sync_finished': False,
        'training_mode': training_mode,
    }
    if execution_context:
        platform = 'Cloud Run Jobs' if execution_context.get('execution') == 'cloud_run_job' else 'Vertex CustomJob'
        receipt['scope'] = platform + ' CPU training; validation-only selection; test not evaluated'
        receipt['execution_context'] = execution_context

    def on_epoch(row):
        values = {'epoch': row['epoch'], 'train/loss': row['train_loss'],
                  **scalar_metrics(row['val'], 'validation')}
        if 'optimizer_steps' in row:
            values.update({'train/optimizer_steps': row['optimizer_steps'],
                           'train/examples_seen': row['examples_seen']})
        if 'val_loss' in row:
            values['validation/loss'] = row['val_loss']
        run.log(values)
        receipt['epoch_count'] += 1

    try:
        write_json(receipt_path, receipt)
        run.define_metric('epoch')
        run.define_metric('train/*', step_metric='epoch')
        run.define_metric('validation/*', step_metric='epoch')
        if trainer is None or (evaluate_test and evaluator is None):
            from .training import train, evaluate
            trainer, evaluator = trainer or train, evaluator or evaluate
        trainer(root, run_id, on_epoch=on_epoch)
        training = read_json(model_dir / 'training.json')
        manifest = read_json(model_dir / 'manifest.json')
        if (training['test_used_in_training_or_selection'] or not training['head_changed']
                or not receipt['epoch_count']):
            raise ValueError('tracked training provenance check failed')
        if training_mode == 'frozen_backbone' and not training['backbone_unchanged']:
            raise ValueError('tracked training provenance check failed')
        if training_mode == 'layer4_finetune' and not all(training.get(key) is True for key in
                ('frozen_trunk_unchanged', 'batchnorm_unchanged', 'layer4_changed',
                 'only_declared_parameters_trainable', 'checkpoint_roundtrip_verified')):
            raise ValueError('layer4 integrity checks did not pass')
        run.summary.update({
            'selected_epoch': training['selected_epoch'],
            'selected_threshold': training['selected_threshold'],
            'test_used_in_training_or_selection': False,
            **scalar_metrics(training['selected_validation_metrics'], 'selected_validation'),
        })
        for name in ('frozen_trunk_unchanged', 'batchnorm_unchanged', 'layer4_changed',
                     'checkpoint_roundtrip_verified', 'only_declared_parameters_trainable'):
            if name in training:
                run.summary['integrity/' + name] = training[name]
        if evaluate_test:
            evaluation = evaluator(root, model_dir)
            test_metrics = {**scalar_metrics(evaluation['test'], 'test'),
                            **scalar_metrics(evaluation['test_with_abstention'], 'test_with_abstention'),
                            **scalar_metrics(evaluation['majority_baseline'], 'majority_baseline')}
            run.log(test_metrics)
            run.summary.update(test_metrics)
        else:
            evaluation = {'evaluation_scope': 'validation_only', 'test_evaluated': False,
                          'validation': training['selected_validation_metrics']}
            write_json(model_dir / 'evaluation.json', evaluation)
        run.summary.update({'test_evaluated': evaluate_test})
        if (pointer.read_bytes() if pointer.exists() else None) != original_pointer:
            raise ValueError('tracked training unexpectedly changed the active model')
        versions = environment_versions()
        write_json(model_dir / 'environment.json', versions)
        write_json(model_dir / 'source_provenance.json', {'git': provenance, 'sha256': source_hashes})
        artifact_metadata = {
            'head_sha256': manifest['head_sha256'], 'split_sha256': params['split_sha256'],
            'selection_data': 'validation_only', 'activation': 'not_activated',
        }
        if training_mode == 'layer4_finetune':
            artifact_metadata['layer4_sha256'] = manifest['layer4_sha256']
        artifact = sdk.Artifact(run_id, type='vision-model', metadata=artifact_metadata)
        # Allowlisted files only: never .env, credentials, original photos or caches.
        for name in ('training.json', 'manifest.json', 'evaluation.json', 'classifier_head.pt',
                     'environment.json', 'source_provenance.json'):
            artifact.add_file(str(model_dir / name), name='model/' + name)
        if training_mode == 'layer4_finetune':
            artifact.add_file(str(model_dir / 'layer4.pt'), name='model/layer4.pt')
            receipt['layer4_sha256'] = manifest['layer4_sha256']
        data_files = [config_path.relative_to(root).as_posix(), 'data/manifests/vision_source_v1.json',
                      'data/manifests/vision_raw_v1.json', 'data/manifests/vision_review_v1.json',
                      config['split_manifest'], 'data/manifests/vision_backbone_v1.json']
        if config.get('dataset_files_are_grayscale_rgb'):
            data_files += ['data/manifests/vision_white_review_v1.json',
                           'data/manifests/vision_cracked_screen_review_v1.json',
                           'data/manifests/vision_split_expanded_v2.json',
                           'docs/vision_dataset_expansion.md']
        for name in data_files + source_paths:
            if (root / name).is_file():
                artifact.add_file(str(root / name), name='reproduction/' + name)
        for name in ('confusion_matrix.png', 'predictions.json', 'errors.json'):
            path = root / 'test/output/vision' / run_id / name
            if path.is_file():
                artifact.add_file(str(path), name='evaluation/' + name)
        receipt.update(
            status='FINISHED', finished_at=datetime.now(timezone.utc).isoformat(),
            wandb_version=versions.get('wandb', 'unavailable'),
            model_dir=model_dir.relative_to(root).as_posix(), head_sha256=manifest['head_sha256'],
            selected_epoch=training['selected_epoch'], selected_threshold=training['selected_threshold'],
            validation=training['selected_validation_metrics'], test=evaluation.get('test'),
            test_evaluated=evaluate_test,
            active_model_unchanged=True,
        )
        run.log_artifact(artifact)
        run.summary.update({'active_model_unchanged': True, 'epoch_count': receipt['epoch_count']})
        run.finish(exit_code=0)  # Flush before reporting online success.
        receipt['online_sync_finished'] = mode == 'online'
        write_json(receipt_path, receipt)
        return receipt
    except BaseException as error:
        receipt.update(status='FAILED', error_type=type(error).__name__,
                       finished_at=datetime.now(timezone.utc).isoformat(), online_sync_finished=False)
        try:
            write_json(receipt_path, receipt)
        except OSError:
            pass
        try:
            run.finish(exit_code=1)
        except Exception:
            pass
        raise
