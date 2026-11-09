"""Validation-only ResNet layer4 experiments, separate from the serving format."""
import copy
from pathlib import Path

import torch
from torch.utils.data import DataLoader, TensorDataset

from .model import load_backbone, state_digest
from .preparation import read_json, sha256
from .training import Images, metrics

PROTOCOL = {
    'version': 'resnet18-layer4-small-lr-v1', 'layer4_learning_rate': 1e-5,
    'head_learning_rate': 1e-4, 'batchnorm_affine_frozen': True,
    'batchnorm_statistics_frozen': True, 'training_augmentation': None,
    'selection_rule': 'validation macro F1; earliest epoch on ties',
    'test_evaluated': False,
}


def frozen_trunk(backbone):
    return torch.nn.Sequential(backbone.conv1, backbone.bn1, backbone.relu, backbone.maxpool,
                               backbone.layer1, backbone.layer2, backbone.layer3)


def batchnorm_state(backbone):
    values = {}
    for name, module in backbone.named_modules():
        if isinstance(module, torch.nn.modules.batchnorm._BatchNorm):
            values[name] = {key: value.detach().clone() for key, value in module.state_dict().items()}
    return values


def same_batchnorm(backbone, initial):
    current = batchnorm_state(backbone)
    return current.keys() == initial.keys() and all(
        torch.equal(value, current[name][key]) for name, row in initial.items() for key, value in row.items())


def configure(backbone, head, *, unfreeze_layer4):
    backbone.requires_grad_(False)
    if unfreeze_layer4:
        backbone.layer4.requires_grad_(True)
    # Keep affine BN parameters as well as running statistics fixed in every block.
    for module in backbone.modules():
        if isinstance(module, torch.nn.modules.batchnorm._BatchNorm):
            module.requires_grad_(False)
    backbone.eval()  # eval does not disable gradients for convolution weights.
    head.requires_grad_(True)
    names = [name for name, value in backbone.named_parameters() if value.requires_grad]
    if any(not name.startswith('layer4.') for name in names):
        raise ValueError('parameters outside layer4 were unfrozen')
    if bool(names) != unfreeze_layer4:
        raise ValueError('trainable backbone does not match the declared experiment')
    return names


@torch.no_grad()
def trunk_features(backbone, root, samples, config):
    """Cache only the frozen prefix. layer4 is recomputed on every optimizer step."""
    if any(sample['split'] not in ('train', 'val') for sample in samples):
        raise ValueError('fine-tuning feature cache cannot include test images')
    trunk = frozen_trunk(backbone).eval()
    xs, ys = [], []
    for images, labels in DataLoader(Images(root, samples, config), batch_size=config['batch_size'], num_workers=0):
        xs.append(trunk(images))
        ys.append(labels)
    # no_grad creates ordinary tensors suitable for subsequent layer4 backpropagation.
    return torch.cat(xs), torch.cat(ys)


def logits(backbone, head, x):
    return head(backbone.avgpool(backbone.layer4(x)).flatten(1))


def validation_probabilities(backbone, head, x, batch_size):
    with torch.no_grad():
        return torch.cat([logits(backbone, head, batch).softmax(1) for batch in x.split(batch_size)])


