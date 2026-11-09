"""Real image transforms and partition boundaries, without cloud access."""
from pathlib import Path
import random
import sys
import unittest

from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'services/vision/src'))
from inspectbeforebuy_vision.augmentation import AugmentedImages, augment


class AugmentationTests(unittest.TestCase):
    def sample(self):
        image = Image.new('RGB', (96, 160))
        image.putdata([(30 + x % 150, 40 + y % 100, 80) for y in range(160) for x in range(96)])
        return image

    def test_transform_reproducible_without_mutating_original_or_global_randomness(self):
        image = self.sample()
        before, rng = image.tobytes(), random.getstate()
        a = augment(image, sample_id='fixture', view=0, seed=42)
        b = augment(image, sample_id='fixture', view=0, seed=42)
        self.assertEqual(a.tobytes(), b.tobytes())
        self.assertNotEqual(a.tobytes(), before)
        self.assertEqual(image.tobytes(), before)
        self.assertEqual(random.getstate(), rng)
        self.assertEqual(a.size, image.size)
        self.assertEqual(a.mode, 'RGB')

    def test_distinct_views_have_distinct_pixels(self):
        image = self.sample()
        self.assertNotEqual(augment(image, sample_id='fixture', view=0, seed=42).tobytes(),
                            augment(image, sample_id='fixture', view=1, seed=42).tobytes())

    def test_validation_and_test_samples_cannot_enter_augmentation_bank(self):
        for part in ('val', 'test'):
            with self.assertRaisesRegex(ValueError, 'training partition'):
                AugmentedImages(ROOT, [{'split': part}], {})


if __name__ == '__main__':
    unittest.main()
