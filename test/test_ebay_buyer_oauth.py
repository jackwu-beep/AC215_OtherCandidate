from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx

from inspectbeforebuy_api.ebay import EbaySettings
from inspectbeforebuy_api.ebay_oauth import BuyerOAuth, BuyerAuthError, SCOPES
from inspectbeforebuy_api.messaging import MessageError


class BuyerOAuthTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.settings = EbaySettings('fixture-application', 'fixture-secret')
        self.calls = []
        self.denied = False
        self.identity_missing = False
        self.time = 1000
        self.auth = BuyerOAuth(self.root, settings=self.settings,
            transport=httpx.MockTransport(self.handle), clock=lambda: self.time)

    def handle(self, request):
        self.calls.append(request)
        if request.url.path.endswith('/oauth2/token'):
            params = parse_qs(request.content.decode())
            if params['grant_type'] == ['refresh_token']:
                self.assertEqual(params['scope'], [' '.join(SCOPES)])
            return httpx.Response(200, json={'access_token': 'fixture-access', 'expires_in': 7200,
                'refresh_token': 'fixture-refresh'})
        if request.url.host == 'apiz.ebay.com':
            return httpx.Response(200, json={} if self.identity_missing else {'username': 'fixture-buyer', 'userId': 'uid'})
        self.assertEqual(request.url.params['reference_id'], '123456789012')
        self.assertEqual(request.url.params['reference_type'], 'LISTING')
        return httpx.Response(403 if self.denied else 200, json={'conversations': []})

    def test_refresh_is_private_serialized_and_survives_restart(self):
        self.auth.import_tokens({'refresh_token': 'fixture-refresh'})
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(list(pool.map(lambda _: self.auth.token(), range(6))), ['fixture-access'] * 6)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.auth.path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn('fixture-refresh', json.dumps(self.auth.status()))
        self.assertEqual(BuyerOAuth(self.root, settings=self.settings, clock=lambda: self.time).token(), 'fixture-access')
        self.time += 7200
        self.auth.token()
        self.assertEqual(len(self.calls), 2)

    def test_scope_and_identity_must_both_be_verified(self):
        self.auth.import_tokens({'refresh_token': 'fixture-refresh'})
        self.denied = True
        with self.assertRaisesRegex(MessageError, 'scope_denied'):
            self.auth.verify(reference_id='123456789012')
        self.assertFalse(self.auth.status()['message_scope_verified'])
        self.denied, self.identity_missing = False, True
        with self.assertRaisesRegex(BuyerAuthError, 'identity_not_verified'):
            self.auth.verify(reference_id='123456789012')
        self.assertFalse(self.auth.status()['message_scope_verified'])
        self.identity_missing = False
        result = self.auth.verify(reference_id='123456789012')
        self.assertTrue(result['message_scope_verified'])
        self.assertEqual(result['buyer'], 'fixture-buyer')

    def test_state_expiry_replay_and_registered_runame(self):
        with patch.dict(os.environ, {'EBAY_REDIRECT_URI': 'fixture-runame'}):
            url = self.auth.begin()
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query['redirect_uri'], ['fixture-runame'])
        self.assertEqual(set(query['scope'][0].split()), {
            'https://api.ebay.com/oauth/api_scope',
            'https://api.ebay.com/oauth/api_scope/commerce.identity.readonly',
            'https://api.ebay.com/oauth/api_scope/commerce.message'})
        state = query['state'][0]
        with self.assertRaisesRegex(BuyerAuthError, 'state_invalid'):
            self.auth.complete('fixture-code', 'bad-state')
        self.assertEqual(len(self.calls), 0)
        self.auth.complete('fixture-code', state)
        with self.assertRaisesRegex(BuyerAuthError, 'state_invalid'):
            self.auth.complete('fixture-code', state)
        with patch.dict(os.environ, {'EBAY_REDIRECT_URI': 'fixture-runame'}):
            state = parse_qs(urlsplit(self.auth.begin()).query)['state'][0]
        self.time += 601
        with self.assertRaisesRegex(BuyerAuthError, 'state_invalid'):
            self.auth.complete('fixture-code', state)
        self.assertEqual(len(self.calls), 1)

    def test_token_cannot_be_reused_with_another_application_or_public_file(self):
        self.auth.import_tokens({'refresh_token': 'fixture-refresh'})
        other = BuyerOAuth(self.root, settings=EbaySettings('another-app', 'secret'))
        with self.assertRaisesRegex(BuyerAuthError, 'application_mismatch'):
            other.status()
        self.auth.path.chmod(0o644)
        with self.assertRaisesRegex(BuyerAuthError, 'must_be_private'):
            self.auth.token()

    def test_missing_login_does_not_contact_ebay(self):
        with self.assertRaisesRegex(BuyerAuthError, 'login_required'):
            self.auth.verify(reference_id='123456789012')
        self.assertFalse(self.calls)

    def test_private_inbox_is_never_probed_without_a_specific_listing(self):
        self.auth.import_tokens({'refresh_token': 'fixture-refresh'})
        for reference in (None, '', 'all', 'v1|123456789012|0'):
            with self.subTest(reference=reference):
                with self.assertRaisesRegex(BuyerAuthError, 'listing_reference_required'):
                    self.auth.verify(reference_id=reference)
        self.assertFalse(self.calls)

    def test_grant_rejection_preserves_safe_error_code_without_provider_details(self):
        for code in ('invalid_scope', 'fixture-secret'):
            with self.subTest(code=code):
                self.auth.transport = httpx.MockTransport(lambda _: httpx.Response(400,
                    json={'error': code, 'error_description': 'fixture-secret'}))
                with self.assertRaises(BuyerAuthError) as caught:
                    self.auth.token_request({'grant_type': 'refresh_token', 'refresh_token': 'private-refresh'})
                message = str(caught.exception)
                self.assertNotIn('fixture-secret', message)
                self.assertEqual(message, 'buyer_oauth_grant_rejected_400' + (':invalid_scope' if code == 'invalid_scope' else ''))
