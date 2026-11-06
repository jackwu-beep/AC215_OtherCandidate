import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from contracts.purchase_quality import QualityCase
from inspectbeforebuy_api.ebay import EbaySettings
from inspectbeforebuy_api.simulation.quality_bundle import annotation_csv, freeze_bundle, load_bundle, merge_annotations, sha256, validate_splits
from inspectbeforebuy_api.simulation.quality_capture import CaptureMarket
from test.test_purchase_quality import scenario


class QualityBundleTests(unittest.TestCase):
    def remote(self,attribute='battery_health_pct',value=93,subject='good',kind='observation',reviewed=True):
        return {'candidate_id':'good','source_id':'remote-battery','available_after_seconds':0,'action':'ask_seller',
            'artifact_sha256':'a'*64,'artifact_file':'battery.png','binding_reviewed':reviewed,
            'observations':[{'evidence_id':'battery-proof','attribute':attribute,'value':value,'kind':kind,
                'subject':subject,'text':'Reviewed exact offered unit screenshot shows '+str(value)+'%',
                'time':'current','certainty':'asserted'}]}

    def physical_sheets(self):
        case,sheets=self.sheets()
        case['requirements'].append({'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':'observation'})
        for sheet in sheets:
            sheet['labels']=[sheet['labels'][0]]
            sheet['labels'][0]['source_ids'].append('remote-battery')
        case['candidates']=case['candidates'][:1]
        return case,sheets

    def test_attributable_remote_screenshot_can_support_a_positive_without_an_onsite_action(self):
        case,sheets=self.physical_sheets();case['evidence_schedule']=[self.remote()]
        gold=merge_annotations(case,sheets)
        self.assertEqual(gold['labels'][0]['eligibility'],'PASS')

    def test_wrong_unit_seller_claim_unreviewed_binding_and_below_threshold_cannot_pass(self):
        for change in ({'subject':'another-unit'},{'kind':'seller_statement'},{'reviewed':False},{'value':89}):
            case,sheets=self.physical_sheets();case['evidence_schedule']=[self.remote(**change)]
            with self.subTest(change=change),self.assertRaisesRegex(ValueError,'actual_unit'):
                merge_annotations(case,sheets)

    def test_every_observation_attribute_and_evidence_deadline_must_be_satisfied(self):
        case,sheets=self.physical_sheets();case['evidence_schedule']=[self.remote()]
        case['requirements'].append({'requirement_id':'storage','attribute':'storage_gb','operator':'gte','target':128,'evidence_kind':'observation'})
        with self.assertRaisesRegex(ValueError,'storage_gb'):merge_annotations(case,sheets)
        case,sheets=self.physical_sheets();event=self.remote();event['available_after_seconds']=case['deadline_seconds']+1
        case['evidence_schedule']=[event]
        with self.assertRaisesRegex(ValueError,'actual_unit'):merge_annotations(case,sheets)

    def sheets(self):
        case, gold, _ = scenario()
        return case, [{'case_id': case['case_id'], 'annotator_id': i, 'attests_independent': True,
            'labels': [{**r, 'source_ids': ['listing:' + r['candidate_id']] if r['source_ids'] else []} for r in gold['labels']]} for i in ('human-a', 'human-b')]

    def test_two_independent_sheets_and_full_pool_are_required(self):
        case, sheets = self.sheets()
        gold = merge_annotations(case, sheets)
        self.assertEqual(len(gold['labels']), 4)
        for bad in ([sheets[0]], [sheets[0], sheets[0]]):
            with self.assertRaises(ValueError):
                merge_annotations(case, bad)
        with self.assertRaises(ValueError):
            merge_annotations(case, sheets, developer_ids=['human-a'])
        sheets[0]['labels'].pop()
        with self.assertRaises(ValueError):
            merge_annotations(case, sheets)

    def test_disagreement_cannot_be_silently_averaged_or_self_adjudicated(self):
        case, sheets = self.sheets()
        sheets[1]['labels'][0]['value_grade'] = 2
        with self.assertRaisesRegex(ValueError, 'unresolved'):
            merge_annotations(case, sheets)
        adjudication = {**sheets[0], 'annotator_id': 'human-c'}
        gold = merge_annotations(case, sheets, adjudication=adjudication)
        self.assertEqual(gold['disputed_candidate_ids'], ['good'])
        with self.assertRaises(ValueError):
            merge_annotations(case, sheets, adjudication=sheets[0])

    def test_listing_or_unknown_source_cannot_prove_physical_requirement(self):
        case, sheets = self.sheets()
        case['requirements'].append({'requirement_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 90, 'evidence_kind': 'observation'})
        with self.assertRaisesRegex(ValueError, 'actual_unit'):
            merge_annotations(case, sheets)
        case, sheets = self.sheets()
        sheets[0]['labels'][0]['source_ids'] = ['invented-observation']
        with self.assertRaisesRegex(ValueError, 'source_unknown'):
            merge_annotations(case, sheets)

    def test_listing_and_seller_groups_cannot_leak_between_splits(self):
        case, _, _ = scenario()
        other = copy.deepcopy(case)
        other.update(case_id='other', split='development')
        with self.assertRaises(ValueError):
            validate_splits([case, other])
        for c in other['candidates']:
            c['candidate_id'] += '-other'
        with self.assertRaisesRegex(ValueError, 'seller_leak'):
            validate_splits([case, other])

    def test_templates_contain_ids_but_no_gold_answers(self):
        case, _, _ = scenario()
        value = annotation_csv(case)
        self.assertIn('value_grade', value)
        self.assertNotIn('PASS', value)
        self.assertNotIn('Independent actual-unit', value)

    def test_frozen_artifacts_code_and_gold_are_verified_and_hidden_from_public_loader(self):
        case, sheets = self.sheets()
        gold = merge_annotations(case, sheets)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for c in case['candidates']:
                data = json.dumps({'item': {'item_id': c['candidate_id']}}).encode()
                (root / c['snapshot_file']).write_bytes(data)
                c['snapshot_sha256'] = sha256(data)
            (root / 'code/contracts').mkdir(parents=True)
            (root / 'code/contracts/check.py').write_text('value = 1\n')
            frozen = root / 'frozen'
            freeze_bundle(root, frozen, [case], [gold], code_root=root / 'code')
            public, manifest = load_bundle(frozen)
            self.assertEqual(public, [QualityCase.model_validate(case).model_dump()])
            self.assertNotIn('labels', json.dumps(public))
            (frozen / 'private/gold.json').write_text('tampered')
            load_bundle(frozen)
            with self.assertRaisesRegex(ValueError, 'bundle_changed'):
                load_bundle(frozen, private=True)
            (root / 'code/contracts/check.py').write_text('value = 2\n')
            with self.assertRaisesRegex(ValueError, 'code_changed'):
                load_bundle(frozen, code_root=root / 'code')
            (frozen / 'public/good.json').write_text('tampered')
            with self.assertRaisesRegex(ValueError, 'bundle_changed'):
                load_bundle(frozen)

    def test_capture_http_cap_counts_token_calls_and_does_not_save_tokens(self):
        with tempfile.TemporaryDirectory() as d:
            transport = httpx.MockTransport(lambda request: httpx.Response(200, json={'access_token': 'secret-test-token', 'expires_in': 3600}))
            market = CaptureMarket(d, 1, settings=EbaySettings('id', 'secret'), transport=transport)
            self.assertEqual(market.token(), 'secret-test-token')
            with self.assertRaisesRegex(ValueError, 'budget_exhausted'):
                market.search('used phone')
            data = (Path(d) / 'capture-receipts.json').read_text()
            self.assertNotIn('secret-test-token', data)
            self.assertNotIn('Authorization', data)
            self.assertEqual(len(json.loads(data)['requests']), 1)
            with self.assertRaisesRegex(ValueError, 'immutable'):
                CaptureMarket(d, 2, settings=EbaySettings('id', 'secret'), transport=transport)
