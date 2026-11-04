import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from inspectbeforebuy_api.llm import ModelError
from inspectbeforebuy_api.research_sources import SourceError
from inspectbeforebuy_api.staging import StagingModel
from scripts.check_shopping_controls_live import ClosedSources,ScopedModel,counts
from scripts.run_live_purchase_goals import TrialBudget


class ShoppingAllowanceTests(unittest.TestCase):
    def test_per_candidate_caps_and_total_persist_without_resetting_previous_calls(self):
        with tempfile.TemporaryDirectory() as root:
            prior=TrialBudget(root,{'model':13})
            for _ in range(5):prior.take('model','previous')
            approval_root=Path(root)/'new';approval_root.mkdir()
            caps={role+':'+c:n for c in ('a','b') for role,n in [('planner',3),('reviewer',1)]}
            approval=TrialBudget(approval_root,{'model':8},caps)
            freeze={'goal_id':'goal','requirements_revision':4,'candidates':[{'candidate_id':c} for c in ('a','b')]}
            native=Mock(settings=StagingModel.settings)
            for candidate in ('a','b'):
                packet=[{'role':'user','content':json.dumps({'goal_working_memory':{'goal_id':'goal','requirements_revision':4,'focus_candidate_id':candidate}})}]
                for role,cap in [('planner',3),('reviewer',1)]:
                    model=ScopedModel(native,approval,prior,freeze,role)
                    for _ in range(cap):model.complete(packet)
                    with self.assertRaises(ModelError):model.complete(packet)
            self.assertEqual(native.complete.call_count,8)
            self.assertEqual(counts(prior)['model'],13)
            self.assertEqual(counts(TrialBudget(approval_root,{'model':8},caps))['model'],8)

    def test_wrong_goal_candidate_and_revision_cannot_dispatch(self):
        with tempfile.TemporaryDirectory() as root:
            native=Mock(settings=StagingModel.settings)
            budget=TrialBudget(root,{'model':8})
            model=ScopedModel(native,budget,budget,{'goal_id':'goal','requirements_revision':4,'candidates':[{'candidate_id':'a'}]},'planner')
            for goal,candidate,revision in [('other','a',4),('goal','b',4),('goal','a',5)]:
                with self.assertRaises(ModelError):
                    model.complete([{'role':'user','content':json.dumps({'goal_working_memory':{'goal_id':goal,'requirements_revision':revision,'focus_candidate_id':candidate}})}])
            native.complete.assert_not_called()
            self.assertEqual(counts(budget),{})

    def test_external_research_is_disabled_before_network(self):
        sources=ClosedSources()
        self.assertFalse(any(sources.capabilities().values()))
        for name in ('search_web','search_knowledge','search_community','read_source','read_comments'):
            with self.assertRaises(SourceError):getattr(sources,name)('query')
