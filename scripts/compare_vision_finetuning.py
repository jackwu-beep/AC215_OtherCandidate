"""One predeclared local layer4 experiment against a matched warm-start control."""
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
    from inspectbeforebuy_vision.finetuning import PROTOCOL, fit_layer4, load_experiment, trunk_features
    from inspectbeforebuy_vision.model import BACKBONE_LOCK, load_backbone, state_digest
    from inspectbeforebuy_vision.preparation import read_json, sha256, verified_split, write_json
    from inspectbeforebuy_vision.wandb_tracking import run_experiment

    config = read_json(ROOT / 'config/vision_v1.json')
    split = verified_split(ROOT)
    samples = {part: [s for s in split['samples'] if s['split'] == part] for part in ('train', 'val')}
    initial_dir = ROOT / 'artifacts/vision/resnet18-head-v2'
    initial_manifest = read_json(initial_dir / 'manifest.json')
    initial_head = initial_dir / 'classifier_head.pt'
    if sha256(initial_head) != initial_manifest['head_sha256']:
        raise ValueError('warm-start head checksum mismatch')
    if initial_manifest['split_sha256'] != sha256(ROOT / config['split_manifest']):
        raise ValueError('warm-start checkpoint has a different split')
    ids = {arm: args.prefix + '-' + arm for arm in ('control', 'layer4')}
    for name in ids.values():
        if (ROOT / 'artifacts/vision' / name).exists():
            raise ValueError('experiment exists; choose a new prefix')
    output = ROOT / 'test/output/vision-finetuning' / args.prefix
    output.mkdir(parents=True, exist_ok=False)
    plan = {
        **copy.deepcopy(PROTOCOL), 'arms': ids, 'seed': config['seed'],
        'initial_model': 'resnet18-head-v2', 'initial_head_sha256': initial_manifest['head_sha256'],
        'initial_backbone_sha256': initial_manifest['backbone_sha256'],
        'maximum_epochs': config['epochs'], 'patience': config['patience'],
        'batch_size': config['batch_size'], 'weight_decay': config['weight_decay'],
        'train_images': len(samples['train']), 'validation_images': len(samples['val']),
        'comparison_rule': 'validation macro F1, then coverage; ties retain the control',
        'activation': 'not_activated', 'scope': 'One seed; validation-only local experiment',
    }
    write_json(output / 'plan.json', plan)
    pointer = (ROOT / 'artifacts/vision/current.json').read_bytes()
    cache = {}

    def trainer(unfreeze):
        def train(root, run_id, *, on_epoch):
            torch.set_num_threads(config['cpu_threads'])
            torch.use_deterministic_algorithms(True)
            torch.manual_seed(config['seed'])
            backbone = load_backbone(root, initial_manifest['backbone_sha256'])
            head = torch.nn.Linear(512, 2)
            head.load_state_dict(torch.load(initial_head, map_location='cpu', weights_only=True))
            if not cache:
                print('Caching frozen layers through layer3 for TRAIN and VALIDATION only.', flush=True)
                cache['train'] = trunk_features(backbone, root, samples['train'], config)
                cache['val'] = trunk_features(backbone, root, samples['val'], config)
            x, y = cache['train']
            vx, vy = cache['val']
            training = fit_layer4(backbone, head, x, y, vx, vy, config,
                                   unfreeze_layer4=unfreeze, on_epoch=on_epoch)
            model_dir = root / 'artifacts/vision' / run_id
            model_dir.mkdir(parents=True, exist_ok=False)
            torch.save(head.state_dict(), model_dir / 'classifier_head.pt')
            manifest = copy.deepcopy(initial_manifest)
            manifest.update(model_version=run_id, config=config,
                            head_sha256=sha256(model_dir / 'classifier_head.pt'),
                            confidence_threshold=training['selected_threshold'],
                            selected_epoch=training['selected_epoch'],
                            training_experiment={**plan, 'arm': 'layer4' if unfreeze else 'control'})
            # The inherited serving manifest's old source hashes do not describe this run.
            manifest.pop('source_hashes', None)
            manifest.pop('git_revision', None)
            manifest.pop('git_dirty', None)
            manifest.pop('environment', None)
            if unfreeze:
                torch.save(backbone.layer4.state_dict(), model_dir / 'layer4.pt')
                manifest.update(schema_version='vision-layer4-experiment-v1', runtime_compatible=False,
                                layer4_sha256=sha256(model_dir / 'layer4.pt'),
                                backbone_state_sha256=state_digest(backbone))
            write_json(model_dir / 'manifest.json', manifest)
            if unfreeze:
                restored_backbone, restored_head = load_experiment(root, model_dir)
                if state_digest(restored_backbone) != state_digest(backbone) or state_digest(restored_head) != state_digest(head):
                    raise ValueError('saved fine-tuned model does not reload faithfully')
                training['checkpoint_roundtrip_verified'] = True
            write_json(model_dir / 'training.json', training)
            for name in ('classifier_head.pt', 'layer4.pt'):
                path = model_dir / name
                if path.exists():
                    path.chmod(0o644)
        return train

    results = {}
    for arm, run_id in ids.items():
        partial = arm == 'layer4'
        protocol = {**plan, 'arm': arm, 'layer4_learning_rate': PROTOCOL['layer4_learning_rate'] if partial else 0.0}
        receipt = run_experiment(ROOT, run_id, entity=args.entity, project=args.project, mode=args.mode,
                                 trainer=trainer(partial), evaluate_test=False, experiment_parameters=protocol,
                                 training_mode='layer4_finetune' if partial else 'frozen_backbone')
        write_json(output / (arm + '-receipt.json'), receipt)
        results[arm] = {'run_id': run_id, 'wandb_url': receipt['wandb_url'],
                        'validation': receipt['validation'], 'selected_epoch': receipt['selected_epoch']}
    rank = lambda arm: (results[arm]['validation']['macro_f1'], results[arm]['validation']['coverage'])
    if (ROOT / 'artifacts/vision/current.json').read_bytes() != pointer:
        raise ValueError('fine-tuning changed the serving pointer')
    report = {**plan, 'results': results, 'validation_preferred_arm': 'layer4' if rank('layer4') > rank('control') else 'control',
              'historical_baseline_validation': read_json(initial_dir / 'training.json')['selected_validation_metrics'],
              'active_model_unchanged': True}
    write_json(output / 'comparison.json', report)
    print(json.dumps(report, indent=2), flush=True)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', required=True)
    parser.add_argument('--entity', default='yifanxu322-harvard-university')
    parser.add_argument('--project', default='inspectbeforebuy-ms3')
    parser.add_argument('--mode', choices=['online', 'offline'], default='online')
    compare(parser.parse_args())
