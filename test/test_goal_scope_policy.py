from pathlib import Path
import json
import tempfile
import unittest

from contracts.investigation import PlannerDecision
from inspectbeforebuy_api.investigator import Investigator,assess
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.tracking_store import Store
from test.test_investigator import payload,check,proposal


class GoalScopePolicyTests(unittest.TestCase):
    def test_captured_native_scope_expansion_is_replayed_without_provider_calls(self):
        path=Path(__file__).parent/'fixtures/quality_v2/unanchored-material-plan.json'
        decision=PlannerDecision.model_validate(json.loads(path.read_text())['decision'])
        self.engine.apply(self.record,decision)
        self.assertEqual(assess(self.record)['suitability'],'SUITABLE')
        self.assertEqual(len(self.record['scope_policy_notes']),3)
        self.assertTrue(all(c['importance']=='preferred' for c in self.record['checks'].values() if not c['requirement_id']))

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.engine=Investigator(Store(Path(self.temp.name),database_url=''),sources=FixtureSources([]))
        self.record=self.engine.repo.create(payload(),'scope',metadata={'purchase_goal_id':'scope-goal'})
        self.apply(check())

    def tearDown(self):self.temp.cleanup()

    def apply(self,*checks):
        self.engine.apply(self.record,PlannerDecision.model_validate(proposal(checks=list(checks))))

    def test_unanchored_new_category_risk_is_visible_without_blocking_a_qualified_goal(self):
        self.apply(check('generic_ownership_risk',None))
        result=assess(self.record)
        row=next(r for r in result['findings'] if r['attribute']=='generic_ownership_risk')
        self.assertEqual(row['importance'],'preferred')
        self.assertEqual(result['suitability'],'SUITABLE')
        self.assertEqual(self.record['scope_policy_notes'][0]['attribute'],'generic_ownership_risk')

    def test_source_grounded_material_risk_remains_blocking(self):
        self.record['evidence'].append({'evidence_id':'fault-report','attribute':'screen_intact','value':False,
            'kind':'observation','text':'The offered camera screen is visibly cracked and its touch input fails.',
            'subject':'unit-a','time':'current','certainty':'asserted'})
        row=check('screen_intact',None);row.update(source_ids=['fault-report'],origin='source',expected_boolean=True)
        self.apply(row)
        self.assertEqual(assess(self.record)['suitability'],'UNSUITABLE')
        self.assertEqual(next(c for c in self.record['checks'].values() if c['attribute']=='screen_intact')['importance'],'material')

    def test_existing_material_check_and_explicit_buyer_predicate_are_never_relaxed(self):
        row=check('existing_material',None);self.record.pop('purchase_goal_id');self.apply(row)
        self.record['purchase_goal_id']='scope-goal';self.apply(row)
        self.assertEqual(next(c for c in self.record['checks'].values() if c['attribute']=='existing_material')['importance'],'material')
        self.assertEqual(assess(self.record)['suitability'],'INSUFFICIENTLY_VERIFIED')
        with self.assertRaisesRegex(ValueError,'requirement_changed'):
            self.apply({**check(),'importance':'preferred'})

    def test_buyer_anchored_additional_constraint_is_still_material(self):
        self.record['intent']['use']+=' Clean ownership is essential.'
        row=check('ownership_clear',None);row.update(origin='buyer',buyer_quote='Clean ownership is essential')
        self.apply(row)
        self.assertEqual(next(c for c in self.record['checks'].values() if c['attribute']=='ownership_clear')['importance'],'material')
