"""Run one predeclared, validation-only augmentation comparison and log to W&B.

Both arms use 822 feature rows and the same maximum optimizer budget. The control repeats
the 274 originals three times; the candidate uses originals plus two fixed mild
augmented views each. Test features/metrics are never computed by this workflow.
"""
import argparse
import copy
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/vision/src'))


def compare(args):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,53}', args.prefix):
        raise ValueError('prefix must contain 1-54 letters, digits, underscores or hyphens')
    import torch
    from inspectbeforebuy_vision.augmentation import RECIPE, augmented_features
    from inspectbeforebuy_vision.model import load_backbone, state_digest
    from inspectbeforebuy_vision.preparation import read_json, sha256, verified_split, write_json
    from inspectbeforebuy_vision.training import features, fit_head
    from inspectbeforebuy_vision.wandb_tracking import git_state, run_experiment

    config = read_json(ROOT / 'config/vision_v1.json')
    split = verified_split(ROOT)
    samples = {part: [s for s in split['samples'] if s['split'] == part] for part in ('train', 'val')}
    run_ids = {arm: args.prefix + '-' + arm for arm in ('control', 'augmented')}
    for run_id in run_ids.values():
        if (ROOT / 'artifacts/vision' / run_id).exists():
            raise ValueError('comparison run already exists; choose a new prefix')
    report_dir = ROOT / 'test/output/vision-augmentation' / args.prefix
    report_dir.mkdir(parents=True, exist_ok=False)
    plan = {
        'arms': run_ids, 'recipe': RECIPE, 'seed': config['seed'],
        'selection_rule': 'validation macro F1, then coverage; ties retain the no-augmentation control',
        'equal_training_rows_per_arm': len(samples['train']) * 3,
        'backbone_frozen': True, 'test_evaluated': False, 'activation': 'not_activated',
        'scope': 'One seed; validation-only experiment, not independent test evidence',
    }
    write_json(report_dir / 'plan.json', plan)
    cache = {}
    pointer = (ROOT / 'artifacts/vision/current.json').read_bytes()

    def trainer(arm):
        def train(root, run_id, *, on_epoch):
            torch.set_num_threads(config['cpu_threads'])
            torch.use_deterministic_algorithms(True)
            torch.manual_seed(config['seed'])
            backbone = load_backbone(root)
            before = state_digest(backbone)
            if 'original' not in cache:
                print('Extracting original TRAIN and VALIDATION features; test not loaded.', flush=True)
                cache['original'] = features(backbone, root, samples['train'], config)
                cache['val'] = features(backbone, root, samples['val'], config)
            x, y = cache['original']
            vx, vy = cache['val']
            if arm == 'control':
                tx, ty = torch.cat([x, x.repeat_interleave(2, dim=0)]), torch.cat([y, y.repeat_interleave(2)])
            else:
                print('Extracting two mild augmented views per TRAIN image.', flush=True)
                ax, ay = augmented_features(backbone, root, samples['train'], config)
                tx, ty = torch.cat([x, ax]), torch.cat([y, ay])
            assert len(tx) == plan['equal_training_rows_per_arm']
            head, training = fit_head(tx, ty, vx, vy, config, on_epoch=on_epoch)
            if state_digest(backbone) != before or backbone.training:
                raise ValueError('frozen backbone changed')
            training.update(backbone_unchanged=True, test_used_in_training_or_selection=False,
                            augmentation=copy.deepcopy(RECIPE) if arm == 'augmented' else None,
                            training_rows=len(tx), original_training_images=len(samples['train']))
            out = root / 'artifacts/vision' / run_id
            out.mkdir(parents=True, exist_ok=False)
            torch.save(head.state_dict(), out / 'classifier_head.pt')
            write_json(out / 'training.json', training)
            from inspectbeforebuy_vision.model import BACKBONE_LOCK
            manifest = {
                'schema_version': 'vision-model-v1', 'model_version': run_id, 'architecture': 'resnet18',
                'dataset_version': read_json(root / 'data/manifests/vision_raw_v1.json')['dataset_version'],
                'backbone_sha256': read_json(root / BACKBONE_LOCK)['sha256'],
                'head_sha256': sha256(out / 'classifier_head.pt'), 'config': config,
                'config_sha256': sha256(root / 'config/vision_v1.json'),
                'split_sha256': sha256(root / config['split_manifest']),
                'confidence_threshold': training['selected_threshold'],
                'selected_epoch': training['selected_epoch'], 'scope': 'image',
                'majority_train_label': int(torch.bincount(y).argmax()),
                'score_type': 'softmax_uncalibrated', 'backbone_weights': 'IMAGENET1K_V1',
                'training_experiment': {**plan, 'arm': arm}, 'git': git_state(root),
            }
            write_json(out / 'manifest.json', manifest)
            (out / 'classifier_head.pt').chmod(0o644)
        return train

    results = {}
    for arm, run_id in run_ids.items():
        receipt = run_experiment(ROOT, run_id, entity=args.entity, project=args.project,
                                 mode=args.mode, trainer=trainer(arm), evaluate_test=False,
                                 experiment_parameters={**plan, 'arm': arm})
        write_json(report_dir / (arm + '-receipt.json'), receipt)
        results[arm] = {'run_id': run_id, 'wandb_url': receipt['wandb_url'],
                        'validation': receipt['validation'], 'selected_epoch': receipt['selected_epoch'],
                        'selected_threshold': receipt['selected_threshold']}
    rank = lambda arm: (results[arm]['validation']['macro_f1'], results[arm]['validation']['coverage'])
    winner = 'augmented' if rank('augmented') > rank('control') else 'control'
    if (ROOT / 'artifacts/vision/current.json').read_bytes() != pointer:
        raise ValueError('experiment changed the serving pointer')
    baseline = read_json(ROOT / 'artifacts/vision/resnet18-head-v2/training.json')
    report = {**plan, 'results': results, 'validation_preferred_arm': winner,
              'historical_baseline_validation': baseline['selected_validation_metrics'],
              'active_model_unchanged': True}
    write_json(report_dir / 'comparison.json', report)
    print(json.dumps(report, indent=2), flush=True)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', required=True)
    parser.add_argument('--entity', default='yifanxu322-harvard-university')
    parser.add_argument('--project', default='inspectbeforebuy-ms3')
    parser.add_argument('--mode', choices=['online', 'offline'], default='online')
    compare(parser.parse_args())
