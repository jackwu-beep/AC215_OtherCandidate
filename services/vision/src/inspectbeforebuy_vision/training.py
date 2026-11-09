"""CPU feature caching, validation-only selection, and held-out evaluation."""
import copy
import platform
import os
import random
import re
import subprocess
from collections import Counter
from pathlib import Path

import PIL
import torch
import torchvision
from PIL import Image, ImageDraw
from torch.utils.data import DataLoader, Dataset, TensorDataset

from .model import BACKBONE_LOCK, Predictor, load_backbone, state_digest
from .preparation import read_json, sha256, verified_split, write_json
from .preprocessing import decode_image, letterbox, transform


def metrics(truth, predicted):
    """Abstention (-1) is an error, never silently dropped from classification metrics."""
    matrix = [[sum(y == a and p == b for y, p in zip(truth, predicted)) for b in (0, 1)] for a in (0, 1)]
    abstentions = [sum(y == a and p == -1 for y, p in zip(truth, predicted)) for a in (0, 1)]
    classes = {}
    for i, label in enumerate(('no_crack', 'crack')):
        tp = matrix[i][i]
        fp = matrix[1-i][i]
        fn = matrix[i][1-i] + abstentions[i]
        precision, recall = tp / (tp + fp) if tp + fp else 0, tp / (tp + fn) if tp + fn else 0
        classes[label] = {'precision': precision, 'recall': recall,
                          'f1': 2 * precision * recall / (precision + recall) if precision + recall else 0,
                          'support': sum(y == i for y in truth)}
    count = len(truth)
    return {'accuracy': sum(y == p for y, p in zip(truth, predicted)) / count if count else 0,
            'macro_f1': sum(v['f1'] for v in classes.values()) / 2, 'classes': classes,
            'confusion_matrix': matrix, 'matrix_order': ['no_crack', 'crack'],
            'abstentions_by_class': abstentions, 'coverage': 1 - sum(abstentions) / count if count else 0,
            'samples': count}


class Images(Dataset):
    def __init__(self, root, samples, config):
        self.root, self.samples, self.config = root, samples, config

    def __len__(self):
        return len(self.samples)

    def __getitem__(self, i):
        s = self.samples[i]
        return transform(decode_image((self.root / s['path']).read_bytes(), max_bytes=20 * 1024 * 1024), self.config['preprocessing']), self.config['label_map'][s['label']]


@torch.inference_mode()
def features(backbone, root, samples, config):
    xs, ys = [], []
    for images, labels in DataLoader(Images(root, samples, config), batch_size=config['batch_size'], num_workers=0):
        xs.append(backbone(images))
        ys.append(labels)
    return torch.cat(xs), torch.cat(ys)


def fit_head(x, y, vx, vy, config, *, on_epoch=None):
    torch.manual_seed(config['seed'])
    head = torch.nn.Linear(x.shape[1], 2)
    initial = state_digest(head)
    optimizer = torch.optim.AdamW(head.parameters(), lr=config['learning_rate'], weight_decay=config['weight_decay'])
    generator = torch.Generator().manual_seed(config['seed'])
    loader = DataLoader(TensorDataset(x, y), batch_size=config['batch_size'], shuffle=True, generator=generator)
    best_score, best_state, best_epoch, stale = -1, None, 0, 0
    history = []
    for epoch in range(1, config['epochs'] + 1):
        head.train()
        loss_sum = 0
        for bx, by in loader:
            optimizer.zero_grad()
            loss = torch.nn.functional.cross_entropy(head(bx), by)
            loss.backward()
            optimizer.step()
            loss_sum += float(loss.detach()) * len(by)
        head.eval()
        with torch.inference_mode():
            score = metrics(vy.tolist(), head(vx).argmax(1).tolist())
        history.append({'epoch': epoch, 'train_loss': loss_sum / len(y), 'val': score})
        if on_epoch is not None:
            on_epoch(copy.deepcopy(history[-1]))
        print(f"epoch={epoch} loss={loss_sum / len(y):.5f} val_macro_f1={score['macro_f1']:.5f}", flush=True)
        if score['macro_f1'] > best_score:
            best_score, best_epoch, stale = score['macro_f1'], epoch, 0
            best_state = {k: v.detach().clone() for k, v in head.state_dict().items()}
        else:
            stale += 1
            if stale >= config['patience']:
                break
    head.load_state_dict(best_state)
    head.eval()
    changed = state_digest(head) != initial
    if not changed:
        raise ValueError('head parameters did not change during training')
    with torch.inference_mode():
        probs = head(vx).softmax(1)
    candidates = []
    for threshold in config['confidence_threshold_candidates']:
        pred = [int(p.argmax()) if float(p.max()) >= threshold else -1 for p in probs]
        candidates.append({'threshold': threshold, 'metrics': metrics(vy.tolist(), pred)})
    selected = max(candidates, key=lambda c: (c['metrics']['macro_f1'], c['metrics']['coverage']))
    return head, {'epochs': history, 'selected_epoch': best_epoch, 'initial_head_state_sha256': initial,
                  'selected_head_state_sha256': state_digest(head), 'head_changed': changed,
                  'threshold_candidates': candidates, 'selected_threshold': selected['threshold'],
                  'selected_validation_metrics': selected['metrics']}


