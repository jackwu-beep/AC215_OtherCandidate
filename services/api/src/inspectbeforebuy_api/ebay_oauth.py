import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import tempfile
import time
from contextlib import contextmanager
from urllib.parse import urlencode

import httpx

from .config_env import runtime_env
from .ebay import EbaySettings

BASE_SCOPE = 'https://api.ebay.com/oauth/api_scope'
IDENTITY_SCOPE = BASE_SCOPE + '/commerce.identity.readonly'
MESSAGE_SCOPE = BASE_SCOPE + '/commerce.message'
SCOPES = [BASE_SCOPE, IDENTITY_SCOPE, MESSAGE_SCOPE]


class BuyerAuthError(ValueError):
    pass


class BuyerOAuth:
    def __init__(self, root, *, settings=None, transport=None, clock=time.time):
        self.path = Path(root) / '.ebay-buyer-oauth.json'
        self.settings = settings or EbaySettings.from_env()
        self.transport, self.clock = transport, clock
        self.fingerprint = hashlib.sha256(self.settings.client_id.encode()).hexdigest()

    @contextmanager
    def locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path) + '.lock', os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def read(self):
        if not self.path.exists():
            return {}
        if self.path.stat().st_mode & 0o077:
            raise BuyerAuthError('buyer_token_file_must_be_private')
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            raise BuyerAuthError('buyer_token_file_invalid') from None
        if data.get('application') != self.fingerprint or data.get('environment') != self.settings.environment:
            raise BuyerAuthError('buyer_token_application_mismatch')
        return data

    def save(self, data):
        data.update(application=self.fingerprint, environment=self.settings.environment)
        fd, name = tempfile.mkstemp(dir=self.path.parent, prefix='.ebay-oauth-')
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(data, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def status(self):
        data = self.read()
        return {'configured': self.settings.configured, 'environment': self.settings.environment,
            'buyer_token_present': bool(data.get('access_token') or data.get('refresh_token')),
            'refresh_available': bool(data.get('refresh_token')),
            'message_scope_verified': bool(data.get('verified_at')),
            'buyer': data.get('buyer'), 'verified_at': data.get('verified_at'),
            'required_scopes': SCOPES, 'redirect_configured': bool(runtime_env().get('EBAY_REDIRECT_URI'))}

    def invalidate(self):
        with self.locked():
            data = self.read()
            data.pop('verified_at', None)
            self.save(data)

    def token_request(self, payload):
        if not self.settings.configured:
            raise BuyerAuthError('ebay_application_credentials_required')
        try:
            with httpx.Client(timeout=20, trust_env=False, transport=self.transport) as client:
                response = client.post(self.settings.origin + '/identity/v1/oauth2/token', data=payload,
                    auth=(self.settings.client_id, self.settings.client_secret))
            if response.status_code >= 300:
                try:
                    code = response.json().get('error', '')
                except ValueError:
                    code = ''
                allowed = {'invalid_client', 'invalid_grant', 'invalid_scope', 'unauthorized_client',
                    'unsupported_grant_type', 'server_error', 'temporarily_unavailable'}
                reason = ':' + code if code in allowed else ''
                raise BuyerAuthError('buyer_oauth_grant_rejected_' + str(response.status_code) + reason)
            data = response.json()
            if not isinstance(data.get('access_token'), str) or not isinstance(data.get('expires_in'), (int, float)):
                raise BuyerAuthError('buyer_oauth_response_invalid')
            return data
        except (httpx.HTTPError, ValueError) as error:
            if isinstance(error, BuyerAuthError):
                raise
            raise BuyerAuthError('buyer_oauth_service_unavailable') from None

    def token(self):
        with self.locked():
            data = self.read()
            if data.get('access_token') and data.get('expires_at', 0) > self.clock() + 60:
                return data['access_token']
            if not data.get('refresh_token'):
                raise BuyerAuthError('buyer_oauth_login_required')
            grant = self.token_request({'grant_type': 'refresh_token', 'refresh_token': data['refresh_token'],
                'scope': ' '.join(SCOPES)})
            data.update(access_token=grant['access_token'], expires_at=self.clock() + grant['expires_in'])
            if grant.get('refresh_token'):
                data['refresh_token'] = grant['refresh_token']
            self.save(data)
            return data['access_token']

    def import_tokens(self, grant):
        if not isinstance(grant, dict) or not isinstance(grant.get('refresh_token'), str) or not grant['refresh_token']:
            raise BuyerAuthError('buyer_refresh_token_required')
        with self.locked():
            self.save({'refresh_token': grant['refresh_token']})

    def begin(self):
        redirect = runtime_env().get('EBAY_REDIRECT_URI')
        if not redirect:
            raise BuyerAuthError('ebay_registered_runame_required')
        state = secrets.token_urlsafe(32)
        with self.locked():
            data = self.read()
            data.update(pending_state=hashlib.sha256(state.encode()).hexdigest(), pending_until=self.clock() + 600,
                pending_redirect=redirect)
            self.save(data)
        origin = 'https://auth.ebay.com' if self.settings.environment == 'production' else 'https://auth.sandbox.ebay.com'
        return origin + '/oauth2/authorize?' + urlencode({'client_id': self.settings.client_id,
            'redirect_uri': redirect, 'response_type': 'code', 'scope': ' '.join(SCOPES), 'state': state})

    def complete(self, code, state):
        with self.locked():
            data = self.read()
            digest = hashlib.sha256(state.encode()).hexdigest()
            if not secrets.compare_digest(data.get('pending_state', ''), digest) or data.get('pending_until', 0) < self.clock():
                raise BuyerAuthError('buyer_oauth_state_invalid_or_expired')
            redirect = data['pending_redirect']
            for key in ('pending_state', 'pending_until', 'pending_redirect'):
                data.pop(key, None)
            self.save(data)
            grant = self.token_request({'grant_type': 'authorization_code', 'code': code, 'redirect_uri': redirect})
            if not grant.get('refresh_token'):
                raise BuyerAuthError('buyer_refresh_token_required')
            self.save({'refresh_token': grant['refresh_token'], 'access_token': grant['access_token'],
                'expires_at': self.clock() + grant['expires_in']})

    def verify(self, *, reference_id=None, other_party_username=None):
        if not isinstance(reference_id, str) or not re.fullmatch(r'\d{9,15}', reference_id):
            raise BuyerAuthError('buyer_message_listing_reference_required')
        token = self.token()
        from .messaging import EbayMessageClient, MessageError
        client = EbayMessageClient(self.token, transport=self.transport, origin=self.settings.origin + '/commerce/message/v1')
        try:
            params = {'conversation_type': 'FROM_MEMBERS', 'limit': 1, 'offset': 0,
                'reference_id': reference_id, 'reference_type': 'LISTING'}
            if other_party_username:
                params['other_party_username'] = other_party_username
            client.request('GET', '/conversation', params=params)
        except MessageError:
            self.invalidate()
            raise
        origin = 'https://apiz.ebay.com' if self.settings.environment == 'production' else 'https://apiz.sandbox.ebay.com'
        try:
            with httpx.Client(timeout=20, trust_env=False, transport=self.transport) as http:
                response = http.get(origin + '/commerce/identity/v1/user/', headers={'Authorization': 'Bearer ' + token})
            if response.status_code != 200 or not response.json().get('username'):
                self.invalidate()
                raise BuyerAuthError('buyer_identity_not_verified')
            identity = response.json()
        except (httpx.HTTPError, ValueError) as error:
            if isinstance(error, BuyerAuthError):
                raise
            raise BuyerAuthError('buyer_identity_service_unavailable') from None
        with self.locked():
            data = self.read()
            if data.get('access_token') != token:
                raise BuyerAuthError('buyer_authorization_changed_during_verification')
            data.update(buyer=identity['username'], user_id=identity.get('userId'), verified_at=self.clock())
            self.save(data)
        return self.status()
