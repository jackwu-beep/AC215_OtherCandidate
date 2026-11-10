import copy
import unittest
from unittest.mock import patch

import httpx

from inspectbeforebuy_app.goal_board import presentation
from inspectbeforebuy_app.goal_refresh import signature, stable_order
from inspectbeforebuy_app import goal_client


class GoalRefreshTests(unittest.TestCase):
    def goal(self):
        return {'goal_id':'goal','recommendations':[], 'lifecycle':'OPEN','revision':1,
            'candidates':[{'candidate_id':'a','title':'First','status':'WAITING','case_id':'case',
                'investigation_summary':{'last_error':None,'pending_tasks':[]}},
                {'candidate_id':'b','title':'Second','status':'DETAIL_READY'}]}

    def test_refresh_fingerprint_ignores_reordering_and_background_bookkeeping(self):
        goal = self.goal()
        changed = copy.deepcopy(goal)
        changed.update(revision=12, updated_at='later', last_progress_at='later')
        changed['candidates'].reverse()
        changed['candidates'][0].update(priority=[0], updated_at='later', version=7)
        self.assertEqual(signature(goal), signature(changed))
        changed['candidates'][0]['status'] = 'ANALYSIS_FAILED'
        self.assertNotEqual(signature(goal), signature(changed))

    def test_actual_evidence_and_condition_changes_refresh_the_board(self):
        goal = self.goal()
        for update in ('evidence','requirements','results'):
            changed = copy.deepcopy(goal)
            if update == 'evidence':
                changed['candidates'][0]['investigation_summary']['evidence'] = [{'attribute':'battery_health_pct','value':87}]
            elif update == 'requirements':
                changed['requirements_revision'] = 2
            else:
                changed['recommendations'] = ['a']
            self.assertNotEqual(signature(goal), signature(changed))

    def test_receipt_revisions_and_identical_listing_rereads_do_not_redraw_cards(self):
        goal=self.goal()
        candidate=goal['candidates'][0]
        candidate['investigation_summary']['revision']=1
        candidate['snapshot']={'item':{'title':'iPhone 512GB','gallery':['https://i.ebayimg.com/photo.jpg']},'fetched_at':'before','sha256':'a','raw':{'receipt':1}}
        candidate['listing_assessment']={'read_at':'before','snapshot_sha256':'a','claims':{'storage_gb':512}}
        changed=copy.deepcopy(goal)
        candidate=changed['candidates'][0]
        candidate['investigation_summary']['revision']=2
        candidate['snapshot'].update(fetched_at='after',sha256='b',raw={'receipt':2})
        candidate['listing_assessment'].update(read_at='after',snapshot_sha256='b')
        self.assertEqual(signature(goal),signature(changed))
        candidate['snapshot']['item']['gallery']=['https://i.ebayimg.com/new-photo.jpg']
        self.assertNotEqual(signature(goal),signature(changed))

    def test_existing_cards_stay_put_when_a_different_item_starts_investigation(self):
        goal = self.goal()
        first, order = stable_order(goal, [])
        changed = {**goal, 'candidates':[goal['candidates'][1],goal['candidates'][0],{'candidate_id':'c'}]}
        second, order = stable_order(changed, order)
        self.assertEqual([c['candidate_id'] for c in first], ['a','b'])
        self.assertEqual([c['candidate_id'] for c in second], ['a','b','c'])
        removed = {**goal, 'candidates':[goal['candidates'][1]]}
        self.assertEqual([c['candidate_id'] for c in stable_order(removed, order)[0]], ['b'])

    def test_queued_continuation_is_not_presented_as_waiting_for_evidence(self):
        goal = self.goal()
        candidate = {**goal['candidates'][0], 'queued_step':'INVESTIGATE'}
        self.assertEqual(presentation(goal,candidate)['label'], 'Investigation queued')
        candidate.update(queued_step=None,status='NEEDS_CONTINUATION')
        self.assertEqual(presentation(goal,candidate)['label'], 'Investigation queued')
        candidate.update(status='WAITING')
        self.assertEqual(presentation(goal,candidate)['label'], 'Evidence needed')

    def test_failure_user_pause_and_waiting_for_seller_have_distinct_labels(self):
        goal = self.goal()
        candidate = goal['candidates'][0]
        for state,label in [('ANALYSIS_FAILED','Analysis needs attention'),('MODEL_UNAVAILABLE','Analysis unavailable'),
                ('BUDGET_EXHAUSTED','Analysis allowance reached'),('NEEDS_REVIEW','Review needed')]:
            self.assertEqual(presentation(goal,{**candidate,'status':state})['label'],label)
        self.assertEqual(presentation({**goal,'lifecycle':'PAUSED'},{**candidate,'active_step':'INVESTIGATE'})['label'],'Tracking paused')
        waiting = {**candidate, 'investigation_summary':{'pending_tasks':[{'kind':'seller_contact','status':'AWAITING_REPLY','check_ids':[]}]}}
        self.assertEqual(presentation(goal,waiting)['label'],'Waiting for seller')

    def test_reused_connection_keeps_user_authorization_per_request(self):
        observed = []
        def respond(request):
            observed.append(request.headers['Authorization'])
            return httpx.Response(200,json={'ok':True})
        with httpx.Client(transport=httpx.MockTransport(respond)) as client, patch.object(goal_client,'client',return_value=client), \
                patch.object(goal_client,'headers',side_effect=[{'Authorization':'Bearer alice'},{'Authorization':'Bearer bob'}]):
            goal_client.call('GET','/v1/me')
            goal_client.call('GET','/v1/me')
        self.assertEqual(observed,['Bearer alice','Bearer bob'])
