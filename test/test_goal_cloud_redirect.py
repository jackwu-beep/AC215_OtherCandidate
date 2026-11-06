import json
import unittest

import httpx
from fastapi.testclient import TestClient

from inspectbeforebuy_api.goal_redirect_app import create_redirect_app
from test import test_goal_handoff as fixtures


class CloudRedirectTests(unittest.TestCase):
    def setUp(self):
        self.base = fixtures.GoalHandoffTests()
        self.base.setUp()
        self.saved = self.base.base.client.post(self.base.path).json()
        self.token = self.saved['redirect_path'].split('token=')[1]
        self.sent = []
        def proxy(request):
            self.sent.append(request)
            response = self.base.base.client.post('/outbound',json=json.loads(request.content),
                headers={k:v for k,v in request.headers.items() if k in ('sec-purpose','purpose')},follow_redirects=False)
            return httpx.Response(response.status_code,headers=dict(response.headers),content=response.content)
        self.client = TestClient(create_redirect_app('https://private-api.test',transport=httpx.MockTransport(proxy),token_provider=lambda audience:'service-identity'))

    def tearDown(self):
        self.client.close()
        self.base.tearDown()

    def history(self):
        return self.base.service.history(self.base.owner,self.base.identity)

    def test_public_landing_does_not_click_and_private_forward_uses_service_identity(self):
        landing = self.client.get('/outbound')
        self.assertEqual(landing.status_code,200)
        self.assertIn('location.hash',landing.text)
        self.assertIn('history.replaceState',landing.text)
        self.assertNotIn(self.token,landing.text)
        self.assertIn('nonce-',landing.headers['content-security-policy'])
        self.assertEqual(self.history()['opened_links'],0)
        response = self.client.post('/outbound',json={'token':self.token},headers={'Authorization':'Bearer browser-secret','Cookie':'user=secret'})
        self.assertEqual(response.json(),{'target':'https://www.ebay.com/itm/123456789010'})
        self.assertEqual(self.history()['opened_links'],1)
        self.assertEqual(str(self.sent[0].url),'https://private-api.test/outbound')
        self.assertEqual(self.sent[0].headers['authorization'],'Bearer service-identity')
        self.assertNotIn('cookie',self.sent[0].headers)
        self.assertEqual(response.headers['referrer-policy'],'no-referrer')
        self.assertEqual(self.base.base.service.view(self.base.owner,self.base.identity)['lifecycle'],'OPEN')

    def test_prefetch_repeats_expiry_and_invalid_capabilities_keep_existing_semantics(self):
        response = self.client.post('/outbound',json={'token':self.token},headers={'Sec-Purpose':'prefetch'})
        self.assertEqual(response.status_code,204)
        self.assertEqual(response.content,b'')
        self.assertEqual(self.history()['opened_links'],0)
        self.assertEqual(self.client.post('/outbound',json={'token':'x'*43}).status_code,404)
        self.assertEqual(self.client.post('/outbound',json={'token':'wrong'}).status_code,422)
        for _ in range(2):
            self.assertEqual(self.client.post('/outbound',json={'token':self.token}).status_code,200)
        self.assertEqual(self.history()['opened_links'],1)
        self.assertEqual(self.history()['redirect_requests'],2)

    def test_public_service_exposes_no_goals_worker_or_generic_proxy_routes(self):
        for path in ['/v1/goals','/v1/me','/internal/tick','/docs','/openapi.json']:
            self.assertEqual(self.client.get(path).status_code,404,path)
        with self.assertRaises(ValueError):
            create_redirect_app('https://private.test/other-path')
        with self.assertRaises(ValueError):
            create_redirect_app('https://user:password@private.test')

    def test_upstream_failures_and_arbitrary_redirects_never_reach_the_browser(self):
        for status,location,expected in [(302,'https://evil.test/itm/123456789010',503),(401,'',503),(410,'',410),(500,'',503)]:
            with self.subTest(status=status,location=location):
                with TestClient(create_redirect_app('https://private.test',token_provider=lambda _: 'identity',
                    transport=httpx.MockTransport(lambda request:httpx.Response(status,headers={'location':location})))) as client:
                    result=client.post('/outbound',json={'token':self.token})
                    self.assertEqual(result.status_code,expected)
                    self.assertNotIn('location',result.headers)
                    self.assertNotIn('evil.test',result.text)
