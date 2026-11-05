import hashlib
import json
import os
import secrets
from types import SimpleNamespace

import httpx

from fastapi import HTTPException


class GoalAuth:
    def __init__(self):
        self.mode = os.getenv('IBB_GOAL_AUTH_MODE', 'token')
        self.tokens = json.loads(os.getenv('IBB_GOAL_USER_TOKENS', '{}'))
        minimum = 1 if os.getenv('IBB_GOAL_ALLOW_SHORT_TEST_TOKENS') == '1' else 32
        self.audience = os.getenv('IBB_GOAL_IAP_AUDIENCE', '')
        if self.mode not in ('token', 'iap'):
            raise ValueError('unsupported_goal_auth_mode')
        if self.mode == 'token' and (not isinstance(self.tokens, dict) or not self.tokens
                or any(not isinstance(t, str) or not t.strip() or len(t) < minimum for t in self.tokens.values())
                or len(set(self.tokens.values())) != len(self.tokens)):
            raise ValueError('goal_user_tokens_must_be_configured')
        if self.mode == 'iap' and not self.audience:
            raise ValueError('goal_iap_audience_required')

    def __call__(self, request):
        if self.mode == 'token':
            provided = request.headers.get('x-ibb-user-token') or request.headers.get('authorization', '').removeprefix('Bearer ')
            for identity, token in self.tokens.items():
                if secrets.compare_digest(provided.encode(), token.encode()):
                    return 'user_' + hashlib.sha256(identity.encode()).hexdigest()[:32]
        else:
            try:
                from google.oauth2.id_token import verify_token
                def transport(url, method='GET', body=None, headers=None, timeout=10, **kwargs):
                    response = httpx.request(method, url, content=body, headers=headers, timeout=timeout, trust_env=False)
                    return SimpleNamespace(status=response.status_code, data=response.content, headers=response.headers)
                claims = verify_token(request.headers.get('x-goog-iap-jwt-assertion', ''), transport, audience=self.audience,
                    certs_url='https://www.gstatic.com/iap/verify/public_key')
                if claims.get('iss') != 'https://cloud.google.com/iap' or not claims.get('sub'):
                    raise ValueError('invalid_iap_identity')
                return 'user_' + hashlib.sha256((claims['iss'] + ':' + claims['sub']).encode()).hexdigest()[:32]
            except Exception:
                pass
        raise HTTPException(401, 'Sign in with an authorized account')
