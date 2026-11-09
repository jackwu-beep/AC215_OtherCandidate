"""Verified ResNet-18 serving, including a versioned fine-tuned layer4 bundle."""
import hashlib
from pathlib import Path

import torch
from torchvision.models import resnet18

from .preparation import read_json, sha256, write_json
from .preprocessing import decode_image, is_blank, transform

BACKBONE_PATH = 'data/cache/vision/resnet18-f37072fd.pth'
BACKBONE_LOCK = 'data/manifests/vision_backbone_v1.json'
BACKBONE_URL = 'https://download.pytorch.org/models/resnet18-f37072fd.pth'


def bootstrap(root: Path):
    path = root / BACKBONE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        temporary = path.with_suffix('.download')
        torch.hub.download_url_to_file(BACKBONE_URL, str(temporary), hash_prefix='f37072fd', progress=True)
        temporary.replace(path)
    digest = sha256(path)
    if not digest.startswith('f37072fd'):
        raise ValueError('backbone does not match torchvision IMAGENET1K_V1')
    lock = {'architecture': 'resnet18', 'weights': 'IMAGENET1K_V1', 'url': BACKBONE_URL,
            'path': BACKBONE_PATH, 'sha256': digest}
    manifest = root / BACKBONE_LOCK
    if manifest.exists() and read_json(manifest) != lock:
        raise ValueError('backbone hash differs from frozen manifest')
    write_json(manifest, lock)
    return lock


def state_digest(module):
    digest = hashlib.sha256()
    for name, tensor in sorted(module.state_dict().items()):
        digest.update(name.encode())
        digest.update(tensor.detach().cpu().numpy().tobytes())
    return digest.hexdigest()


def load_backbone(root: Path, expected_sha=None):
    lock = read_json(root / BACKBONE_LOCK)
    path = root / BACKBONE_PATH
    digest = sha256(path)
    if digest != lock['sha256'] or (expected_sha and digest != expected_sha):
        raise ValueError('backbone integrity check failed')
    backbone = resnet18(weights=None)
    backbone.load_state_dict(torch.load(path, map_location='cpu', weights_only=True))
    backbone.fc = torch.nn.Identity()
    backbone.requires_grad_(False)
    backbone.eval()  # Keep batch-normalisation statistics frozen as well as gradients.
    return backbone


class Predictor:
    def __init__(self, root: Path, model_dir: Path | None = None):
        if model_dir is None:
            relative = read_json(root / 'artifacts/vision/current.json')['model_dir']
            model_dir = (root / relative).resolve()
            if not model_dir.is_relative_to((root / 'artifacts/vision').resolve()):
                raise ValueError('model pointer is outside artifacts/vision')
        self.manifest = read_json(model_dir / 'manifest.json')
        if self.manifest.get('runtime_compatible') is False:
            raise ValueError('experimental checkpoint requires its experiment loader; serving activation is unsupported')
        schema = self.manifest.get('schema_version')
        if schema not in ('vision-model-v1', 'vision-layer4-model-v1'):
            raise ValueError('unsupported serving model schema')
        if self.manifest.get('architecture') != 'resnet18':
            raise ValueError('unsupported serving architecture')
        self.config = self.manifest['config']
        if self.config['label_map'] != {'no_crack': 0, 'crack': 1}:
            raise ValueError('unsupported classifier label order')
        preprocessing = self.config['preprocessing']
        expected_color = ('gray-letterbox-imagenet-v1', 'grayscale_rgb') if schema == 'vision-layer4-model-v1' else ('rgb-letterbox-imagenet-v1', 'rgb')
        if (preprocessing['version'], preprocessing.get('color_mode', 'rgb')) != expected_color:
            raise ValueError('serving preprocessing does not match model schema')
        torch.set_num_threads(self.config['cpu_threads'])
        self.backbone = load_backbone(root, self.manifest['backbone_sha256'])
        self.head = torch.nn.Linear(512, 2)
        path = model_dir / 'classifier_head.pt'
        if sha256(path) != self.manifest['head_sha256']:
            raise ValueError('classifier checkpoint integrity check failed')
        self.head.load_state_dict(torch.load(path, map_location='cpu', weights_only=True))
        if schema == 'vision-layer4-model-v1':
            block = model_dir / 'layer4.pt'
            if not block.is_file() or sha256(block) != self.manifest['layer4_sha256']:
                raise ValueError('layer4 checkpoint integrity check failed')
            self.backbone.layer4.load_state_dict(torch.load(block, map_location='cpu', weights_only=True))
            if state_digest(self.backbone) != self.manifest['backbone_state_sha256']:
                raise ValueError('reconstructed backbone integrity check failed')
        self.backbone.requires_grad_(False)
        self.backbone.eval()
        self.head.requires_grad_(False)
        self.head.eval()

    @torch.inference_mode()
    def probabilities(self, image):
        return self.head(self.backbone(transform(image, self.config['preprocessing']).unsqueeze(0))).softmax(1)[0]

    def predict(self, raw: bytes, view_type='front_screen', image_id=None):
        result = {'image_id': image_id, 'image_sha256': hashlib.sha256(raw).hexdigest(), 'scope': 'image',
                  'finding': 'abstain', 'model_score': None, 'score_type': None,
                  'probabilities': None, 'reason': None, 'model_version': self.manifest['model_version'],
                  'head_sha256': self.manifest['head_sha256'], 'backbone_sha256': self.manifest['backbone_sha256'],
                  'preprocessing_version': self.config['preprocessing']['version'],
                  'dataset_version': self.manifest['dataset_version'],
                  'threshold': self.manifest['confidence_threshold'], 'execution_mode': 'live',
                  'independent_device_verification': False}
        if view_type != 'front_screen':
            return result | {'reason': 'front_screen_view_required'}
        try:
            image = decode_image(raw)
        except ValueError as exc:
            return result | {'reason': str(exc)}
        if is_blank(image):
            return result | {'reason': 'blank_or_uninformative_image'}
        probs = self.probabilities(image)
        idx = int(probs.argmax())
        score = float(probs[idx])
        if score < self.manifest['confidence_threshold']:
            return result | {'reason': 'below_validation_selected_threshold'}
        labels = {v: k for k, v in self.config['label_map'].items()}
        return result | {'finding': labels[idx], 'model_score': score,
                         'score_type': 'softmax_uncalibrated',
                         'probabilities': {labels[i]: float(v) for i, v in enumerate(probs)}}
