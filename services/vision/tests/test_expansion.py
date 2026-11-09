"""Guard the expansion boundary against accidental holdout contamination."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest

from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'services/vision/src')]

from prepare_vision_expansion import combined_manifest, reviewed_additions
from prepare_vision_expansion_v2 import check_partitions, gray_image


def sample(sid, *, split='train', digest='a', pixels='b', dhash='0000000000000000'):
    return {'sample_id': sid, 'split': split, 'sha256': digest * 64,
            'pixel_sha256': pixels * 64, 'label': 'crack', 'dhash64': dhash,
            'dhash_variants': [dhash], 'group_id': sid}


def review(row):
    return {'samples': [{'sample_id': row['sample_id'], 'sha256': row['sha256'],
                         'source_label': row['label'], 'reviewed_label': row['label'],
                         'decision': 'include', 'reason': 'reviewed photograph', 'capture_group': 'new_capture'}],
            'legacy_pair_reviews': [], 'legacy_dhash_review_distance': 10}


class ExpansionTests(unittest.TestCase):
    def test_existing_holdout_pixels_cannot_be_added_under_another_name(self):
        old = sample('heldout', split='test')
        new = sample('renamed', digest='c')
        with self.assertRaisesRegex(ValueError, 'existing photograph'):
            reviewed_additions([new], review(new), [old])

    def test_unresolved_near_match_requires_review_even_with_different_file_hashes(self):
        old = sample('heldout', split='val')
        new = sample('new', digest='c', pixels='d')
        with self.assertRaisesRegex(ValueError, 'unresolved legacy overlap'):
            reviewed_additions([new], review(new), [old])

    def test_false_positive_overlap_review_is_tied_to_both_photograph_checksums(self):
        old = sample('heldout', split='val')
        new = sample('new', digest='c', pixels='d')
        decisions = review(new)
        decisions['legacy_pair_reviews'] = [{'new_sample_id': 'new', 'legacy_sample_id': 'heldout',
            'decision': 'different_photograph', 'new_sha256': new['sha256'], 'legacy_sha256': old['sha256']}]
        result = reviewed_additions([new], decisions, [old])
        self.assertEqual(result[0]['split'], 'train')
        decisions['legacy_pair_reviews'][0]['legacy_sha256'] = 'x' * 64
        with self.assertRaisesRegex(ValueError, 'unresolved legacy overlap'):
            reviewed_additions([new], decisions, [old])

    def test_incomplete_or_changed_review_cannot_silently_accept_new_data(self):
        new = sample('new')
        decisions = review(new)
        for changed in ({**decisions, 'samples': []},
                        {**decisions, 'samples': decisions['samples'] * 2}):
            with self.assertRaisesRegex(ValueError, 'cover every source'):
                reviewed_additions([new], changed, [])
        decisions['samples'][0]['sha256'] = 'x' * 64
        with self.assertRaisesRegex(ValueError, 'checksum'):
            reviewed_additions([new], decisions, [])

    def test_additions_do_not_move_or_relabel_original_validation_and_test(self):
        baseline = {'samples': [sample('v', split='val'), sample('t', split='test', digest='c', pixels='d')]}
        before = copy.deepcopy(baseline)
        new = sample('n', digest='e', pixels='f')
        result = combined_manifest(baseline, [new], 'review')
        self.assertEqual(baseline, before)
        heldout = [r for r in result['samples'] if r['split'] in ('val', 'test')]
        self.assertCountEqual(heldout, baseline['samples'])

    def test_grayscale_is_shared_for_both_labels_and_does_not_edit_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            for label, color in [('crack', (255, 0, 0)), ('no_crack', (0, 255, 0))]:
                path = Path(temporary) / f'{label}.png'
                Image.new('RGB', (64, 64), color).save(path)
                before = path.read_bytes()
                transformed = gray_image(path)
                r, g, b = transformed.split()
                self.assertEqual(r.tobytes(), g.tobytes())
                self.assertEqual(r.tobytes(), b.tobytes())
                self.assertEqual(path.read_bytes(), before)

    def test_conversion_cannot_hide_a_duplicate_between_partitions(self):
        rows = [sample('train'), sample('test', split='test', digest='c')]
        with self.assertRaisesRegex(ValueError, 'pixel_sha256'):
            check_partitions(rows)


if __name__ == '__main__':
    unittest.main()
