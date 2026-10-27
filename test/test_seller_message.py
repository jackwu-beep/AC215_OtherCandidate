import unittest

from inspectbeforebuy_api.planner import FIELDS, draft_questions
from inspectbeforebuy_api.seller_message import polish_seller_message


class SellerMessageTests(unittest.TestCase):
    def test_battery_question_is_friendly_and_keeps_the_conditional_evidence_request(self):
        field = FIELDS['battery_capacity_pct']
        raw = draft_questions([{'field': 'battery_capacity_pct', 'question': field['request'] + ' ' + field['photo_request'],
            'requested_artifact': field['artifact']}])
        message = polish_seller_message(raw, item_name='iPhone 13')
        self.assertIn("Hi! I'm interested in your iPhone 13", message)
        self.assertIn('Could you please', message)
        self.assertIn('current battery health percentage?', message)
        self.assertIn("If you're able to access it", message)
        self.assertIn('Battery Health page showing Maximum Capacity', message)
        self.assertIn('Thanks so much for your help!', message)
        self.assertNotIn('1. ', message)
        self.assertNotIn('90%', message)

    def test_conflict_values_unit_timing_and_safety_qualifiers_are_not_rewritten(self):
        questions = [
            'You stated 88%, but the image shows 92%. Which applies to the offered unit now? Please clarify the unit and timing.',
            'An existing relevant setup-screen photo is helpful if available; do not erase the phone just to provide it.',
            'If unknown, please say so; no certificate or receipt is required.',
        ]
        message = polish_seller_message('\n'.join(f'{i}. {q}' for i, q in enumerate(questions, 1)))
        for question in questions:
            self.assertIn(question, message)
        self.assertNotIn('screenshot', message)

    def test_followup_does_not_invent_a_reply_or_purchase_commitment(self):
        raw = 'Can you guarantee OEM parts for the selected option?'
        reminder = polish_seller_message(raw, sent_before=True)
        reply = polish_seller_message(raw, sent_before=True, replied_before=True)
        self.assertNotIn('Thanks for your reply', reminder)
        self.assertIn('Thanks for your reply', reply)
        self.assertIn(raw, reminder)
        self.assertIn(raw, reply)
        self.assertNotIn("I'll buy", reply)

    def test_empty_outreach_stays_empty_and_long_messages_are_not_silently_truncated(self):
        self.assertEqual(polish_seller_message(''), '')
        with self.assertRaisesRegex(ValueError, 'seller_message_text_limit'):
            polish_seller_message('x' * 2000)
