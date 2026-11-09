"""Deterministic training-only view banks for a controlled frozen-feature trial."""
import random

from PIL import ImageEnhance, ImageOps
import torch
from torch.utils.data import DataLoader, Dataset

from .preprocessing import decode_image, transform

RECIPE = {
    'version': 'mild-photometric-flip-v1',
    'augmented_views_per_original': 2,
    'horizontal_flip_probability': 0.5,
    'brightness_range': [0.85, 1.15],
    'contrast_range': [0.85, 1.15],
    'crop': False, 'rotation': False,
}


def augment(image, *, sample_id, view, seed):
    """Keep the whole screen; use a local RNG independent of loader order."""
    rng = random.Random(f'{RECIPE["version"]}:{seed}:{sample_id}:{view}')
    result = ImageOps.mirror(image) if rng.random() < RECIPE['horizontal_flip_probability'] else image.copy()
    result = ImageEnhance.Brightness(result).enhance(rng.uniform(*RECIPE['brightness_range']))
    return ImageEnhance.Contrast(result).enhance(rng.uniform(*RECIPE['contrast_range']))


class AugmentedImages(Dataset):
    def __init__(self, root, samples, config):
        if any(s['split'] != 'train' for s in samples):
            raise ValueError('augmentation is restricted to the training partition')
        self.root, self.samples, self.config = root, samples, config

    def __len__(self):
        return len(self.samples) * RECIPE['augmented_views_per_original']

    def __getitem__(self, index):
        views = RECIPE['augmented_views_per_original']
        sample, view = self.samples[index // views], index % views
        image = decode_image((self.root / sample['path']).read_bytes(), max_bytes=20 * 1024 * 1024)
        image = augment(image, sample_id=sample['sample_id'], view=view, seed=self.config['seed'])
        return transform(image, self.config['preprocessing']), self.config['label_map'][sample['label']]


@torch.inference_mode()
def augmented_features(backbone, root, samples, config):
    xs, ys = [], []
    for images, labels in DataLoader(AugmentedImages(root, samples, config),
                                      batch_size=config['batch_size'], num_workers=0):
        xs.append(backbone(images))
        ys.append(labels)
    return torch.cat(xs), torch.cat(ys)
