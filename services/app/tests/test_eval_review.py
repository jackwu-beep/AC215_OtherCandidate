import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
import sys
sys.path.insert(0, str(ROOT / 'services/api/src'))

from streamlit.testing.v1 import AppTest
from inspectbeforebuy_api.eval10.budget import EvalBudget
from inspectbeforebuy_api.eval10.workspace import image_records, attach_image
from inspectbeforebuy_api.eval10.dataset import load


class EvalReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.budget = EvalBudget(Path(self.temp.name) / 'campaign.sqlite3')
        self.budget.initialize()
        self.env = patch.dict(os.environ, {'IBB_EVAL10_BUDGET_DB': str(self.budget.path),
            'IBB_EVAL10_DATASET': str(ROOT / 'data/eval10/v1/dataset.json')})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def app(self):
        return AppTest.from_file(str(ROOT / 'scripts/review_eval.py'), default_timeout=15).run()

    def test_page_has_all_sixty_cases_and_no_paid_run_control(self):
        app = self.app()
        self.assertFalse(app.exception)
        self.assertEqual([t.label for t in app.tabs], ['数据预览', '图片与检查清单', '结果与费用'])
        self.assertEqual(len(app.selectbox[1].options), 10)
        app.selectbox[0].select('test').run()
        self.assertEqual(len(app.selectbox[1].options), 40)
        self.assertFalse(app.exception)
        self.assertFalse(any('运行' in button.label or '启用' in button.label for button in app.button))
        self.assertEqual(self.budget.status()['requests'], [])

    def test_review_changes_are_persisted_without_changing_gold(self):
        app = self.app()
        next(b for b in app.button if b.label == '标记需要修改').click().run()
        with self.budget.connect() as db:
            row = db.execute('SELECT verdict FROM reviews').fetchone()
        self.assertEqual(row[0], 'needs_change')
        self.assertEqual(load(ROOT / 'data/eval10/v1/dataset.json')['tasks'][0]['expected']['outcome'], 'BUY_READY')

    def test_uploaded_image_can_be_reviewed_and_charge_only_is_unknown(self):
        from io import BytesIO
        from PIL import Image
        stream = BytesIO()
        Image.new('RGB', (50, 70), 'white').save(stream, format='PNG')
        attach_image(self.budget, 'A01', stream.getvalue(), load(ROOT / 'data/eval10/v1/dataset.json'))
        app = self.app()
        next(b for b in app.button if b.label == '图片符合预期').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(image_records(self.budget)['A01']['verdict'], 'approved')
        app.selectbox[2].select('B03').run()
        self.assertFalse(app.exception)
        self.assertEqual(self.budget.status()['requests'], [])
