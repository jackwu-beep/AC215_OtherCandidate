import os
import json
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
        self.assertEqual([t.label for t in app.tabs], ['数据预览', '图片与检查清单', '筛选与等待日志', '结果与费用'])
        self.assertEqual(len(app.selectbox[1].options), 10)
        app.selectbox[0].select('test').run()
        self.assertEqual(len(app.selectbox[1].options), 40)
        self.assertFalse(app.exception)
        self.assertFalse(any('运行' in button.label or '启用' in button.label for button in app.button))
        self.assertEqual(self.budget.status()['requests'], [])

    def test_partial_tab_handles_missing_tables_without_model_requests(self):
        with patch('inspectbeforebuy_api.llm.JsonModel.complete', side_effect=AssertionError('page_must_not_call_model')):
            app = self.app()
        self.assertFalse(app.exception)
        self.assertTrue(any('尚无阶段运行' in item.value for item in app.info))
        self.assertEqual(self.budget.status()['requests'], [])
        with self.budget.connect() as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='partial_runs'").fetchone())

    def test_partial_tab_shows_saved_waiting_states_and_ordered_events(self):
        with self.budget.connect() as db:
            db.executescript('''
                CREATE TABLE partial_runs(identity TEXT PRIMARY KEY,task_id TEXT,goal_id TEXT,state TEXT,payload TEXT,updated REAL);
                CREATE TABLE partial_events(id INTEGER PRIMARY KEY,run_id TEXT,task_id TEXT,virtual_minute INTEGER,kind TEXT,payload TEXT,created REAL);
            ''')
            db.execute('INSERT INTO partial_runs VALUES(?,?,?,?,?,?)',
                ('r1', 'T016', 'goal1', 'WAITING_ASSET', json.dumps({'virtual_minute': 15,
                    'waiting_assets': ['A02'], 'model_requests': 2, 'candidates': ['candidate-a']}), 1))
            db.execute('INSERT INTO partial_runs VALUES(?,?,?,?,?,?)',
                ('r2', 'T021', 'goal2', 'WAITING_SELLER', json.dumps({'virtual_minute': 360,
                    'waiting_assets': [], 'model_requests': []}), 2))
            db.execute('INSERT INTO partial_events VALUES(?,?,?,?,?,?,?)',
                (2, 'r1', 'T016', 15, 'photo_requested', json.dumps({'text': '请发电池截图'}), 2))
            db.execute('INSERT INTO partial_events VALUES(?,?,?,?,?,?,?)',
                (1, 'r1', 'T016', 0, 'candidate_screened', json.dumps({'candidate': 'candidate-a', 'text': '已筛选候选'}), 1))
        with patch('inspectbeforebuy_api.llm.JsonModel.complete', side_effect=AssertionError('page_must_not_call_model')):
            app = self.app()
            next(s for s in app.selectbox if s.label == '查看阶段日志').select('r1').run()
        self.assertFalse(app.exception)
        table = next(frame.value for frame in app.dataframe if '状态' in frame.value.columns)
        self.assertEqual(set(table['状态']), {'WAITING_ASSET', 'WAITING_SELLER'})
        timeline = next(frame.value for frame in app.dataframe if '事件' in frame.value.columns)
        self.assertEqual(list(timeline['事件']), ['candidate_screened', 'photo_requested'])
        self.assertEqual(list(timeline['虚拟分钟']), [0, 15])
        self.assertTrue(any('阶段结果不计入完整采购成功率' in item.value for item in app.markdown))
        self.assertFalse(any('运行' in button.label or '启用' in button.label for button in app.button))
        self.assertEqual(self.budget.status()['requests'], [])

    def test_review_changes_are_persisted_without_changing_gold(self):
        app = self.app()
        next(b for b in app.button if b.label == '标记需要修改').click().run()
        with self.budget.connect() as db:
            row = db.execute('SELECT verdict FROM reviews').fetchone()
        self.assertEqual(row[0], 'needs_change')
        self.assertEqual(load(ROOT / 'data/eval10/v1/dataset.json')['tasks'][0]['expected']['outcome'], 'BUY_READY')

    def test_reviewed_buy_advice_shows_price_and_attempt_without_provider_calls(self):
        from inspectbeforebuy_api.eval10.partial import PartialRunner
        from inspectbeforebuy_api.staging import StagingModel
        data = load(ROOT / 'data/eval10/v1/dataset.json')
        runner = PartialRunner(self.budget, data, attempt='screen-claim-v4')
        runner.advance('D001', [StagingModel()] * 3)
        with patch('inspectbeforebuy_api.llm.JsonModel.complete', side_effect=AssertionError('page_must_not_call_model')):
            app = self.app()
        self.assertFalse(app.exception)
        self.assertTrue(any('已复核的候选满足全部购买条件' in item.value for item in app.success))
        advice = next(frame.value for frame in app.dataframe if '推荐候选' in frame.value.columns)
        self.assertEqual(list(advice['推荐候选']), ['d001-a', 'd001-b'])
        self.assertEqual(list(advice['税前含运费']), ['$155.00', '$175.00'])
        runs = next(frame.value for frame in app.dataframe if '批次' in frame.value.columns)
        self.assertEqual(list(runs['批次']), ['screen-claim-v4'])
        self.assertEqual(self.budget.status()['requests'], [])

    def test_failed_candidate_is_excluded_from_advice_and_shows_review_reason(self):
        from inspectbeforebuy_api.eval10.partial import PartialRunner
        from inspectbeforebuy_api.staging import StagingModel
        from inspectbeforebuy_api.llm import ModelError
        class FailOnce(StagingModel):
            calls = 0
            def complete(self, messages):
                self.calls += 1
                if self.calls == 1:
                    raise ModelError('model_output_invalid')
                return super().complete(messages)
        data = load(ROOT / 'data/eval10/v1/dataset.json')
        runner = PartialRunner(self.budget, data, attempt='failed-candidate')
        runner.advance('D001', [StagingModel(), FailOnce(), StagingModel()])
        app = self.app()
        self.assertFalse(app.exception)
        advice = next(frame.value for frame in app.dataframe if '推荐候选' in frame.value.columns)
        self.assertEqual(list(advice['推荐候选']), ['d001-b'])
        self.assertTrue(any('分析未完成，需要复核：model_output_invalid' in item.value for item in app.markdown))
        self.assertEqual(self.budget.status()['requests'], [])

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

    def test_price_verification_stop_and_blocked_messages_are_visible(self):
        from inspectbeforebuy_api.eval10.development import DevelopmentRunner
        from inspectbeforebuy_api.staging import StagingModel
        data = load(ROOT / 'data/eval10/v1/dataset.json')
        runner = DevelopmentRunner(self.budget, data, attempt='development-completion-v1')
        runner.advance('D003', [StagingModel()] * 3)
        with patch('inspectbeforebuy_api.llm.JsonModel.complete', side_effect=AssertionError('page_must_not_call_model')):
            app = self.app()
        self.assertFalse(app.exception)
        self.assertTrue(any('停止结论' in item.value for item in app.subheader))
        self.assertTrue(any('卖家报价未在当前 listing 生效' in item.value for item in app.success))
        table = next(frame.value for frame in app.dataframe if '议价结果' in frame.value.columns)
        self.assertEqual(set(table['下一步']), {'停止沟通，等待核实可执行价格'})
        self.assertTrue(any('价格讨论结束后新增消息：0；重复议价请求已拦截：2' in item.value for item in app.caption))
        self.assertEqual(self.budget.status()['requests'], [])

    def test_failed_observation_shows_a_rejection_instead_of_requesting_confirmation(self):
        from inspectbeforebuy_api.eval10.development import DevelopmentRunner
        from inspectbeforebuy_api.eval10.workspace import review_image
        from inspectbeforebuy_api.staging import StagingModel
        data = load(ROOT / 'data/eval10/v1/dataset.json')
        for asset in ('A02', 'A04'):
            attach_image(self.budget, asset, (ROOT / 'data/eval10/generated' / (asset + '.png')).read_bytes(), data)
            review_image(self.budget, asset, 'approved', 'fixture')
        runner = DevelopmentRunner(self.budget, data, attempt='image-fixes-v1')
        runner.advance('D007', [StagingModel()] * 3)
        with patch('inspectbeforebuy_api.llm.JsonModel.complete', side_effect=AssertionError('page_must_not_call_model')):
            app = self.app()
        self.assertFalse(app.exception)
        self.assertTrue(any('d007-a：已排除：电池健康度不满足购买条件' in item.value for item in app.markdown))
        advice = next(frame.value for frame in app.dataframe if '推荐候选' in frame.value.columns)
        self.assertEqual(list(advice['推荐候选']), ['d007-b'])
        self.assertEqual(self.budget.status()['requests'], [])
