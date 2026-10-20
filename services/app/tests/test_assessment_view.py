"""First-pass extracted readings must be visible before evidence qualification."""
import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'services/app/src')]
from inspectbeforebuy_app.assessment_view import assessment_rows


def initial_record():
    return {'observations':[{'field':'battery_capacity_pct','value':100.0,'evidence_id':'photo4-first-pass',
        'image_id':'photo4','association':'unknown','method':'tesseract_eng'}],
        'analysis':{'findings':[{'field':'battery_capacity_pct','label':'Battery capacity','target':90.0,
            'declared_value':None,'observed_value':None,'observed_values':[],
            'requirement_status':'UNKNOWN','evidence_status':'UNKNOWN','basis':'unresolved'}]}}


class AssessmentTableTests(unittest.TestCase):
    def test_first_pass_photo4_appears_with_unknown_reason_and_no_mutation(self):
        record=initial_record();before=copy.deepcopy(record)
        row=assessment_rows(record)[0]
        self.assertEqual(row['Extracted reading'],'100%')
        self.assertIn('Awaiting offered-unit association',row['Evidence qualification'])
        self.assertEqual(row['Qualified reading'],'—')
        self.assertEqual(row['Requirement'],'UNKNOWN')
        self.assertEqual(record,before)

    def test_qualified_first_pass_shows_api_met_or_unmet_immediately(self):
        for target,status in ((90.0,'MET'),(100.0,'MET')):
            record=initial_record();record['observations'][0]['association']='seller_asserted_unit'
            finding=record['analysis']['findings'][0]
            finding.update(target=target,observed_value=100.0,observed_values=[100.0],requirement_status=status,evidence_status='SUPPORTED')
            row=assessment_rows(record)[0]
            self.assertEqual(row['Extracted reading'],'100%')
            self.assertEqual(row['Qualified reading'],'100%')
            self.assertEqual(row['Requirement'],status)
        record['observations'][0]['value']=87.0
        finding.update(observed_value=87.0,observed_values=[87.0],requirement_status='UNMET')
        row=assessment_rows(record)[0]
        self.assertEqual(row['Extracted reading'],'87%');self.assertEqual(row['Requirement'],'UNMET')

    def test_sample_reading_is_visible_without_promoting_it(self):
        record=initial_record();record['observations'][0]['association']='sample'
        row=assessment_rows(record)[0]
        self.assertEqual(row['Extracted reading'],'100%')
        self.assertIn('Sample image',row['Evidence qualification'])
        self.assertEqual(row['Requirement'],'UNKNOWN')

    def test_superseded_readings_do_not_return_to_table(self):
        record=initial_record()
        record['evidence_retractions']=[{'evidence_ids':['photo4-first-pass']}]
        record['observations'].append({**record['observations'][0],'value':87.0,'evidence_id':'replacement'})
        row=assessment_rows(record)[0]
        self.assertEqual(row['Extracted reading'],'87%')
        record['evidence_corrections']=[{'superseded_ids':['replacement']}]
        self.assertEqual(assessment_rows(record)[0]['Extracted reading'],'—')

    def test_conflicting_readings_are_not_hidden_or_collapsed(self):
        record=initial_record()
        record['observations'].append({**record['observations'][0],'value':87.0,'evidence_id':'second-photo'})
        record['analysis']['findings'][0]['evidence_status']='CONFLICTING'
        row=assessment_rows(record)[0]
        self.assertEqual(row['Extracted reading'],'100% / 87%')
        self.assertIn('Conflicting',row['Evidence qualification'])
        self.assertEqual(row['Requirement'],'UNKNOWN')

    def test_classifier_signal_does_not_become_a_qualified_reading(self):
        record=initial_record();record['observations']=[{'field':'visible_crack','value':False,
            'finding':'no_crack','method':'resnet18_classifier','evidence_id':'machine'}]
        record['analysis']['findings'][0].update(field='visible_crack',label='Visible screen cracks',target=False)
        row=assessment_rows(record)[0]
        self.assertIn('provisional model signal',row['Extracted reading'])
        self.assertIn('front-screen review required',row['Evidence qualification'])
        self.assertEqual(row['Qualified reading'],'—');self.assertEqual(row['Requirement'],'UNKNOWN')

    def test_profile_table_uses_the_api_validated_supersession(self):
        record=initial_record()
        record['evidence_corrections']=[{'superseded_ids':['photo4-first-pass']}]
        record['analysis']['findings'][0]['superseded_source_ids']=[]
        self.assertEqual(assessment_rows(record)[0]['Extracted reading'],'100%')
        record['analysis']['findings'][0]['superseded_source_ids']=['photo4-first-pass']
        self.assertEqual(assessment_rows(record)[0]['Extracted reading'],'—')

    def test_zero_and_false_values_remain_visible(self):
        record=initial_record();record['observations'][0]['value']=0.0
        self.assertEqual(assessment_rows(record)[0]['Extracted reading'],'0%')
        record['observations'][0].update(field='visible_crack',value=False,method='buyer_image_review')
        record['analysis']['findings'][0].update(field='visible_crack',target=False)
        self.assertEqual(assessment_rows(record)[0]['Extracted reading'],'False')


if __name__=='__main__': unittest.main()
