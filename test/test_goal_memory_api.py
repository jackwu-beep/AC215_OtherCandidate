import unittest

from test import test_purchase_goal_api as api_tests


class GoalMemoryAPITests(unittest.TestCase):
    setUp = api_tests.GoalAPITests.setUp
    tearDown = api_tests.GoalAPITests.tearDown
    create = api_tests.GoalAPITests.create
    drain = api_tests.GoalAPITests.drain

    def test_confirmed_purchase_feedback_is_private_versioned_reusable_and_revocable(self):
        source = self.create()
        self.drain()
        ready = self.client.get('/v1/goals/' + source['goal_id']).json()
        purchased = self.client.post('/v1/goals/' + source['goal_id'] + '/actions', json={'event_id': 'purchased',
            'expected_revision': ready['revision'], 'action': 'purchased', 'candidate_id': ready['recommendations'][0]})
        self.assertEqual(purchased.status_code, 200)
        payload = {'event_id': 'experience', 'expected_revision': purchased.json()['revision'], 'outcome': 'satisfied',
            'lesson': 'Checking the full checkout price helped my decision.', 'topics': ['price'], 'reuse_for_future': True, 'confirmed': True}
        route = '/v1/goals/' + source['goal_id'] + '/experience'
        self.assertEqual(self.client.post(route, json={**payload, 'confirmed': False}).status_code, 422)
        response = self.client.post(route, json=payload)
        self.assertEqual(response.status_code, 200)
        experience = response.json()
        self.assertEqual(self.client.post(route, json=payload).status_code, 200)
        target = self.create('second-goal', category='phone')
        self.assertEqual(len(target['experience_context']), 1)
        self.assertEqual(len(self.client.get('/v1/experiences').json()), 1)
        self.client.headers['Authorization'] = 'Bearer ' + 'b' * 40
        self.assertEqual(self.client.get('/v1/experiences').json(), [])
        self.assertEqual(self.client.post(route, json=payload).status_code, 404)
        forget = '/v1/experiences/' + experience['experience_id'] + '/forget'
        data = {'event_id': 'forget', 'expected_revision': 1}
        self.assertEqual(self.client.post(forget, json=data).status_code, 404)
        self.client.headers['Authorization'] = 'Bearer ' + 'a' * 40
        self.assertEqual(self.client.post(forget, json=data).status_code, 200)
        self.assertEqual(self.client.post(forget, json=data).status_code, 200)
        self.assertEqual(self.client.get('/v1/goals/' + target['goal_id']).json()['experience_context'], [])

    def test_open_goal_or_cancellation_cannot_be_reported_as_satisfied_purchase(self):
        source = self.create()
        route = '/v1/goals/' + source['goal_id'] + '/experience'
        data = {'event_id': 'fake', 'expected_revision': source['revision'], 'outcome': 'satisfied',
            'lesson': 'Do not fabricate satisfaction.', 'topics': ['general'], 'confirmed': True}
        self.assertEqual(self.client.post(route, json=data).status_code, 422)
        cancelled = self.client.post('/v1/goals/' + source['goal_id'] + '/actions', json={'event_id': 'cancel',
            'expected_revision': source['revision'], 'action': 'cancel'}).json()
        self.assertEqual(self.client.post(route, json={**data, 'expected_revision': cancelled['revision']}).status_code, 422)
        self.assertEqual(self.client.get('/v1/experiences').json(), [])
