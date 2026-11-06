import copy
import json
from pathlib import Path
import tempfile
import unittest

from contracts.purchase_quality import QualityCase,QualityGold
from inspectbeforebuy_api.ebay import normalize_item
from inspectbeforebuy_api.simulation.quality import evaluate
from inspectbeforebuy_api.simulation.quality_bundle import sha256
from inspectbeforebuy_api.simulation.quality_run import run_case
from inspectbeforebuy_api.staging import StagingModel
from test.test_purchase_goal_worker import MarketFixture


class CapturingModel(StagingModel):
    def __init__(self):self.packets=[];self.outputs=[]

    def complete(self,messages):
        self.packets.append(copy.deepcopy(messages))
        result=super().complete(messages);self.outputs.append(copy.deepcopy(result.data));return result


def pool(root,category):
    market=MarketFixture((160,190,250));candidates=[]
    for n,(identity,snapshot) in enumerate(market.items.items()):
        raw=snapshot['raw'];raw['title']=('Used phone 256GB ' if category=='phone' else 'Used camera body ')+str(n)
        raw['localizedAspects']=[{'name':'Storage Capacity','value':'256 GB'}] if category=='phone' else []
        snapshot['item']=normalize_item(raw)
        data=json.dumps(snapshot).encode();name=str(n)+'.json';(root/name).write_bytes(data)
        candidates.append({'candidate_id':identity,'snapshot_sha256':sha256(data),'seller_group':'seller-'+str(n),'snapshot_file':name})
    attr,value,target=('battery_health_pct',93,90) if category=='phone' else ('shutter_count',12000,20000)
    first=candidates[0]['candidate_id']
    evidence={'evidence_id':'reviewed-remote-proof','attribute':attr,'value':value,'kind':'observation',
        'text':'Synthetic reviewed offered-unit remote report shows '+str(value),
        'subject':first,'time':'current','certainty':'asserted'}
    data=json.dumps(evidence).encode();(root/'remote-proof.json').write_bytes(data)
    requirements=[{'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':200,'evidence_kind':'seller_statement'},
        {'requirement_id':'physical','attribute':attr,'operator':'gte' if category=='phone' else 'lte','target':target,'evidence_kind':'observation'}]
    if category=='phone':requirements.append({'requirement_id':'storage','attribute':'storage_gb','operator':'eq','target':256,'evidence_kind':'seller_statement'})
    case=QualityCase(case_id=category+'-positive',category=category,split='test',source_mode='synthetic',
        collected_at='2026-11-06T00:00:00+00:00',request='A '+category+' at most USD 200 before tax',
        requirements=requirements,budget_scope='before_tax',deadline_seconds=259200,
        limits={'model_requests':12,'candidate_details':8,'investigations':2},candidates=candidates,
        evidence_schedule=[{'candidate_id':first,'source_id':'remote-report','action':'read_source',
            'artifact_file':'remote-proof.json','artifact_sha256':sha256(data),'available_after_seconds':0,
            'binding_reviewed':True,'observations':[evidence]}]).model_dump()
    labels=[{'candidate_id':c['candidate_id'],'eligibility':'PASS' if n==0 else 'UNKNOWN' if n==1 else 'FAIL',
        'worth_investigating':n<2,'value_grade':3 if n==0 else None if n==1 else 0,
        'source_ids':['remote-report'] if n==0 else [] if n==1 else ['listing:'+c['candidate_id']],
        'reason':'Synthetic independent oracle for a positive, a missing-proof candidate and an overbudget negative'} for n,c in enumerate(candidates)]
    gold=QualityGold(case_id=case['case_id'],annotator_ids=['fixture-a','fixture-b'],labels=labels).model_dump()
    return case,gold


class QualityExecutionTests(unittest.TestCase):
    def test_explicit_eighty_nine_percent_is_excluded_before_any_candidate_model_call(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);case,_=pool(root,'phone');case['evidence_schedule']=[]
            path=root/'0.json';snapshot=json.loads(path.read_text())
            snapshot['item']['title']='Used phone 256GB 89% Battery Health'
            snapshot['raw']['title']=snapshot['item']['title']
            data=json.dumps(snapshot).encode();path.write_bytes(data);case['candidates'][0]['snapshot_sha256']=sha256(data)
            model=CapturingModel();trace,_,_=run_case(root,case,root/'run',{r:model for r in ('goal','planner','reviewer')})
            identity=case['candidates'][0]['candidate_id']
            self.assertNotIn(identity,trace['investigated'])
            self.assertIn('89',trace['screening_exclusions'][identity])

    def test_phone_and_camera_positive_recommendations_pass_the_actual_worker_and_scorer(self):
        for category in ('phone','camera'):
            with self.subTest(category=category),tempfile.TemporaryDirectory() as directory:
                root=Path(directory);case,gold=pool(root,category);model=CapturingModel()
                (root/'private').mkdir();(root/'private/gold.json').write_text('SECRET_ORACLE_NOT_FOR_MODEL')
                trace,state,_=run_case(root,case,root/'run',{r:model for r in ('goal','planner','reviewer')})
                report=evaluate([case],[gold],[trace])
                self.assertTrue(report['passed'],report)
                self.assertEqual(trace['recommended'],[case['candidates'][0]['candidate_id']])
                self.assertEqual(report['summary']['screening_recall_micro'],1)
                self.assertEqual(report['summary']['recommendation_recall_micro'],1)
                self.assertEqual(report['summary']['supported_precision'],1)
                self.assertEqual(report['summary']['ndcg_at_3'],1)
                packets=json.dumps(model.packets)
                self.assertNotIn('SECRET_ORACLE_NOT_FOR_MODEL',packets)
                self.assertNotIn('value_grade',packets)
                self.assertEqual(len(trace['investigated']),2)
                self.assertLessEqual(trace['model_requests'],case['limits']['model_requests'])
                if category=='phone':
                    positive_outputs=[output for packet,output in zip(model.packets,model.outputs)
                        if json.loads(packet[-1]['content']).get('product',{}).get('subject')==case['candidates'][0]['candidate_id']]
                    self.assertTrue(positive_outputs)
                    self.assertFalse([action for output in positive_outputs for action in output.get('actions',[]) if action['tool']=='prepare_seller_question'])
                    for output in model.outputs:
                        for action in output.get('actions',[]):
                            if action['tool']=='prepare_seller_question':
                                self.assertNotIn('storage_gb',action['params']['check_attributes'])
                    for candidate in state['candidates']:
                        if candidate.get('case_id'):
                            self.assertEqual(candidate['listing_assessment']['claims']['storage_gb']['value'],256)

    def test_without_remote_proof_no_positive_is_fabricated(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);case,gold=pool(root,'phone');case['evidence_schedule']=[];model=StagingModel()
            trace,_,_=run_case(root,case,root/'run',{r:model for r in ('goal','planner','reviewer')})
            report=evaluate([case],[gold],[trace])
            self.assertEqual(trace['recommended'],[])
            self.assertEqual(report['summary']['recommendation_recall_micro'],0)
            self.assertFalse(report['passed'])

    def test_changed_remote_artifact_fails_before_any_model_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);case,_=pool(root,'phone');(root/'remote-proof.json').write_text('wrong proof')
            model=CapturingModel()
            with self.assertRaisesRegex(ValueError,'artifact_changed'):
                run_case(root,case,root/'run',{r:model for r in ('goal','planner','reviewer')})
            self.assertEqual(model.packets,[])
