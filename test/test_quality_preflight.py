import json
from pathlib import Path
import tempfile
import unittest

from scripts.quality_acceptance_preflight import check
from test.test_purchase_quality import scenario


class QualityPreflightTests(unittest.TestCase):
    def test_unannotated_real_pool_never_unlocks_paid_acceptance(self):
        case, _, _ = scenario()
        case['source_mode'] = 'marketplace_snapshot'
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'cases.json').write_text(json.dumps([case]))
            report = check(root, 'phone', budget={'authorized': 30, 'used': 28, 'remaining': 2})
        self.assertFalse(report['data_ready'])
        self.assertFalse(report['native_run_ready'])
        self.assertFalse(report['needs_new_model_allowance'])
        self.assertEqual(report['planned_profile_default_upper_bound'], 480)
        self.assertEqual(report['model_requests_dispatched'], 0)
        self.assertFalse(report['checks']['independent_labels_present'])

    def test_missing_bundle_is_a_block_not_a_successful_empty_campaign(self):
        with tempfile.TemporaryDirectory() as d:
            report = check(Path(d) / 'missing', 'camera', budget={'authorized': 30, 'used': 28, 'remaining': 2})
        self.assertFalse(report['native_run_ready'])
        self.assertEqual(report['planned_profile_default_upper_bound'], 240)
        self.assertFalse(report['checks']['marketplace_sources_only'])
