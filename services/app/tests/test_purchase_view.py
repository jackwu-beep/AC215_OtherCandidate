import copy
import unittest

from inspectbeforebuy_app.purchase_view import money, presentation


class PurchaseViewTests(unittest.TestCase):
    def run_state(self):
        return {'lifecycle': 'OPEN', 'phase': 'WAITING', 'result_fresh': True,
            'current_result': {'suitability': 'INSUFFICIENTLY_VERIFIED', 'findings': []},
            'waiting_parties': ['buyer', 'seller'], 'pending_tasks': [
                {'kind': 'manual_send', 'owner': 'buyer', 'title': 'Send request'},
                {'kind': 'screen_review', 'owner': 'buyer', 'title': 'Review front'}]}

    def test_board_and_panel_follow_agent_tasks_instead_of_legacy_status(self):
        run = self.run_state()
        before = copy.deepcopy(run)
        shown = presentation({'status': 'AWAITING_REPLY'}, run)
        self.assertEqual(shown['task']['kind'], 'manual_send')
        self.assertEqual(shown['additional_tasks'], 1)
        self.assertEqual(run, before)

    def test_automatic_send_is_not_assigned_to_the_buyer(self):
        shown = presentation({}, self.run_state(), {'mode': 'mock', 'status': 'ACTIVE'})
        self.assertEqual(shown['task']['kind'], 'screen_review')
        self.assertTrue(shown['automatic'])

    def test_live_send_is_automatic_only_while_the_session_is_active(self):
        run = self.run_state()
        run['pending_tasks'] = run['pending_tasks'][:1]
        shown = presentation({}, run, {'mode': 'live', 'status': 'ACTIVE'})
        self.assertIsNone(shown['task'])
        self.assertEqual(shown['next_step'], 'Agent is contacting the seller')
        blocked = presentation({}, run, {'mode': 'live', 'status': 'BLOCKED'})
        self.assertEqual(blocked['task']['kind'], 'manual_send')
        self.assertFalse(blocked['automatic'])
        uncertain = presentation({}, run, {'mode': 'live', 'status': 'BLOCKED', 'last_error': 'message_outcome_unknown'})
        self.assertEqual(uncertain['next_step'], 'Check whether eBay received the question')
        limited = presentation({}, run, {'mode': 'live', 'status': 'ACTIVE', 'send_approval_required': True})
        self.assertFalse(limited['automatic'])
        self.assertEqual(limited['next_step'], 'Approve another seller question')
        connected = presentation({}, run, {'mode': 'not_connected', 'status': 'NOT_CONNECTED', 'buyer_connected': True})
        self.assertEqual(connected['next_step'], 'Review and enable seller messages')

    def test_stale_running_or_failed_results_never_offer_old_actions(self):
        for phase in ('QUEUED', 'RUNNING', 'NEEDS_RETRY'):
            run = self.run_state(); run['phase'] = phase
            shown = presentation({}, run)
            self.assertIsNone(shown['task'])
            self.assertFalse(shown['fresh'])
        run = self.run_state(); run['result_fresh'] = False
        self.assertIsNone(presentation({}, run)['task'])

    def test_closed_tasks_have_no_buyer_action(self):
        run = self.run_state(); run['lifecycle'] = 'PURCHASED'
        shown = presentation({}, run)
        self.assertEqual(shown['recommendation'], 'Purchased')
        self.assertIsNone(shown['task'])

    def test_waiting_is_explicit_and_missing_price_is_not_free(self):
        run = self.run_state(); run['pending_tasks'] = [{'kind': 'seller_reply', 'owner': 'seller'}]
        self.assertEqual(presentation({}, run)['next_step'], 'Waiting for seller')
        self.assertEqual(money(None), 'Not provided')
        self.assertEqual(money({'amount_minor': 0, 'currency': 'USD'}), '$0.00')
        self.assertEqual(money({'amount_minor': 25999, 'currency': 'USD'}), '$259.99')

    def test_paused_investigation_does_not_claim_checks_are_running(self):
        run = self.run_state()
        run['pending_tasks'] = [{'kind': 'investigation_review', 'owner': 'agent', 'title': 'Review remaining paths'}]
        view = presentation({}, run, {'mode': 'live', 'status': 'ACTIVE'})
        self.assertEqual(view['next_step'], 'Investigation paused; remaining options need review')
        self.assertTrue(view['investigation_paused'])
        self.assertIsNone(view['task'])
