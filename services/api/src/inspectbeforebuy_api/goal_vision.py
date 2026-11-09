import json
import os
from urllib.parse import urlsplit

import httpx

from contracts.vision_evidence import VisionModelProvenance
from .cloud_identity import identity_token
from .vision_evidence import SUPPORTED_MODELS, PredictionResponse


class GoalVision:
    def __init__(self, *, env=None):
        env = os.environ if env is None else env
        self.url = env.get('VISION_URL', 'http://vision:8002').rstrip('/')
        self.path = env.get('VISION_PREDICT_PATH', '/predict')
        self.audience = env.get('VISION_IAM_AUDIENCE') or self.url
        self.iam = env.get('IBB_GOAL_VISION_IAM') == '1'
        self.timeout = float(env.get('VISION_TIMEOUT_SECONDS', '30'))
        configured = env.get('IBB_GOAL_VISION_MANIFEST_JSON')
        self.expected = VisionModelProvenance.model_validate(json.loads(configured)).model_dump() if configured else None
        if self.url:
            parsed = urlsplit(self.url)
            if parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path:
                raise ValueError('invalid_vision_url')
            if self.iam and parsed.scheme != 'https':
                raise ValueError('vision_iam_requires_https')
        if not self.path.startswith('/') or self.path.startswith('//') or any(v in self.path for v in ('?', '#', '..', '\\')) or not 1 <= self.timeout <= 90:
            raise ValueError('invalid_vision_configuration')

    def public(self):
        return {'configured': bool(self.url), 'protocol': 'screen-crack-v1',
            'model_version': self.expected['model_version'] if self.expected else None,
            'supported_model_versions': [self.expected['model_version']] if self.expected else list(SUPPORTED_MODELS),
            'iam': self.iam, 'evidence_scope': 'provisional_image_signal'}

    def predict(self, payload, image_id, sha):
        if not self.url:
            raise ValueError('vision_not_configured')
        headers = {'Authorization': 'Bearer ' + identity_token(self.audience)} if self.iam else {}
        with httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False) as client:
            response = client.post(self.url + self.path, json={**payload, 'image_id': image_id}, headers=headers)
            response.raise_for_status()
            result = PredictionResponse.model_validate(response.json(), context={'expected_model': self.expected})
        if result.image_id != image_id or result.image_sha256 != sha:
            raise ValueError('vision_image_mismatch')
        return result.model_dump()
