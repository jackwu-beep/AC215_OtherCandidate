"""One controlled comparison of original versus expanded grayscale training data."""
import argparse
from collections import Counter
import copy
import json
import math
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/vision/src'))


def verify_expanded(root, config):
    from inspectbeforebuy_vision.preparation import read_json, sha256, verified_split
    original = verified_split(root)
    verified = read_json(root / 'docs/evidence/vision-dataset-expansion-20261108/verification.json')
    if sha256(root / config['split_manifest']) != verified['dataset_manifest_sha256']:
        raise ValueError('expanded manifest differs from the completed dataset verification')
    split = read_json(root / config['split_manifest'])
    if not split.get('legacy_validation_test_membership_and_labels_unchanged'):
        raise ValueError('expanded split does not preserve original evaluation membership')
    for path, expected in split['input_hashes'].items():
        if sha256(root / path) != expected:
            raise ValueError('expanded dataset input changed: ' + path)
    for row in split['samples']:
        if sha256(root / row['path']) != row['sha256']:
            raise ValueError('expanded image changed: ' + row['sample_id'])
        if row['source_id'] != 'screen_crack_v1' and row['split'] != 'train':
            raise ValueError('new-source image entered an original holdout')
    for part in ('val', 'test'):
        identity = lambda rows: {(r['sample_id'], r['label']) for r in rows if r['split'] == part}
        if identity(split['samples']) != identity(original['samples']):
            raise ValueError('expanded holdout identities differ from the original')
    return split


def choose_arm(results):
    rank = lambda arm: (results[arm]['validation']['macro_f1'], results[arm]['validation']['coverage'])
    return 'expanded' if rank('expanded') > rank('original') else 'original'


