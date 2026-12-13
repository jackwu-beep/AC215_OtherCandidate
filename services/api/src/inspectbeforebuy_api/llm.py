"""Provider-neutral JSON completion boundary. Offline is an explicit, zero-network mode.

Models suggest actions; callers validate every suggestion against domain rules.
No provider name, model ID, or credential is embedded in business logic.
"""
from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlparse
from uuid import uuid4

import httpx

from .object_storage import ArtifactError, GoogleToken
from .config_env import runtime_env


class ModelError(ValueError):
    """Safe diagnostic without provider response bodies or credentials."""

    def __init__(self, code, *, receipt=None):
        super().__init__(code)
        self.receipt = receipt or {}


@dataclass(frozen=True)
class ModelSettings:
    provider: str = 'offline'
    base_url: str = ''
    model: str = ''
    api_key: str = field(default='', repr=False)
    timeout: float = 30
    max_output_tokens: int = 4096
    json_mode: bool = True
    call_cost_ceiling_usd: float = .05
    auth_mode: str = 'api_key'
    google_project: str = ''
    google_region: str = 'global'
    google_account: str = ''
    gcloud_command: str = 'gcloud'
    google_credentials_file: str = field(default='', repr=False)

    def vertex_base(self):
        if not re.fullmatch(r'[a-z][a-z0-9-]{4,61}[a-z0-9]', self.google_project):
            raise ModelError('invalid_vertex_project')
        if not re.fullmatch(r'[a-z][a-z0-9-]{0,62}', self.google_region):
            raise ModelError('invalid_vertex_region')
        host = ('aiplatform.googleapis.com' if self.google_region == 'global'
                else self.google_region + '-aiplatform.googleapis.com')
        return f'https://{host}/v1/projects/{self.google_project}/locations/{self.google_region}/endpoints/openapi'

    @classmethod
    def from_env(cls, role=None, *, env=None):
        env = dict(runtime_env() if env is None else env)
        if role not in (None, 'planner', 'reviewer', 'goal'):
            raise ModelError('unsupported_model_role')
        if role and env.get('LLM_PROVIDER', 'offline').lower() != 'offline':
            prefix = 'LLM_' + role.upper() + '_'
            overrides = {key[len(prefix):]: value for key, value in env.items() if key.startswith(prefix) and value != ''}
            if overrides.get('PROVIDER') and overrides['PROVIDER'] != env.get('LLM_PROVIDER'):
                for key in ('LLM_BASE_URL', 'LLM_API_KEY', 'LLM_MODEL', 'LLM_AUTH_MODE'):
                    env.pop(key, None)
            env.update({'LLM_' + key: value for key, value in overrides.items()})
        provider = env.get('LLM_PROVIDER', 'offline').lower()
        if provider not in ('offline', 'openai', 'deepseek', 'openai_compatible', 'vertex'):
            raise ModelError('unsupported_provider')
        key_name = {'deepseek': 'DEEPSEEK_API_KEY', 'openai': 'OPENAI_API_KEY'}.get(provider, '')
        base = env.get('LLM_BASE_URL') or {
            'openai': 'https://api.openai.com/v1', 'deepseek': 'https://api.deepseek.com',
        }.get(provider, '')
        settings = cls(provider, base.rstrip('/'), env.get('LLM_MODEL', ''),
                       env.get('LLM_API_KEY') or env.get(key_name, ''),
                       float(env.get('LLM_TIMEOUT_SECONDS', '30')),
                       int(env.get('LLM_MAX_OUTPUT_TOKENS', '4096')),
                       env.get('LLM_JSON_MODE', '1') == '1',
                       float(env.get('LLM_CALL_COST_CEILING_USD', '.05')),
                       ('api_key' if provider == 'offline' else
                        env.get('LLM_AUTH_MODE') or ('metadata' if provider == 'vertex' else 'api_key')),
                       env.get('LLM_GOOGLE_PROJECT') or env.get('GOOGLE_CLOUD_PROJECT', ''),
                       env.get('LLM_GOOGLE_REGION') or env.get('GOOGLE_CLOUD_LOCATION', 'global'),
                       env.get('LLM_GOOGLE_ACCOUNT', ''), env.get('LLM_GCLOUD_COMMAND') or 'gcloud',
                       env.get('GOOGLE_APPLICATION_CREDENTIALS', ''))
        if provider == 'vertex':
            expected = settings.vertex_base()
            if settings.base_url and settings.base_url != expected:
                raise ModelError('vertex_endpoint_must_match_project_and_region')
            settings = replace(settings, base_url=expected, api_key='')
            if settings.auth_mode not in ('gcloud', 'metadata', 'adc'):
                raise ModelError('unsupported_vertex_auth_mode')
        elif settings.auth_mode != 'api_key':
            raise ModelError('oauth_auth_requires_vertex_provider')
        if settings.timeout <= 0 or not 1 <= settings.max_output_tokens <= 16000 or not 0 < settings.call_cost_ceiling_usd <= 100:
            raise ModelError('invalid_model_limits')
        return settings

    @property
    def configured(self):
        if self.provider == 'vertex':
            return bool(self.google_project and self.model and self.base_url
                        and self.auth_mode in ('gcloud', 'metadata', 'adc'))
        return self.provider != 'offline' and bool(self.api_key and self.model and self.base_url)

    def public(self):
        return {'provider': self.provider, 'model': self.model, 'configured': self.configured,
                'mode': 'offline' if self.provider == 'offline' else 'live',
                'json_mode': self.json_mode, 'auth_mode': self.auth_mode}

    def execution_config(self):
        return {**self.public(), 'base_url': self.base_url, 'timeout': self.timeout,
                'max_output_tokens': self.max_output_tokens, 'call_cost_ceiling_usd': self.call_cost_ceiling_usd,
                'google_project': self.google_project, 'google_region': self.google_region}


