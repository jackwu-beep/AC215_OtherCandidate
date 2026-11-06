import csv
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from inspectbeforebuy_api.simulation.quality_bundle import sha256
from inspectbeforebuy_api.simulation.quality_review import load_snapshot,prices
from scripts.prepare_chinese_goal_review import prepare
from test.test_purchase_quality import scenario


class PriceReviewTests(unittest.TestCase):
    def test_new_campaign_exports_revision_one_outputs_without_old_memory_scenario_text(self):
        from test.test_quality_run import pool
        from inspectbeforebuy_api.simulation.quality_run import run_case
        from inspectbeforebuy_api.staging import StagingModel
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);case,_=pool(root,'phone');(root/'cases.json').write_text(json.dumps([case]))
            campaign=root/'campaign';model=StagingModel()
            run_case(root,case,campaign/case['case_id'],{r:model for r in ('goal','planner','reviewer')})
            (campaign/'execution.json').write_text(json.dumps({'scope':'This exact phone campaign'}))
            prepare(root,campaign,root/'packet')
            outputs=json.loads((root/'packet/03_真实模型原始输出.json').read_text())
            self.assertGreater(len(outputs),0)
            self.assertTrue(all(r['要求版本']==1 for r in outputs))
            text=(root/'packet/03_模型流程输出与评审.html').read_text()
            self.assertIn('This exact phone campaign',text)
            self.assertNotIn('200→180',text)

    def test_remote_media_is_in_the_review_archive_and_hash_manifest(self):
        from test.test_quality_run import pool
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);case,_=pool(root,'phone');(root/'cases.json').write_text(json.dumps([case]))
            result=prepare(root,root/'no-native-run',root/'packet')
            manifest=json.loads((root/'packet/manifest.json').read_text())
            assets=[p for p in manifest['files'] if p.startswith('assets/')]
            self.assertEqual(len(assets),1)
            with zipfile.ZipFile(result['archive']) as archive:self.assertIn(assets[0],archive.namelist())
            self.assertIn('remote-report',(root/'packet/01_原始候选_先独立判断.html').read_text())

    def snapshot(self,amount=20999,shipping=None,sale='fixed_price',currency='USD'):
        return {'item':{'item_id':'good','title':'Phone 128GB','description':'Original seller description',
            'listing_facts':{'item_price':{'amount_minor':amount,'currency':currency},'shipping_price':shipping,
            'sale_type':sale,'storage_gb':128}},'raw':{'itemWebUrl':'https://www.ebay.com/itm/123456789012',
            'returnTerms':{'returnsAccepted':False},'localizedAspects':[{'name':'Seller Warranty','value':'90 Days'}]},
            'fetched_at':'2026-11-06T00:00:00+00:00'}

    def test_known_item_price_remains_visible_when_shipping_and_total_are_unknown(self):
        value=prices(self.snapshot())
        self.assertEqual(value['item_price_display'],'USD 209.99')
        self.assertEqual(value['shipping_display'],'未知')
        self.assertEqual(value['before_tax_total_display'],'未知')
        self.assertEqual(value['known_lower_bound_display'],'USD 209.99')

    def test_zero_shipping_is_not_missing_and_auction_is_not_a_final_price(self):
        free={'amount_minor':0,'currency':'USD'}
        self.assertEqual(prices(self.snapshot(0,free))['before_tax_total_display'],'USD 0.00')
        auction=prices(self.snapshot(21250,{'amount_minor':1200,'currency':'USD'},'auction'))
        self.assertEqual(auction['known_lower_bound_display'],'USD 224.50')
        self.assertIsNone(auction['before_tax_total'])
        self.assertIn('竞拍',auction['sale_type_display'])

    def test_mixed_currencies_are_not_added_or_silently_converted(self):
        value=prices(self.snapshot(shipping={'amount_minor':1200,'currency':'EUR'}))
        self.assertIsNone(value['before_tax_total'])
        self.assertEqual(value['known_lower_bound_display'],'USD 209.99')
        self.assertIn('不能直接相加',value['currency_status'])

    def test_html_csv_and_source_json_all_include_original_price_and_sale_type(self):
        case,_,_=scenario();case['candidates']=case['candidates'][:1]
        case['request']='A phone with 128GB, at most USD 200 before tax'
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);snapshot=self.snapshot();data=json.dumps(snapshot).encode()
            (root/'good.json').write_bytes(data);case['candidates'][0]['snapshot_sha256']=sha256(data)
            (root/'cases.json').write_text(json.dumps([case]))
            result=prepare(root,root/'no-native-run',root/'packet')
            self.assertEqual(result['real_candidates'],1)
            html=(root/'packet/01_原始候选_先独立判断.html').read_text()
            self.assertIn('USD 209.99',html)
            self.assertNotIn('初筛结果',html)
            self.assertNotIn('40 个',html)
            with (root/'packet/02_规则初筛输出.csv').open(encoding='utf-8-sig') as stream:
                row=next(csv.DictReader(stream))
            self.assertEqual(row['商品单价或当前报价'],'USD 209.99')
            self.assertIn('budget',row['初筛结果'])
            records=json.loads((root/'packet/01_来源与价格证据.json').read_text())
            self.assertEqual(records[0]['price_evidence']['item_price']['amount_minor'],20999)
            buyer=(root/'packet/00_先看这页_中文买家版.html').read_text()
            self.assertIn('USD 209.99',buyer)
            self.assertIn('https://www.ebay.com/itm/123456789012',buyer)
            self.assertIn('target="_blank"',buyer)
            self.assertIn('抓取时',buyer)
            self.assertIn('值得／不值得／不确定',buyer)
            self.assertIn('卖家标注不接受退货',buyer)
            self.assertIn('Seller Warranty',buyer)
            self.assertIn('90 Days',buyer)
            self.assertNotIn('初筛结果',buyer)
            self.assertNotIn('SUITABLE',buyer)
            self.assertTrue((root/'packet/给评审填写.csv').exists())
            with self.assertRaises(FileExistsError):prepare(root,root/'no-native-run',root/'packet')

    def test_tampered_snapshot_cannot_be_exported_as_original_evidence(self):
        case,_,_=scenario();candidate=case['candidates'][0]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory)/'good.json').write_text(json.dumps(self.snapshot()))
            with self.assertRaisesRegex(ValueError,'snapshot_changed'):load_snapshot(directory,candidate)