def compare(args):
    import torch
    from inspectbeforebuy_vision.expansion_training import class_weights, fit
    from inspectbeforebuy_vision.finetuning import PROTOCOL, load_experiment, trunk_features
    from inspectbeforebuy_vision.model import load_backbone, state_digest
    from inspectbeforebuy_vision.preparation import read_json, sha256, write_json
    from inspectbeforebuy_vision.wandb_tracking import run_experiment

    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,52}', args.prefix):
        raise ValueError('prefix must contain 1-53 letters, digits, underscores or hyphens')
    config = read_json(ROOT / 'config/vision_expanded_v2.json')
    split = verify_expanded(ROOT, config)
    if args.rounds < 1:
        raise ValueError('rounds must be positive')
    ids = {arm: args.prefix + '-' + arm for arm in ('original', 'expanded')}
    output = ROOT / 'docs/evidence' / args.prefix
    tracking = ROOT / 'test/output/vision-expansion-training' / args.prefix
    if output.exists() or any((ROOT / 'artifacts/vision' / run).exists() for run in ids.values()):
        raise ValueError('experiment already exists; choose a new prefix')
    samples = {part: [r for r in split['samples'] if r['split'] == part] for part in ('train', 'val')}
    control_ids = {r['sample_id'] for r in samples['train'] if r['source_id'] == 'screen_crack_v1'}
    initial_dir = ROOT / 'artifacts/vision/resnet18-head-v2'
    initial = read_json(initial_dir / 'manifest.json')
    initial_head = initial_dir / 'classifier_head.pt'
    if sha256(initial_head) != initial['head_sha256']:
        raise ValueError('initial classifier checksum differs')
    steps_per_round = math.ceil(len(samples['train']) / config['batch_size'])
    plan = {
        **copy.deepcopy(PROTOCOL), 'version': 'weighted-gray-expansion-comparison-v1',
        'arms': ids, 'seed': config['seed'], 'batch_size': config['batch_size'],
        'validation_rounds': args.rounds, 'optimizer_steps_per_round': steps_per_round,
        'optimizer_steps_per_arm': args.rounds * steps_per_round,
        'examples_seen_per_arm': args.rounds * steps_per_round * config['batch_size'],
        'early_stopping': False, 'original_train_images': len(control_ids),
        'expanded_train_images': len(samples['train']), 'validation_images': len(samples['val']),
        'class_weight_rule': 'N / (2 * class_count), computed separately from each arm training labels only',
        'batch_sampling': 'seeded shuffled cycles; fixed full batches and identical update/sample budget',
        'preprocessing': 'all source images exported as grayscale RGB; shared 224px letterbox/ImageNet normalization',
        'initial_model': 'resnet18-head-v2', 'initial_head_sha256': initial['head_sha256'],
        'initial_backbone_sha256': initial['backbone_sha256'],
        'expanded_split_sha256': sha256(ROOT / config['split_manifest']),
        'comparison_rule': 'selected validation macro F1, then coverage; ties retain original-data control',
        'selection_rule': 'argmax validation macro F1; earliest validation round on ties; then validation-only confidence threshold',
        'activation': 'not_activated', 'test_evaluated': False,
        'scope': 'One seed; local CPU training and validation only; no independent seller-photo test',
    }
    output.mkdir(parents=True)
    write_json(output / 'plan.json', plan)
    pointer_before = (ROOT / 'artifacts/vision/current.json').read_bytes()
    config_paths, arm_splits = {}, {}
    for arm in ids:
        arm_split = copy.deepcopy(split)
        if arm == 'original':
            arm_split['samples'] = [r for r in split['samples'] if r['source_id'] == 'screen_crack_v1']
            arm_split['dataset_version'] = 'screen_crack_original_gray_v1'
        arm_split['counts'] = {part: dict(Counter(r['label'] for r in arm_split['samples'] if r['split'] == part))
                               for part in ('train', 'val', 'test')}
        arm_split['source_counts'] = dict(Counter(r['source_id'] for r in arm_split['samples']))
        arm_split['training_experiment'] = {'arm': arm, 'plan': plan}
        split_path = output / (arm + '-split.json')
        write_json(split_path, arm_split)
        arm_config = copy.deepcopy(config)
        arm_config.update(model_version=ids[arm], dataset_version=arm_split['dataset_version'],
                          split_manifest=split_path.relative_to(ROOT).as_posix(),
                          validation_rounds=args.rounds, epochs=args.rounds)
        labels = torch.tensor([config['label_map'][r['label']] for r in arm_split['samples'] if r['split'] == 'train'])
        arm_config['recommended_class_weights'] = dict(zip(('no_crack', 'crack'), class_weights(labels).tolist()))
        path = output / (arm + '-config.json')
        write_json(path, arm_config)
        config_paths[arm], arm_splits[arm] = path, arm_split

    cache = {}
    def trainer(arm):
        def train(root, run_id, *, on_epoch):
            torch.set_num_threads(config['cpu_threads'])
            torch.use_deterministic_algorithms(True)
            torch.manual_seed(config['seed'])
            backbone = load_backbone(root, initial['backbone_sha256'])
            head = torch.nn.Linear(512, 2)
            head.load_state_dict(torch.load(initial_head, map_location='cpu', weights_only=True))
            if not cache:
                print('Caching grayscale TRAIN and VALIDATION features; no test inference.', flush=True)
                cache['train'] = trunk_features(backbone, root, samples['train'], config)
                cache['val'] = trunk_features(backbone, root, samples['val'], config)
            x, y = cache['train']
            if arm == 'original':
                positions = torch.tensor([i for i, row in enumerate(samples['train']) if row['sample_id'] in control_ids])
                x, y = x[positions], y[positions]
            vx, vy = cache['val']
            training = fit(backbone, head, x, y, vx, vy, config,
                           steps_per_round=steps_per_round, rounds=args.rounds, on_epoch=on_epoch)
            model_dir = root / 'artifacts/vision' / run_id
            model_dir.mkdir(parents=True, exist_ok=False)
            torch.save(head.state_dict(), model_dir / 'classifier_head.pt')
            torch.save(backbone.layer4.state_dict(), model_dir / 'layer4.pt')
            arm_config = read_json(config_paths[arm])
            manifest = {
                'schema_version': 'vision-layer4-experiment-v1', 'runtime_compatible': False,
                'model_version': run_id, 'architecture': 'resnet18', 'config': arm_config,
                'config_sha256': sha256(config_paths[arm]),
                'dataset_version': arm_config['dataset_version'],
                'split_sha256': sha256(root / arm_config['split_manifest']),
                'backbone_weights': 'IMAGENET1K_V1', 'backbone_sha256': initial['backbone_sha256'],
                'backbone_state_sha256': state_digest(backbone),
                'head_sha256': sha256(model_dir / 'classifier_head.pt'),
                'layer4_sha256': sha256(model_dir / 'layer4.pt'),
                'confidence_threshold': training['selected_threshold'],
                'selected_epoch': training['selected_epoch'], 'score_type': 'softmax_uncalibrated',
                'scope': 'image', 'training_experiment': {**plan, 'arm': arm},
            }
            write_json(model_dir / 'manifest.json', manifest)
            reloaded, reloaded_head = load_experiment(root, model_dir)
            if state_digest(reloaded) != state_digest(backbone) or state_digest(reloaded_head) != state_digest(head):
                raise ValueError('weighted checkpoint round-trip mismatch')
            training['checkpoint_roundtrip_verified'] = True
            write_json(model_dir / 'training.json', training)
            for name in ('classifier_head.pt', 'layer4.pt'):
                (model_dir / name).chmod(0o644)
        return train

    results = {}
    for arm, run_id in ids.items():
        arm_config = read_json(config_paths[arm])
        protocol = {**plan, 'arm': arm, 'class_weights': arm_config['recommended_class_weights']}
        receipt = run_experiment(ROOT, run_id, entity=args.entity, project=args.project, mode=args.mode,
                                 tracking_root=tracking, trainer=trainer(arm),
                                 split_reader=lambda root, arm=arm: arm_splits[arm],
                                 config_file=config_paths[arm].relative_to(ROOT).as_posix(),
                                 evaluate_test=False, experiment_parameters=protocol, training_mode='layer4_finetune')
        write_json(output / (arm + '-receipt.json'), receipt)
        training = read_json(ROOT / receipt['model_dir'] / 'training.json')
        results[arm] = {'run_id': run_id, 'wandb_url': receipt['wandb_url'],
                        'validation': receipt['validation'], 'selected_epoch': receipt['selected_epoch'],
                        'class_weights': training['class_weights'], 'class_counts': training['class_counts'],
                        'optimizer_steps': training['optimizer_steps'], 'examples_seen': training['examples_seen']}
    if (ROOT / 'artifacts/vision/current.json').read_bytes() != pointer_before:
        raise ValueError('comparison changed the live model')
    report = {**plan, 'results': results, 'validation_preferred_arm': choose_arm(results),
              'validation_macro_f1_difference': results['expanded']['validation']['macro_f1'] - results['original']['validation']['macro_f1'],
              'active_model_unchanged': True}
    write_json(output / 'comparison.json', report)
    print(json.dumps(report, indent=2), flush=True)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', required=True)
    parser.add_argument('--rounds', type=int, default=10)
    parser.add_argument('--entity', default='yifanxu322-harvard-university')
    parser.add_argument('--project', default='inspectbeforebuy-ms3')
    parser.add_argument('--mode', choices=['online', 'offline'], default='offline')
    compare(parser.parse_args())
