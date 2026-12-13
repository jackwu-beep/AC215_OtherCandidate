"""Vertex OAuth and planner contracts. No real model or credentials are used."""
from dataclasses import replace
import json
import os
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from inspectbeforebuy_api.llm import JsonModel, ModelError, ModelSettings
from inspectbeforebuy_api.object_storage import ArtifactError, GoogleToken
from scripts.check_llm_live import BoundedModel, check, network_preflight


class ContainerCampaignTests(unittest.TestCase):
    def test_live_model_dispatch_in_shallow_runtime_image(self):
        env = {'LLM_PROVIDER': 'vertex', 'LLM_MODEL': 'configured-publisher/model-maas',
               'LLM_GOOGLE_PROJECT': 'fixture-project', 'LLM_GOOGLE_REGION': 'global',
               'LLM_AUTH_MODE': 'metadata', 'LLM_BASE_URL': ''}
        with patch.dict(os.environ, env, clear=True), patch('inspectbeforebuy_api.llm.__file__', '/app/src/inspectbeforebuy_api/llm.py'):
            model = JsonModel(ModelSettings.from_env())
            with patch.object(model, '_complete', return_value='ok') as dispatch:
                self.assertEqual(model.complete([]), 'ok')
                dispatch.assert_called_once_with([])


class VertexProviderTests(unittest.TestCase):
    def setUp(self):
        binding = patch('inspectbeforebuy_api.llm.local_eval_campaign', return_value=None)
        binding.start()
        self.addCleanup(binding.stop)

    def settings(self, **values):
        env = {'LLM_PROVIDER': 'vertex', 'LLM_MODEL': 'configured-publisher/model-maas',
               'LLM_GOOGLE_PROJECT': 'fixture-project', 'LLM_GOOGLE_REGION': 'global',
               'LLM_AUTH_MODE': 'gcloud', 'LLM_GOOGLE_ACCOUNT': 'fixture@example.invalid',
               'LLM_API_KEY': 'must-not-be-used', 'LLM_BASE_URL': '', **values}
        with patch.dict(os.environ, env):
            return ModelSettings.from_env()

    def test_vertex_uses_oauth_project_header_json_and_exact_global_url(self):
        calls = []
        def handle(request):
            calls.append(request)
            self.assertEqual(request.headers['Authorization'], 'Bearer fixture-oauth')
            self.assertEqual(request.headers['X-Goog-User-Project'], 'fixture-project')
            body = json.loads(request.content)
            self.assertEqual(body['model'], 'configured-publisher/model-maas')
            self.assertEqual(body['response_format'], {'type': 'json_object'})
            self.assertIn('max_tokens', body)
            self.assertNotIn('temperature', body)
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
                'message': {'content': '{"status":"OK"}'}}], 'usage': {'prompt_tokens': 9, 'completion_tokens': 7}})
        settings = self.settings()
        self.assertTrue(settings.configured)
        self.assertEqual(settings.api_key, '')
        model = JsonModel(settings, token_provider=lambda: 'fixture-oauth', transport=httpx.MockTransport(handle))
        result = model.complete([{'role': 'user', 'content': 'Return JSON'}])
        self.assertEqual(result.data, {'status': 'OK'})
        self.assertEqual(str(calls[0].url), 'https://aiplatform.googleapis.com/v1/projects/fixture-project/locations/global/endpoints/openapi/chat/completions')
        self.assertNotIn('fixture-oauth', repr(settings.public()))

    def test_regional_endpoint_and_adc_mode_do_not_need_an_api_key(self):
        settings = self.settings(LLM_GOOGLE_REGION='us-central1', LLM_AUTH_MODE='adc')
        self.assertTrue(settings.configured)
        self.assertEqual(settings.base_url, 'https://us-central1-aiplatform.googleapis.com/v1/projects/fixture-project/locations/us-central1/endpoints/openapi')

    def test_network_failure_is_reported_before_auth_or_model_calls(self):
        import socket
        with patch('scripts.check_llm_live.socket.getaddrinfo', side_effect=socket.gaierror(8, 'fixture DNS unavailable')):
            result = network_preflight(self.settings(LLM_AUTH_MODE='adc'))
        self.assertFalse(result['dns_resolved'])
        self.assertEqual(result['unresolved_hosts'], ['aiplatform.googleapis.com', 'oauth2.googleapis.com'])

    def test_offline_override_ignores_existing_oauth_configuration_without_accessing_credentials(self):
        for mode in ('gcloud', 'adc', 'metadata'):
            with self.subTest(mode=mode), patch.dict(os.environ, {'LLM_PROVIDER': 'offline', 'LLM_AUTH_MODE': mode}), \
                 patch('inspectbeforebuy_api.llm.GoogleToken') as token:
                model = JsonModel()
                self.assertFalse(model.settings.configured)
                with self.assertRaisesRegex(ModelError, 'offline_mode_no_model_call'):
                    model.complete([])
                token.assert_not_called()

    def test_endpoint_and_identifiers_rejected_before_token_or_network(self):
        for values in ({'LLM_BASE_URL': 'https://untrusted.invalid/v1'},
                       {'LLM_GOOGLE_PROJECT': '../other-project'},
                       {'LLM_GOOGLE_REGION': 'global.invalid'},
                       {'LLM_AUTH_MODE': 'api_key'}):
            with self.subTest(values=values), self.assertRaises(ModelError):
                self.settings(**values)
        settings = replace(self.settings(), base_url='https://untrusted.invalid/v1')
        with patch('inspectbeforebuy_api.llm.httpx.Client') as client:
            with self.assertRaises(ModelError):
                JsonModel(settings, token_provider=lambda: self.fail('Token accessed for untrusted endpoint')).complete([])
            client.assert_not_called()

    def test_auth_error_is_safe_and_stops_before_model_network(self):
        def unavailable():
            raise ArtifactError('private credential failure')
        with patch('inspectbeforebuy_api.llm.httpx.Client') as client:
            with self.assertRaisesRegex(ModelError, '^model_google_auth_unavailable$'):
                JsonModel(self.settings(), token_provider=unavailable).complete([])
            client.assert_not_called()

    def test_invalid_oauth_token_is_never_used(self):
        for token in ('', 'token\ninjected', None):
            with self.subTest(token=token), self.assertRaisesRegex(ModelError, 'model_google_token_invalid'):
                JsonModel(self.settings(), token_provider=lambda: token).complete([])

    def test_gcloud_user_selects_account_and_refreshes_only_after_cache_expires(self):
        clock = [1000.]
        with patch('inspectbeforebuy_api.object_storage.time.time', side_effect=lambda: clock[0]), \
             patch('inspectbeforebuy_api.object_storage.subprocess.run',
                   return_value=SimpleNamespace(stdout='fixture-oauth\n')) as command:
            token = GoogleToken('gcloud_user', account='fixture@example.invalid', command='/sdk/gcloud')
            self.assertEqual(token(), 'fixture-oauth')
            self.assertEqual(token(), 'fixture-oauth')
            self.assertEqual(command.call_count, 1)
            self.assertEqual(command.call_args.args[0], ['/sdk/gcloud', 'auth', 'print-access-token', '--account', 'fixture@example.invalid'])
            self.assertTrue(command.call_args.kwargs['capture_output'])
            self.assertNotIn('shell', command.call_args.kwargs)
            clock[0] += 301
            self.assertEqual(token(), 'fixture-oauth')
            self.assertEqual(command.call_count, 2)

    def test_gcloud_failure_never_exposes_stderr_or_creates_fallback_api_key(self):
        with patch('inspectbeforebuy_api.object_storage.subprocess.run', side_effect=
                subprocess.CalledProcessError(1, 'gcloud', stderr='private-token')):
            model = JsonModel(self.settings())
            with self.assertRaisesRegex(ModelError, '^model_google_auth_unavailable$') as error:
                model.complete([])
            self.assertNotIn('private-token', str(error.exception))

    def test_live_acceptance_runner_exercises_real_repository_and_http_contract_without_paid_calls(self):
        requests = []
        def handle(request):
            requests.append(request)
            body = json.loads(request.content)
            if len(requests) == 1:
                content = {'status': 'OK'}
            else:
                public = json.loads(body['messages'][-1]['content'])
                options = public['candidates']
                content = {**public['plan_context'], 'plan_id': 'vertex_fixture_plan', 'reason': 'Request the current battery evidence.',
                    'nodes': [
                        {'id': 'battery', 'kind': 'skill', 'name': 'battery_inspection', 'version': '1',
                         'params': {'candidate_ids': [options[0]['candidate_id']]}, 'depends_on': []},
                        {'id': 'collect', 'kind': 'tool', 'name': 'collect_evidence_actions', 'version': '1',
                         'params': {'groups': [{'$ref': 'battery.candidate_ids'}]}, 'depends_on': ['battery']}]}
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
                'message': {'content': json.dumps(content)}}], 'usage': {'prompt_tokens': 10, 'completion_tokens': 20}})
        bounded = BoundedModel(JsonModel(self.settings(), token_provider=lambda: 'fixture-oauth',
                                        transport=httpx.MockTransport(handle)))
        report = {'checks': {}, 'transport': 'http_fixture'}
        with patch.dict(os.environ, {'LLM_PROVIDER': 'offline', 'LLM_AUTH_MODE': 'api_key'}):
            check(bounded, report)
        self.assertEqual(len(requests), 3)
        self.assertEqual(report['checks']['untrusted_seller']['planner'], 'model')
        self.assertEqual(report['checks']['normal']['seller_update_87'], 'UNSUITABLE')
        self.assertTrue(all(c['status'] == 'SUCCEEDED' for c in bounded.calls))
        self.assertEqual(bounded.calls[0]['response_json'], {'status': 'OK'})
        self.assertTrue(report['checks']['normal']['restart_restored'])
        self.assertTrue(report['checks']['untrusted_seller']['seller_injection_in_model_input'])
        self.assertTrue(report['checks']['normal']['waiting_calls_zero'])
        self.assertNotIn('fixture-oauth', json.dumps(report))
        with self.assertRaisesRegex(ModelError, 'live_check_call_limit_exceeded'):
            bounded.complete([])
        self.assertEqual(len(requests), 3)


    def test_output_default_fits_structured_investigation_and_explicit_caps_still_win(self):
        self.assertEqual(ModelSettings().max_output_tokens, 4096)
        with patch('inspectbeforebuy_api.llm.runtime_env', return_value={'LLM_PROVIDER': 'offline'}):
            self.assertEqual(ModelSettings.from_env().max_output_tokens, 4096)
        with patch('inspectbeforebuy_api.llm.runtime_env', return_value={
                'LLM_PROVIDER': 'offline', 'LLM_MAX_OUTPUT_TOKENS': '512'}):
            self.assertEqual(ModelSettings.from_env().max_output_tokens, 512)


if __name__ == '__main__':
    unittest.main()
