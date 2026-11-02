import unittest

from inspectbeforebuy_app.goal_board import presentation


class GoalBoardTests(unittest.TestCase):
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
