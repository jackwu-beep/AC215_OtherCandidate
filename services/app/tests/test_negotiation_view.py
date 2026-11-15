import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


SOURCE = '''
import streamlit as st
from inspectbeforebuy_app.negotiation_view import render
render(st.session_state['goal'], st.session_state['candidate'])
'''


class NegotiationViewTests(unittest.TestCase):
    def app(self, summary=None):
        app = AppTest.from_string(SOURCE)
        app.session_state['goal'] = {'goal_id': 'goal', 'revision': 4, 'lifecycle': 'OPEN'}
        app.session_state['candidate'] = {'candidate_id': 'candidate', 'snapshot': {'item': {'listing_facts': {
            'sale_type': 'fixed_price', 'item_price': {'currency': 'USD', 'amount_minor': 16000}}}}, 'negotiation_summary': summary}
        app.session_state['goal_seller_send_enabled'] = True
        return app

    def test_firm_price_displays_buyer_advice_without_reply_or_offer_controls(self):
        app = self.app({'status': 'FIRM_PRICE', 'scope_current': True, 'buyer_action': 'BUY_RECOMMENDED',
            'advice': 'This item meets your conditions. Decide whether to buy; no further reply is needed.',
            'seller_quote': 'Price is not negotiable.', 'pending_task': None}).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.text_input), 0)
        self.assertFalse(any('Send' in b.label or 'proposal' in b.label for b in app.button))
        self.assertTrue(any('no further reply' in item.value for item in app.markdown))

    def test_proposal_requires_exact_approval_and_sends_once(self):
        task = {'task_id': 'neg_1', 'text': 'Would you accept USD 140.00?'}
        with patch('inspectbeforebuy_app.negotiation_view.call', return_value={}) as call:
            app = self.app({'status': 'DRAFT_READY', 'scope_current': True, 'advice': 'Review the next price proposal.', 'pending_task': task}).run()
            button = next(b for b in app.button if b.label == 'Send approved proposal')
            self.assertTrue(button.disabled)
            app.checkbox[0].check().run()
            next(b for b in app.button if b.label == 'Send approved proposal').click().run()
            self.assertFalse(app.exception)
            self.assertEqual(call.call_count, 1)
            self.assertEqual(call.call_args.args[1], '/v1/goals/goal/candidates/candidate/messages')
            self.assertEqual(call.call_args.args[2]['text'], task['text'])
            self.assertTrue(call.call_args.args[2]['confirmed'])

    def test_preparing_offer_only_calls_negotiation_endpoint(self):
        with patch('inspectbeforebuy_app.negotiation_view.call', return_value={}) as call:
            app = self.app().run()
            app.text_input[0].set_value('120.50')
            app.text_input[1].set_value('150')
            next(b for b in app.button if b.label == 'Prepare price proposal').click().run()
            self.assertFalse(app.exception)
            self.assertEqual(call.call_count, 1)
            self.assertEqual(call.call_args.args[1], '/v1/goals/goal/candidates/candidate/negotiation')
            self.assertEqual(call.call_args.args[2]['offer_item_minor'], 12050)
            self.assertEqual(call.call_args.args[2]['max_item_minor'], 15000)

    def test_waiting_or_expired_dialogue_has_no_send_button(self):
        for state in ['AWAITING_REPLY', 'EXPIRED']:
            with self.subTest(state=state):
                app = self.app({'status': state, 'scope_current': True, 'advice': 'Waiting or ended.', 'pending_task': None}).run()
                self.assertFalse(app.exception)
                self.assertFalse(any('Send' in b.label for b in app.button))
