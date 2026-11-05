import unittest

import httpx

from scripts.check_goal_runtime_readiness import check


class RuntimeReadinessTests(unittest.TestCase):
    def run_probe(self, *, leak=False, empty=False, shared_owner=False):
        calls = []
        tokens = ['fixture-' + str(n) + '-' + 'x' * 40 for n in range(3)]
        def respond(request):
            calls.append(request.method)
            path = request.url.path
            token = request.headers.get('authorization', '').removeprefix('Bearer ')
            owner = tokens.index(token) if token in tokens else None
            if path == '/health':
                return httpx.Response(200, json={'status': 'ok'})
            if path == '/ready':
                return httpx.Response(200, json={'ready': True, 'database': 'postgres'})
            if path == '/v1/me':
                return httpx.Response(200, json={'owner_id': 'owner-' + str(0 if shared_owner else owner)})
            if path == '/v1/goals':
                return httpx.Response(200, json=[] if empty else [{'goal_id': 'goal-' + str(owner)}])
            return httpx.Response(200 if leak else 404, json={})
        return check('https://fixture.invalid', tokens, transport=httpx.MockTransport(respond)), calls

    def test_readiness_checks_three_owners_but_never_claims_soak_or_real_send(self):
        report, calls = self.run_probe()
        self.assertTrue(report['readiness_passed'])
        self.assertEqual(report['cross_owner_checks'], 6)
        self.assertEqual(set(calls), {'GET'})
        self.assertFalse(report['hosted_acceptance_completed'])
        self.assertEqual(report['model_requests_dispatched'], 0)
        self.assertEqual(report['seller_messages_sent'], 0)

    def test_leak_empty_probe_and_shared_identity_do_not_pass(self):
        for options in ({'leak': True}, {'empty': True}, {'shared_owner': True}):
            report, _ = self.run_probe(**options)
            self.assertFalse(report['readiness_passed'])
