import hashlib
import json
import os
import secrets
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx

from fastapi import HTTPException


def showcase_code(booth_token):
    # Domain-separated from the permanent token. The private token never goes to the browser.
    digest = hashlib.sha256(('ibb-showcase-v1:' + booth_token).encode()).hexdigest()
    return f'{int(digest[:12], 16) % 100_000_000:08d}'


def guest_owner(provided, booth_token, now):
    # The temporary code admits a new visitor, never an existing booth or reviewer account.
    if not booth_token or len(booth_token) < 32 or now >= datetime(2026, 12, 21, 5, tzinfo=timezone.utc):
        return None
    match = re.fullmatch(r'showcase:([0-9]{8}):([0-9a-f]{32})', provided)
    if match and secrets.compare_digest(match[1], showcase_code(booth_token)):
        return 'user_' + hashlib.sha256(('showcase/session/' + match[2]).encode()).hexdigest()[:32]
    return None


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
            if os.getenv('IBB_DEPLOYMENT_PLATFORM') == 'kubernetes':
                owner = guest_owner(provided, self.tokens.get('booth-a'), datetime.now(timezone.utc))
                if owner:
                    return owner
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