def fit_layer4(backbone, head, x, y, vx, vy, config, *, unfreeze_layer4, on_epoch=None):
    names = configure(backbone, head, unfreeze_layer4=unfreeze_layer4)
    trunk_before, layer4_before, head_before = state_digest(frozen_trunk(backbone)), state_digest(backbone.layer4), state_digest(head)
    bn_before = batchnorm_state(backbone)
    groups = [{'params': list(head.parameters()), 'lr': PROTOCOL['head_learning_rate']}]
    if unfreeze_layer4:
        groups.append({'params': [p for p in backbone.layer4.parameters() if p.requires_grad],
                       'lr': PROTOCOL['layer4_learning_rate']})
    optimizer = torch.optim.AdamW(groups, weight_decay=config['weight_decay'])
    loader = DataLoader(TensorDataset(x, y), batch_size=config['batch_size'], shuffle=True,
                        generator=torch.Generator().manual_seed(config['seed']))
    history, best, best_score, stale = [], None, -1, 0
    for epoch in range(1, config['epochs'] + 1):
        head.train()
        loss_sum = 0.0
        for bx, by in loader:
            optimizer.zero_grad(set_to_none=True)
            loss = torch.nn.functional.cross_entropy(logits(backbone, head, bx), by)
            loss.backward()
            optimizer.step()
            loss_sum += float(loss.detach()) * len(by)
        head.eval()
        probs = validation_probabilities(backbone, head, vx, config['batch_size'])
        score = metrics(vy.tolist(), probs.argmax(1).tolist())
        row = {'epoch': epoch, 'train_loss': loss_sum / len(y), 'val': score}
        history.append(row)
        if on_epoch:
            on_epoch(copy.deepcopy(row))
        print(f"epoch={epoch} loss={row['train_loss']:.5f} val_macro_f1={score['macro_f1']:.5f}", flush=True)
        if score['macro_f1'] > best_score:
            best_score, stale = score['macro_f1'], 0
            best = {'epoch': epoch,
                    'layer4': {k: v.detach().clone() for k, v in backbone.layer4.state_dict().items()},
                    'head': {k: v.detach().clone() for k, v in head.state_dict().items()}}
        else:
            stale += 1
            if stale >= config['patience']:
                break
    backbone.layer4.load_state_dict(best['layer4'])
    head.load_state_dict(best['head'])
    backbone.eval()
    head.eval()
    probs = validation_probabilities(backbone, head, vx, config['batch_size'])
    candidates = []
    for threshold in config['confidence_threshold_candidates']:
        pred = [int(p.argmax()) if float(p.max()) >= threshold else -1 for p in probs]
        candidates.append({'threshold': threshold, 'metrics': metrics(vy.tolist(), pred)})
    selected = max(candidates, key=lambda row: (row['metrics']['macro_f1'], row['metrics']['coverage']))
    trunk_unchanged = state_digest(frozen_trunk(backbone)) == trunk_before
    bn_unchanged = same_batchnorm(backbone, bn_before)
    layer4_changed = state_digest(backbone.layer4) != layer4_before
    head_changed = state_digest(head) != head_before
    if not trunk_unchanged or not bn_unchanged or layer4_changed != unfreeze_layer4 or not head_changed:
        raise ValueError('fine-tuning parameter integrity check failed')
    return {
        'epochs': history, 'selected_epoch': best['epoch'], 'selected_threshold': selected['threshold'],
        'selected_validation_metrics': selected['metrics'], 'threshold_candidates': candidates,
        'head_changed': head_changed, 'backbone_unchanged': not layer4_changed,
        'frozen_trunk_unchanged': trunk_unchanged, 'batchnorm_unchanged': bn_unchanged,
        'layer4_changed': layer4_changed, 'only_declared_parameters_trainable': True,
        'trainable_backbone_parameters': names,
        'trainable_backbone_parameter_count': sum(p.numel() for p in backbone.parameters() if p.requires_grad),
        'test_used_in_training_or_selection': False, 'protocol': copy.deepcopy(PROTOCOL),
        'initial_head_state_sha256': head_before, 'initial_layer4_state_sha256': layer4_before,
        'selected_head_state_sha256': state_digest(head), 'selected_layer4_state_sha256': state_digest(backbone.layer4),
    }


def load_experiment(root, model_dir):
    """Reload the fine-tuned block AND head; never silently use original layer4."""
    root, model_dir = Path(root), Path(model_dir)
    manifest = read_json(model_dir / 'manifest.json')
    if manifest.get('schema_version') != 'vision-layer4-experiment-v1':
        raise ValueError('not a layer4 experiment checkpoint')
    for name, key in [('classifier_head.pt', 'head_sha256'), ('layer4.pt', 'layer4_sha256')]:
        if sha256(model_dir / name) != manifest[key]:
            raise ValueError('experiment checkpoint checksum mismatch: ' + name)
    backbone = load_backbone(root, manifest['backbone_sha256'])
    backbone.layer4.load_state_dict(torch.load(model_dir / 'layer4.pt', map_location='cpu', weights_only=True))
    head = torch.nn.Linear(512, 2)
    head.load_state_dict(torch.load(model_dir / 'classifier_head.pt', map_location='cpu', weights_only=True))
    backbone.requires_grad_(False)
    head.requires_grad_(False)
    backbone.eval()
    head.eval()
    return backbone, head