def train(root: Path, run_id=None, *, on_epoch=None):
    config = read_json(root / 'config/vision_v1.json')
    version = run_id or config['model_version']
    if not re.fullmatch(r'[A-Za-z0-9_-]+', version):
        raise ValueError('run id must use letters, digits, underscores or hyphens')
    output = root / 'artifacts/vision' / version
    if output.exists():
        raise ValueError('run already exists; use --run-id for a new experiment, never overwrite a tested checkpoint')
    split = verified_split(root)
    torch.set_num_threads(config['cpu_threads'])
    torch.use_deterministic_algorithms(True)
    torch.manual_seed(config['seed'])
    random.seed(config['seed'])
    backbone = load_backbone(root)
    initial = state_digest(backbone)
    tr = [s for s in split['samples'] if s['split'] == 'train']
    val = [s for s in split['samples'] if s['split'] == 'val']
    print(f'Caching frozen CPU features: train={len(tr)}, val={len(val)}; test is not loaded', flush=True)
    x, y = features(backbone, root, tr, config)
    vx, vy = features(backbone, root, val, config)
    if state_digest(backbone) != initial or backbone.training or any(p.requires_grad for p in backbone.parameters()):
        raise ValueError('backbone parameters or batch-norm statistics changed')
    head, training = fit_head(x, y, vx, vy, config, on_epoch=on_epoch)
    majority = Counter(y.tolist()).most_common(1)[0][0]
    training['majority_validation'] = metrics(vy.tolist(), [majority] * len(vy))
    training['backbone_unchanged'] = True
    training['test_used_in_training_or_selection'] = False
    output.mkdir(parents=True)
    torch.save(head.state_dict(), output / 'classifier_head.pt')
    try:
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
        dirty = bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=root, text=True))
    except (FileNotFoundError, subprocess.CalledProcessError):
        revision = os.getenv('VISION_GIT_REVISION')
        dirty = int(os.environ['VISION_GIT_CHANGE_COUNT']) > 0 if 'VISION_GIT_CHANGE_COUNT' in os.environ else None
    source_files = [*sorted((root / 'services/vision/src/inspectbeforebuy_vision').glob('*.py')),
                    root / 'scripts/vision.py', root / 'services/vision/uv.lock']
    manifest = {'schema_version': 'vision-model-v1', 'model_version': version, 'architecture': 'resnet18',
                'dataset_version': read_json(root / 'data/manifests/vision_raw_v1.json')['dataset_version'],
                'backbone_weights': 'IMAGENET1K_V1', 'backbone_sha256': read_json(root / BACKBONE_LOCK)['sha256'],
                'head_sha256': sha256(output / 'classifier_head.pt'), 'split_sha256': sha256(root / config['split_manifest']),
                'config': config, 'config_sha256': sha256(root / 'config/vision_v1.json'),
                'confidence_threshold': training['selected_threshold'], 'majority_train_label': majority,
                'selected_epoch': training['selected_epoch'], 'scope': 'image', 'score_type': 'softmax_uncalibrated',
                'environment': {'python': platform.python_version(), 'torch': torch.__version__,
                                'torchvision': torchvision.__version__, 'pillow': PIL.__version__, 'device': 'cpu'},
                'git_revision': revision, 'git_dirty': dirty}
    manifest['source_hashes'] = {str(path.relative_to(root)): sha256(path) for path in source_files}
    write_json(output / 'training.json', training)
    write_json(output / 'manifest.json', manifest)
    # Native reruns must match the container's configured non-root service UID permissions.
    (output / 'classifier_head.pt').chmod(0o644)
    # Creating an experiment must never silently deploy it to the running app.
    return {'model_dir': str(output.relative_to(root)), 'selected_epoch': training['selected_epoch'],
            'validation': training['selected_validation_metrics'], 'threshold': training['selected_threshold']}


