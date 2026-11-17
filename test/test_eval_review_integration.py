import unittest
from unittest.mock import patch

from inspectbeforebuy_api.eval10.dataset import load
from inspectbeforebuy_api.eval10.workspace import attach_image
from services.app.tests.test_eval_review import EvalReviewFixture, ROOT


class EvalReviewIntegrationTests(EvalReviewFixture, unittest.TestCase):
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
