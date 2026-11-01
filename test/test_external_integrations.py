"""Configuration, real JWT signing, and read-only eBay application contracts."""
import base64
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx

from inspectbeforebuy_api.config_env import read_env_file, runtime_env
from inspectbeforebuy_api.ebay import EbayClient, EbaySettings
from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.object_storage import ArtifactError, GoogleToken
from scripts.check_ebay_live import check as check_ebay
from test.test_ebay import FakeBrowse, listing


class EnvConfigurationTests(unittest.TestCase):
    def test_dotenv_quotes_comments_empty_values_and_relative_credentials_are_literal(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '.env'
            path.write_text('export EBAY_CLIENT_ID="fixture#id" # comment\nEBAY_CLIENT_SECRET=fixture-secret # comment\n'
                'LLM_API_KEY=\nLITERAL=$(do-not-execute)\nGOOGLE_APPLICATION_CREDENTIALS="credentials.json"\n')
            values = read_env_file(path)
            self.assertEqual(values['EBAY_CLIENT_ID'], 'fixture#id')
            self.assertEqual(values['EBAY_CLIENT_SECRET'], 'fixture-secret')
            self.assertEqual(values['LLM_API_KEY'], '')
            self.assertEqual(values['LITERAL'], '$(do-not-execute)')
            self.assertEqual(values['GOOGLE_APPLICATION_CREDENTIALS'], str(Path(folder) / 'credentials.json'))

    def test_process_overrides_including_empty_values_win_over_env_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '.env'
            path.write_text('LLM_PROVIDER=vertex\nEBAY_CLIENT_SECRET=fixture-secret\n')
            with patch.dict(os.environ, {'IBB_ENV_FILE': str(path), 'LLM_PROVIDER': 'offline', 'EBAY_CLIENT_SECRET': ''}, clear=True):
                values = runtime_env()
                self.assertEqual(values['LLM_PROVIDER'], 'offline')
                self.assertEqual(values['EBAY_CLIENT_SECRET'], '')

    def test_both_adapters_read_same_env_file_and_google_project_aliases(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '.env'
            path.write_text('LLM_PROVIDER=vertex\nLLM_MODEL=publisher/configurable-model\nLLM_AUTH_MODE=adc\n'
                'GOOGLE_CLOUD_PROJECT=fixture-project\nGOOGLE_CLOUD_LOCATION=global\n'
                'GOOGLE_APPLICATION_CREDENTIALS=credential.json\nEBAY_CLIENT_ID=fixture-id\nEBAY_CLIENT_SECRET=fixture-secret\n')
            with patch.dict(os.environ, {'IBB_ENV_FILE': str(path)}, clear=True):
                model = ModelSettings.from_env()
                ebay = EbaySettings.from_env()
            self.assertTrue(model.configured)
            self.assertEqual(model.google_project, 'fixture-project')
            self.assertEqual(model.google_credentials_file, str(Path(folder) / 'credential.json'))
            self.assertEqual(JsonModel(model).token_provider.credential_file, model.google_credentials_file)
            self.assertEqual(ebay.client_id, 'fixture-id')
            self.assertTrue(ebay.configured)
            self.assertNotIn('credential.json', repr(model))

    def test_invalid_quoted_value_reports_only_key(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '.env'
            path.write_text('EBAY_CLIENT_SECRET="private-fixture-value\n')
            with self.assertRaisesRegex(ValueError, '^invalid_env_quoted_value:EBAY_CLIENT_SECRET$'):
                read_env_file(path)

    def test_read_only_ebay_acceptance_reaches_application_preview_with_http_fixture(self):
        fixture = FakeBrowse()
        def handle(request):
            if request.url.path.endswith('/item_summary/search'):
                fixture.requests.append(request)
                self.assertEqual(request.headers['Authorization'], 'Bearer synthetic-token')
                self.assertEqual(request.url.params['limit'], '1')
                return httpx.Response(200, json={'itemSummaries': [{'itemId': listing()['itemId']}]})
            return fixture(request)
        client = EbayClient(EbaySettings('synthetic-id', 'synthetic-secret'), httpx.MockTransport(handle))
        report = {'checks': {}, 'transport': 'http_fixture'}
        check_ebay(client, report)
        self.assertTrue(report['checks']['application_oauth'])
        self.assertTrue(report['checks']['application_preview'])
        self.assertTrue(report['checks']['no_tracker_created'])
        self.assertEqual(report['listing']['legacy_item_id'], '123456789012')
        self.assertNotIn('synthetic-secret', json.dumps(report))
        self.assertNotIn('synthetic-token', json.dumps(report))
        self.assertEqual(len([r for r in fixture.requests if r.method == 'POST']), 1)


class ServiceAccountOAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import rsa
            from google.oauth2 import service_account
        except ImportError:
            raise unittest.SkipTest('Install the pinned requirements-google-auth.txt add-on')
        cls.rsa = rsa
        cls.public, private = rsa.newkeys(1024)  # Ephemeral test-only key.
        cls.info = {'type': 'service_account', 'project_id': 'fixture-project',
            'private_key_id': 'fixture-key', 'private_key': private.save_pkcs1().decode(),
            'client_email': 'fixture@fixture-project.iam.gserviceaccount.com',
            'token_uri': 'https://oauth2.googleapis.com/token'}

    def test_real_jwt_signature_scope_and_oauth_exchange_then_cached_token(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'service.json'
            path.write_text(json.dumps(self.info))
            requests = []
            def handle(request):
                requests.append(request)
                self.assertEqual(str(request.url), 'https://oauth2.googleapis.com/token')
                form = parse_qs(request.content.decode())
                self.assertEqual(form['grant_type'], ['urn:ietf:params:oauth:grant-type:jwt-bearer'])
                encoded = form['assertion'][0]
                head, body, signature = encoded.split('.')
                claims = json.loads(base64.urlsafe_b64decode(body + '=' * (-len(body) % 4)))
                self.assertEqual(claims['aud'], 'https://oauth2.googleapis.com/token')
                self.assertEqual(claims['scope'], 'https://www.googleapis.com/auth/cloud-platform')
                self.assertEqual(claims['iss'], self.info['client_email'])
                raw_signature = base64.urlsafe_b64decode(signature + '=' * (-len(signature) % 4))
                self.assertEqual(self.rsa.verify((head + '.' + body).encode(), raw_signature, self.public), 'SHA-256')
                return httpx.Response(200, json={'access_token': 'fixture-google-token', 'expires_in': 3600, 'token_type': 'Bearer'})
            token = GoogleToken('adc', credential_file=str(path), quota_project='fixture-project', transport=httpx.MockTransport(handle))
            self.assertEqual(token(), 'fixture-google-token')
            self.assertEqual(token(), 'fixture-google-token')
            self.assertEqual(len(requests), 1)

    def test_service_account_cannot_redirect_assertion_to_other_token_host(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'service.json'
            path.write_text(json.dumps({**self.info, 'token_uri': 'https://untrusted.invalid/token'}))
            with patch('inspectbeforebuy_api.object_storage.httpx.Client') as client:
                with self.assertRaisesRegex(ArtifactError, '^google_oauth_endpoint_rejected$'):
                    GoogleToken('adc', credential_file=str(path))()
                client.assert_not_called()

    def test_invalid_private_key_error_never_exposes_key_body(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'service.json'
            path.write_text(json.dumps({**self.info, 'private_key': 'private-fixture-do-not-log'}))
            with self.assertRaisesRegex(ArtifactError, '^google_service_account_auth_unavailable$') as error:
                GoogleToken('adc', credential_file=str(path))()
            self.assertNotIn('private-fixture-do-not-log', str(error.exception))


if __name__ == '__main__':
    unittest.main()