def activate(root: Path, run_id):
    """Validate the complete supported checkpoint before atomically replacing its pointer."""
    if not re.fullmatch(r'[A-Za-z0-9_-]+', run_id or ''):
        raise ValueError('invalid run ID')
    directory = root / 'artifacts/vision' / run_id
    manifest = read_json(directory / 'manifest.json')
    if manifest.get('architecture') != 'resnet18':
        raise ValueError('runtime supports ResNet-18; comparison architectures are offline only')
    config = manifest['config']
    # Original config serialization need not match this serialization; compare parsed config too.
    release = manifest.get('schema_version') == 'vision-layer4-model-v1'
    config_path = (root / (manifest['config_path'] if release else 'config/vision_v1.json')).resolve()
    if not config_path.is_relative_to((root / 'config').resolve()):
        raise ValueError('serving config must be under config/')
    if manifest['config_sha256'] != sha256(config_path) or read_json(config_path) != config:
        raise ValueError('restore the matching versioned preprocessing/configuration first')
    if not release:
        verified_split(root)
    split_path = (root / config['split_manifest']).resolve()
    if release and not split_path.is_relative_to(root.resolve()):
        raise ValueError('split manifest is outside repository')
    if manifest['split_sha256'] != sha256(split_path):
        raise ValueError('checkpoint split mismatch')
    predictor = Predictor(root, directory)  # Checks backbone/head hashes and state loading.
    pointer = root / 'artifacts/vision/current.json'
    previous = read_json(pointer) if pointer.exists() else None
    pending = pointer.with_suffix('.pending')
    write_json(pending, {'model_dir': str(directory.relative_to(root))})
    pending.replace(pointer)
    return {'active': run_id, 'previous': previous, 'restart_required': True,
            'head_sha256': predictor.manifest['head_sha256']}


def error_gallery(root, records, config, output):
    examples = records[:max(5, min(len(records), 12))]
    if not examples:
        return
    sheet = Image.new('RGB', (3 * 250, ((len(examples) + 2) // 3) * 270), 'white')
    draw = ImageDraw.Draw(sheet)
    for i, s in enumerate(examples):
        x, y = (i % 3) * 250, (i // 3) * 270
        image = decode_image((root / s['path']).read_bytes(), max_bytes=20 * 1024 * 1024)
        sheet.paste(letterbox(image, config['preprocessing']), (x, y))
        draw.text((x + 3, y + 225), f"{s['sample_id']}\n{s['label']} -> {s['predicted_label']}\nscore {s['score']:.3f}", fill='black')
    sheet.save(output / 'errors.jpg')


def evaluate(root: Path, model_dir: Path | None = None):
    split = verified_split(root)
    if model_dir is None:
        model_dir = root / read_json(root / 'artifacts/vision/current.json')['model_dir']
    predictor = Predictor(root, model_dir)
    manifest, config = predictor.manifest, predictor.config
    if manifest['split_sha256'] != sha256(root / config['split_manifest']):
        raise ValueError('checkpoint was trained on a different split')
    samples = [s for s in split['samples'] if s['split'] == 'test']
    x, y = features(predictor.backbone, root, samples, config)
    with torch.inference_mode():
        probs = predictor.head(x).softmax(1)
    pred = probs.argmax(1).tolist()
    gated = [p if float(v.max()) >= manifest['confidence_threshold'] else -1 for p, v in zip(pred, probs)]
    report = {'model_version': manifest['model_version'], 'head_sha256': manifest['head_sha256'],
              'split_sha256': manifest['split_sha256'], 'threshold_selected_on': 'validation_only',
              'test': metrics(y.tolist(), pred), 'test_with_abstention': metrics(y.tolist(), gated),
              'majority_baseline': metrics(y.tolist(), [manifest['majority_train_label']] * len(y)),
              'error_count': sum(a != b for a, b in zip(y.tolist(), pred)),
              'limitations': ['candidate groups are not verified device IDs', 'small public dataset with stock/render versus damaged-photo bias',
                              'screen-image findings do not establish whole-device condition or seller-device identity']}
    write_json(model_dir / 'evaluation.json', report)
    output = root / 'test/output/vision' / manifest['model_version']
    output.mkdir(parents=True, exist_ok=True)
    labels = {v: k for k, v in config['label_map'].items()}
    records = [{**s, 'predicted_label': labels[p], 'score': float(v.max()), 'abstained': g == -1}
               for s, p, v, g in zip(samples, pred, probs, gated)]
    write_json(output / 'predictions.json', records)
    errors = [s for s in records if s['label'] != s['predicted_label']]
    write_json(output / 'errors.json', errors)
    error_gallery(root, errors, config, output)
    canvas = Image.new('RGB', (550, 270), 'white')
    draw = ImageDraw.Draw(canvas)
    draw.text((15, 15), 'Test confusion matrix: rows = actual, columns = predicted', fill='black')
    draw.text((15, 55), f"                   no_crack     crack\nno_crack       {report['test']['confusion_matrix'][0]}\ncrack              {report['test']['confusion_matrix'][1]}\n\nMacro F1 {report['test']['macro_f1']:.4f}\nMajority F1 {report['majority_baseline']['macro_f1']:.4f}", fill='black')
    canvas.save(output / 'confusion_matrix.png')
    return report
