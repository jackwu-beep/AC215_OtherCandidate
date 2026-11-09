"""Class-weighted layer4 training with a fixed, comparable optimizer-step budget."""
import copy

import torch

from .finetuning import (PROTOCOL, batchnorm_state, configure, frozen_trunk, logits,
                         same_batchnorm, validation_probabilities)
from .model import state_digest
from .training import metrics


def class_weights(labels):
    if labels.ndim != 1 or labels.dtype != torch.long or not len(labels):
        raise ValueError('training labels must be a nonempty int64 vector')
    if bool(((labels < 0) | (labels > 1)).any()):
        raise ValueError('binary training labels must be 0 or 1')
    counts = torch.bincount(labels, minlength=2)
    if bool((counts == 0).any()):
        raise ValueError('both classes must be present in training')
    return len(labels) / (2 * counts.float())


def batch_indices(size, batch_size, steps, seed):
    """Seeded shuffled cycles, full batches, identical example budget in both arms."""
    if min(size, batch_size, steps) < 1:
        raise ValueError('batch sizes and training steps must be positive')
    generator = torch.Generator().manual_seed(seed)
    pending = torch.empty(0, dtype=torch.long)
    for _ in range(steps):
        while len(pending) < batch_size:
            pending = torch.cat([pending, torch.randperm(size, generator=generator)])
        yield pending[:batch_size]
        pending = pending[batch_size:]


def fit(backbone, head, x, y, vx, vy, config, *, steps_per_round, rounds, on_epoch=None):
    if min(steps_per_round, rounds) < 1:
        raise ValueError('training rounds and steps must be positive')
    weights = class_weights(y)
    if len(x) != len(y) or len(vx) != len(vy) or not len(vy):
        raise ValueError('training and validation features/labels must match')
    names = configure(backbone, head, unfreeze_layer4=True)
    trunk_before = state_digest(frozen_trunk(backbone))
    layer4_before, head_before = state_digest(backbone.layer4), state_digest(head)
    bn_before = batchnorm_state(backbone)
    optimizer = torch.optim.AdamW([
        {'params': list(head.parameters()), 'lr': PROTOCOL['head_learning_rate']},
        {'params': [p for p in backbone.layer4.parameters() if p.requires_grad],
         'lr': PROTOCOL['layer4_learning_rate']},
    ], weight_decay=config['weight_decay'])
    total_steps = rounds * steps_per_round
    stream = iter(batch_indices(len(y), config['batch_size'], total_steps, config['seed']))
    best, best_score, history = None, -1, []
    for epoch in range(1, rounds + 1):
        head.train()
        loss_sum = 0.0
        for _ in range(steps_per_round):
            indices = next(stream)
            optimizer.zero_grad(set_to_none=True)
            loss = torch.nn.functional.cross_entropy(logits(backbone, head, x[indices]), y[indices], weight=weights)
            loss.backward()
            optimizer.step()
            loss_sum += float(loss.detach())
        head.eval()
        with torch.no_grad():
            raw_logits = torch.cat([logits(backbone, head, batch) for batch in vx.split(config['batch_size'])])
            probs = raw_logits.softmax(1)
            # Unweighted validation loss is directly comparable across arms.
            val_loss = float(torch.nn.functional.cross_entropy(raw_logits, vy))
        score = metrics(vy.tolist(), probs.argmax(1).tolist())
        row = {'epoch': epoch, 'optimizer_steps': epoch * steps_per_round,
               'examples_seen': epoch * steps_per_round * config['batch_size'],
               'train_loss': loss_sum / steps_per_round, 'val_loss': val_loss, 'val': score}
        history.append(row)
        if on_epoch:
            on_epoch(copy.deepcopy(row))
        print(f"round={epoch} updates={row['optimizer_steps']} loss={row['train_loss']:.5f} "
              f"val_macro_f1={score['macro_f1']:.5f} val_loss={val_loss:.5f}", flush=True)
        if score['macro_f1'] > best_score:
            best_score = score['macro_f1']
            best = {'epoch': epoch,
                    'layer4': {k: v.detach().clone() for k, v in backbone.layer4.state_dict().items()},
                    'head': {k: v.detach().clone() for k, v in head.state_dict().items()}}
    backbone.layer4.load_state_dict(best['layer4'])
    head.load_state_dict(best['head'])
    backbone.eval()
    head.eval()
    probabilities = validation_probabilities(backbone, head, vx, config['batch_size'])
    thresholds = []
    for threshold in config['confidence_threshold_candidates']:
        predictions = [int(p.argmax()) if float(p.max()) >= threshold else -1 for p in probabilities]
        thresholds.append({'threshold': threshold, 'metrics': metrics(vy.tolist(), predictions)})
    selected = max(thresholds, key=lambda t: (t['metrics']['macro_f1'], t['metrics']['coverage']))
    integrity = {
        'frozen_trunk_unchanged': state_digest(frozen_trunk(backbone)) == trunk_before,
        'batchnorm_unchanged': same_batchnorm(backbone, bn_before),
        'layer4_changed': state_digest(backbone.layer4) != layer4_before,
        'head_changed': state_digest(head) != head_before,
    }
    if not all(integrity.values()):
        raise ValueError('class-weighted fine-tuning integrity check failed')
    return {
        **integrity, 'epochs': history, 'selected_epoch': best['epoch'],
        'selected_threshold': selected['threshold'], 'selected_validation_metrics': selected['metrics'],
        'selected_validation_argmax_metrics': history[best['epoch'] - 1]['val'],
        'threshold_candidates': thresholds, 'backbone_unchanged': False,
        'only_declared_parameters_trainable': True, 'trainable_backbone_parameters': names,
        'class_counts': torch.bincount(y, minlength=2).tolist(),
        'class_weights': weights.tolist(), 'class_order': ['no_crack', 'crack'],
        'class_weights_computed_from': 'training_labels_only',
        'optimizer_steps': total_steps, 'examples_seen': total_steps * config['batch_size'],
        'validation_rounds': rounds, 'steps_per_round': steps_per_round, 'early_stopping': False,
        'test_used_in_training_or_selection': False,
        'initial_head_state_sha256': head_before, 'initial_layer4_state_sha256': layer4_before,
        'selected_head_state_sha256': state_digest(head),
        'selected_layer4_state_sha256': state_digest(backbone.layer4),
    }
