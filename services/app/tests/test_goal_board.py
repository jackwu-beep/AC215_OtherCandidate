import unittest

from inspectbeforebuy_app.goal_board import presentation, image_source, evidence_value, suggest_query, analysis_error_message,display_label


class GoalBoardTests(unittest.TestCase):
    def test_all_supported_product_fields_have_human_labels(self):
        for attr,label in [('memory_gb','RAM'),('video_memory_gb','Graphics memory'),('cpu_model','Processor'),('lens_mount','Lens mount'),('lens_included','Lens included')]:
            self.assertEqual(display_label(attr),label)

    def test_accepted_exception_remains_distinct_from_purchase_approval(self):
        candidate={'candidate_id':'one','accepted_exceptions':[{'attribute':'battery_health_pct'}]}
        card=presentation({'recommendations':[]},candidate)
        self.assertEqual(card['label'],'Exception accepted · evidence needed')
        self.assertFalse(card['recommended'])
        self.assertEqual(presentation({'recommendations':['one']},candidate)['label'],'Ready with your accepted exception')

    def test_model_allowance_errors_explain_the_block_instead_of_requesting_another_analysis(self):
        for code,scope in [('architecture_provider_budget_exhausted','local test'),
            ('daily_goal_model_budget_exhausted','daily'),('goal_model_budget_exhausted','purchase goal')]:
            message=analysis_error_message(code)
            self.assertIn(scope,message)
            self.assertIn('allowance',message)
            self.assertNotIn('another pass',message)
        self.assertIn('another pass',analysis_error_message('model_response_invalid'))

    def test_failed_requirement_is_not_presented_as_missing_evidence(self):
        goal={'recommendations':[],'requirements':[{'attribute':'battery_health_pct'}]}
        candidate={'candidate_id':'one','case_id':'case','result_fresh':True}
        record={'result':{'suitability':'UNSUITABLE','findings':[{'attribute':'battery_health_pct','requirement_status':'UNMET'}]}}
        card=presentation(goal,candidate,record)
        self.assertTrue(card['rejected'])
        self.assertEqual(card['attention'],'Does not meet: Battery health')

    def test_listing_aspects_and_latest_seller_questions_are_visible_without_becoming_verified(self):
        goal={'recommendations':[],'requirements':[{'attribute':'model'}]}
        candidate={'candidate_id':'one','case_id':'case','snapshot':{'item':{'aspects':[{'name':'Model','value':'Nikon Z6 II'}]}}}
        record={'product':{'subject':'unit'},'pending_tasks':[{'kind':'seller_contact','status':'PENDING','check_ids':['count']}],
            'result':{'findings':[{'check_id':'count','attribute':'shutter_count','requirement_status':'UNKNOWN'}]}}
        card=presentation(goal,candidate,record)
        self.assertEqual(card['facts'][0]['value'],('Nikon Z6 II','Listing claim'))
        self.assertEqual(card['attention'],'Ask seller: Shutter count')
        self.assertFalse(card['recommended'])
    def test_query_suggestions_keep_product_words_and_card_shows_real_work(self):
        for text,wanted in [('sony a7c2','sony a7c2'),('I want to buy Nikon Z6 II with low shutter count','Nikon Z6 II'),
                ('我想买二手耳机，预算还没定','二手耳机'),('a used sewing machine at most USD 200','a used sewing machine')]:
            self.assertEqual(suggest_query(text),wanted)
        candidate={'candidate_id':'one','source_mode':'live_marketplace','display_item':{'listing_facts':{'item_price':{'amount_minor':16000,'currency':'USD'}}}}
        self.assertEqual(presentation({'recommendations':[]},candidate)['price'],'$160.00')
        self.assertEqual(presentation({'recommendations':[]},candidate)['label'],'Found on eBay')
        candidate['active_step']='INVESTIGATE'
        self.assertEqual(presentation({'recommendations':[]},candidate)['label'],'Investigating…')
    def test_evidence_entry_handles_human_formats_and_rejects_impossible_values(self):
        for text, requirement, expected in [('93%',{'attribute':'battery_health_pct','target':90},93),
            ('12,000',{'attribute':'shutter_count','target':50000},12000),('128 GB',{'attribute':'storage_gb','target':128},128),
            ('yes',{'attribute':'sensor_clean','target':True},True),('Canon EF',{'attribute':'lens_mount','target':'Canon EF'},'Canon EF')]:
            self.assertEqual(evidence_value(text,requirement),expected)
        for text,attribute,target in [('999%','battery_health_pct',90),('true','storage_gb',128),('NaN','shutter_count',50000),
            ('-1','shutter_count',50000),('12.5','shutter_count',50000),('0','storage_gb',128),('maybe','sensor_clean',True)]:
            with self.assertRaises(ValueError,msg=text):
                evidence_value(text,{'attribute':attribute,'target':target})

    def test_camera_card_uses_its_own_requirements_instead_of_phone_defaults(self):
        goal={'recommendations':['camera'],'requirements':[{'attribute':'shutter_count','unit':''},{'attribute':'lens_mount','unit':''}]}
        candidate={'candidate_id':'camera'}
        record={'product':{'subject':'unit'},'evidence':[{'evidence_id':'count','attribute':'shutter_count','value':12000,'subject':'unit','time':'current','certainty':'asserted','kind':'observation'},
            {'evidence_id':'mount','attribute':'lens_mount','value':'Canon EF','subject':'unit','time':'current','certainty':'asserted','kind':'observation'}]}
        card=presentation(goal,candidate,record)
        self.assertEqual([f['label'] for f in card['facts']],['Shutter count','Lens mount'])
        self.assertEqual([f['value'][0] for f in card['facts']],['12,000','Canon EF'])
        self.assertNotIn('Battery',card['attention'])

    def test_conflicting_values_are_visible_and_unsafe_photo_sources_do_not_break_cards(self):
        goal={'recommendations':[],'requirements':[{'attribute':'lens_mount'}]}
        candidate={'candidate_id':'camera'}
        record={'product':{'subject':'unit'},'evidence':[{'evidence_id':str(n),'attribute':'lens_mount','value':v,'subject':'unit','time':'current','certainty':'asserted','kind':'observation'} for n,v in enumerate(['Canon EF','Nikon F'])]}
        self.assertEqual(presentation(goal,candidate,record)['facts'][0]['value'][0],'Conflicting evidence')
        self.assertEqual(image_source(['javascript:alert(1)','https://[invalid','https://i.ebayimg.com/photo.jpg']),'https://i.ebayimg.com/photo.jpg')

    def test_listing_claim_and_missing_evidence_stay_distinct_from_recommendation(self):
        goal={'recommendations':[]}
        candidate={'candidate_id':'one','snapshot':{'item':{'listing_facts':{'storage_gb':128,'item_price':{'amount_minor':16000,'currency':'USD'}}}},'decision_summary':{'risks':[{'label':'Wi-Fi only'}]}}
        card=presentation(goal,candidate)
        self.assertEqual(card['price'],'$160.00')
        self.assertIn('unknown',card['price_note'])
        self.assertEqual(card['storage'],('128 GB','Listing claim'))
        self.assertEqual(card['battery'][0],'Unknown')
        self.assertFalse(card['recommended'])
        self.assertEqual(card['risks'][0]['label'],'Wi-Fi only')

    def test_superseded_battery_is_not_shown_as_current_and_rejection_wins(self):
        goal={'recommendations':['one']}
        candidate={'candidate_id':'one','user_feedback':{'decision':'reject'}}
        record={'product':{'subject':'unit'},'evidence':[{'evidence_id':'old','attribute':'battery_health_pct','value':93,'subject':'unit','time':'current','certainty':'asserted','kind':'observation'},
            {'evidence_id':'new','attribute':'battery_health_pct','value':87,'subject':'unit','time':'current','certainty':'asserted','kind':'observation','supersedes':['old']} ]}
        card=presentation(goal,candidate,record)
        self.assertEqual(card['battery'][0],'87%')
        self.assertFalse(card['recommended'])
        self.assertEqual(card['label'],'Rejected by you')