@dataclass
class Completion:
    data: dict
    provider: str
    model: str
    usage: dict = field(default_factory=dict)
    request_id: str | None = None
    telemetry: dict = field(default_factory=dict)


def local_eval_campaign():
    parents = Path(__file__).resolve().parents
    if len(parents) <= 4:  # The runtime image uses /app/src/inspectbeforebuy_api/llm.py.
        return None
    binding = parents[4] / '.eval10-campaign'
    return json.loads(binding.read_text())['database'] if binding.is_file() else None


class JsonModel:
    def __init__(self, settings=None, *, transport=None, token_provider=None):
        self.settings = settings or ModelSettings.from_env()
        self.transport = transport
        self.token_provider = token_provider
        if self.settings.provider == 'vertex' and token_provider is None:
            mode = 'gcloud_user' if self.settings.auth_mode == 'gcloud' else self.settings.auth_mode
            self.token_provider = GoogleToken(mode, account=self.settings.google_account,
                                              command=self.settings.gcloud_command,
                                              credential_file=self.settings.google_credentials_file,
                                              quota_project=self.settings.google_project)

    def complete(self, messages):
        campaign = os.getenv('IBB_EVAL10_BUDGET_DB')
        if not campaign and self.settings.provider != 'offline' and not isinstance(self.transport, httpx.MockTransport):
            campaign = local_eval_campaign()
        if campaign:
            from .eval10.budget import EvalBudget
            return EvalBudget(campaign).complete(self, self._complete, messages,
                os.getenv('IBB_EVAL10_PHASE', 'formal'), os.getenv('IBB_EVAL10_LABEL', 'unspecified'))
        if os.getenv('IBB_PROVIDER_BUDGET_DB'):
            from .provider_budget import ProviderBudget
            return ProviderBudget(os.environ['IBB_PROVIDER_BUDGET_DB']).complete(self._complete, messages,
                None if os.environ['IBB_PROVIDER_BUDGET_ROUND'] == 'auto' else int(os.environ['IBB_PROVIDER_BUDGET_ROUND']),
                os.getenv('IBB_PROVIDER_BUDGET_LABEL', 'unspecified'))
        return self._complete(messages)

    def _complete(self, messages):
        from .observability import bound, emit, usage_fields
        attempt = {'model_call_id': uuid4().hex, 'dispatched': False,
            'origin': 'fixture' if isinstance(self.transport, httpx.MockTransport) else 'live_provider'}
        started = time.monotonic()
        with bound(model_call_id=attempt['model_call_id'], provider=self.settings.provider, model=self.settings.model):
            try:
                result = self._request(messages, attempt)
                result.telemetry = dict(attempt)
                emit('model.completed', status='SUCCEEDED', duration_ms=round((time.monotonic() - started) * 1000, 3),
                    provider_request_id=result.request_id, **attempt, **usage_fields(result.usage))
                return result
            except Exception as error:
                receipt = getattr(error, 'receipt', {})
                if isinstance(error, ModelError):
                    error.receipt.update(attempt)
                emit('model.completed', severity='ERROR', status='UNKNOWN' if str(error) in
                    ('model_timeout', 'model_connection_failed') else 'FAILED',
                    error_code=str(error) if isinstance(error, ModelError) else 'model_unexpected_error',
                    exception_type=type(error).__name__, provider_request_id=receipt.get('provider_request_id'),
                    duration_ms=round((time.monotonic() - started) * 1000, 3), **attempt, **usage_fields(receipt.get('usage')))
                raise

    def _request(self, messages, attempt):
        from .observability import emit
        cfg = self.settings
        if cfg.provider == 'offline':
            raise ModelError('offline_mode_no_model_call')
        if not cfg.configured:
            raise ModelError('model_configuration_incomplete')
        parsed = urlparse(cfg.base_url)
        if parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ModelError('model_base_url_requires_https')
        headers = {}
        if cfg.provider == 'vertex':
            if cfg.base_url != cfg.vertex_base():
                raise ModelError('vertex_endpoint_must_match_project_and_region')
            try:
                token = self.token_provider()
            except ArtifactError as error:
                raise ModelError('model_google_auth_unavailable') from error
            if not isinstance(token, str) or not token or any(c in token for c in ('\r', '\n')):
                raise ModelError('model_google_token_invalid')
            headers['X-Goog-User-Project'] = cfg.google_project
        else:
            token = cfg.api_key
        headers['Authorization'] = 'Bearer ' + token
        body = {'model': cfg.model, 'messages': messages, 'stream': False}
        # Omit temperature/reasoning parameters: model families accept different sets.
        body['max_completion_tokens' if cfg.provider == 'openai' else 'max_tokens'] = cfg.max_output_tokens
        if cfg.json_mode:
            body['response_format'] = {'type': 'json_object'}
        receipt = {}
        try:
            with httpx.Client(timeout=cfg.timeout, trust_env=False, transport=self.transport,
                              follow_redirects=False) as client:
                attempt['dispatched'] = True
                emit('model.dispatched', **attempt)
                response = client.post(cfg.base_url + '/chat/completions', json=body,
                                       headers=headers)
            receipt = {'provider_request_id': response.headers.get('x-request-id'), 'provider': cfg.provider, 'model': cfg.model}
            if response.status_code >= 400:
                try:
                    failure = response.json()
                except ValueError:
                    failure = {}
                if isinstance(failure, dict) and isinstance(failure.get('usage'), dict):
                    receipt['usage'] = failure['usage']
                raise ModelError('model_http_' + str(response.status_code), receipt=receipt)
            result = response.json()
            if not isinstance(result, dict):
                raise ModelError('model_output_invalid', receipt=receipt)
            usage = result.get('usage') or {}
            if isinstance(usage, dict) and isinstance(result.get('usageMetadata'), dict):
                usage = {**usage, 'provider_usage_metadata': result['usageMetadata']}
            receipt = {'provider_request_id': response.headers.get('x-request-id') or result.get('id'),
                'usage': usage, 'provider': cfg.provider, 'model': cfg.model}
            if result.get('error'):
                description = json.dumps(result['error'])[:3000]
                code = 'model_rate_limited' if re.search(r'throttl|too many|rate.?limit|quota', description, re.I) else 'model_provider_error'
                raise ModelError(code, receipt=receipt)
            choice = result['choices'][0]
            content = choice['message'].get('content')
            receipt.update(finish_reason=choice.get('finish_reason'))
            if isinstance(content, str):
                receipt['raw_content'] = content[:100000]
            if choice.get('finish_reason') not in (None, 'stop'):
                raise ModelError('model_output_incomplete', receipt=receipt)
            if not isinstance(content, str) or len(content) > 100000:
                raise ModelError('model_output_invalid', receipt=receipt)
            try:
                data = json.loads(content)
            except json.JSONDecodeError as error:
                raise ModelError('model_output_invalid', receipt=receipt) from error
            if not isinstance(data, dict):
                raise ModelError('model_output_not_object', receipt=receipt)
            return Completion(data, cfg.provider, cfg.model, usage,
                              response.headers.get('x-request-id') or result.get('id'))
        except httpx.TimeoutException as exc:
            raise ModelError('model_timeout') from exc
        except httpx.HTTPError as exc:
            raise ModelError('model_connection_failed') from exc
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise ModelError('model_output_invalid', receipt=receipt) from exc
