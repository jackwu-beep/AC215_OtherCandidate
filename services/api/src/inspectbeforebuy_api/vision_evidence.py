"""Fail-closed adapter to explicitly registered Vision model releases.

This module neither downloads models nor changes their validation threshold.
Its 0.9 score floor is a conservative workflow heuristic, not calibration.
Even a high-scoring complete image remains provisional machine evidence.
"""

import base64
import binascii
import hashlib
import json
from typing import Annotated, Literal, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from contracts.vision_evidence import VisionEvidenceObservation, VisionModelProvenance

# Supported assets are frozen in artifacts/vision/resnet18-head-v2/manifest.json.
# Pinning them here also works in the API image, which does not contain models.
EXPECTED_MODEL = {
    'model_version': 'resnet18-head-v2',
    'dataset_version': 'screen_crack_v1',
    'head_sha256': 'b9e00f90b8463f49a9a4a932bd2fccae213ab595c07a35669998e9cd29bc9cd7',
    'backbone_sha256': 'f37072fd47e89c5e827621c5baffa7500819f7896bbacec160b1a16c560e07ec',
    'preprocessing_version': 'rgb-letterbox-imagenet-v1',
    'threshold': 0.5,
    'execution_mode': 'live',
}
CLASSIFIER_FLOOR = 0.9
LAYER4_MODEL = {
    **EXPECTED_MODEL,
    'model_version': 'resnet18-layer4-gray-v1',
    'dataset_version': 'screen_crack_original_gray_v1',
    'head_sha256': '231736f22bfc4003143a4bde1e7edc6a81d0de5c3757f8cd617ba7e2d9ad8e87',
    'preprocessing_version': 'gray-letterbox-imagenet-v1',
}
SUPPORTED_MODELS = {model['model_version']: model for model in (EXPECTED_MODEL, LAYER4_MODEL)}


class PredictionResponse(BaseModel):
    """Validate response semantics beyond the Vision service's output model."""

    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    image_id: str
    image_sha256: Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
    scope: Literal['image']
    finding: Literal['crack', 'no_crack', 'abstain']
    model_score: Annotated[float, Field(ge=0, le=1)] | None
    score_type: Literal['softmax_uncalibrated'] | None
    probabilities: dict[str, Annotated[float, Field(ge=0, le=1)]] | None
    reason: str | None
    model_version: str
    dataset_version: str
    head_sha256: Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
    backbone_sha256: Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
    preprocessing_version: str
    threshold: Annotated[float, Field(ge=0.5, le=1)]
    execution_mode: Literal['live']
    independent_device_verification: Literal[False]

    @field_validator('independent_device_verification', mode='before')
    @classmethod
    def explicitly_unverified(cls, value):
        if value is not False:
            raise ValueError('Vision output must explicitly remain unverified')
        return value

    @model_validator(mode='after')
    def consistent(self, info: ValidationInfo) -> Self:
        expected = (info.context or {}).get('expected_model')
        if expected is None:
            expected = SUPPORTED_MODELS.get(self.model_version)
        if expected is None:
            raise ValueError('Vision response does not match a supported model release')
        for key, value in expected.items():
            if getattr(self, key) != value:
                raise ValueError('Vision response does not match the supported frozen model')
        if self.finding == 'abstain':
            if not self.reason or not self.reason.strip() or any(value is not None for value in (
                    self.model_score, self.score_type, self.probabilities)):
                raise ValueError('abstention requires a reason and no classification values')
            return self
        if self.reason is not None or self.model_score is None or self.score_type != 'softmax_uncalibrated':
            raise ValueError('classification requires an uncalibrated score and no abstention reason')
        if self.probabilities is None or set(self.probabilities) != {'crack', 'no_crack'}:
            raise ValueError('classification requires exactly two known class probabilities')
        if abs(sum(self.probabilities.values()) - 1) > 1e-5:
            raise ValueError('class probabilities must sum to one')
        expected = 'no_crack' if self.probabilities['no_crack'] >= self.probabilities['crack'] else 'crack'
        if self.finding != expected or abs(self.probabilities[self.finding] - self.model_score) > 1e-6:
            raise ValueError('finding and score must agree with class probabilities')
        if self.model_score < self.threshold:
            raise ValueError('classification below model threshold must abstain')
        return self


def validate_prediction_response(raw, image):
    result = PredictionResponse.model_validate(raw)
    if result.image_id != image['image_id'] or result.image_sha256 != image['sha256']:
        raise ValueError('Vision result does not identify the submitted image')
    return result


def _observation(image, source_id, is_simulated, **result):
    payload = {
        'image_id': image['image_id'], 'image_sha256': image['sha256'],
        'value': None, 'source_id': source_id,
        'association': image.get('association', 'unknown'), 'scope': 'image',
        'image_view': image['view'], 'relevance': image.get('relevance', 'unknown'),
        'coverage': image.get('coverage', 'unknown'), 'is_simulated': is_simulated,
        'finding': None, 'model_score': None, 'score_type': None, 'probabilities': None,
        'model_provenance': None, 'classifier_floor': CLASSIFIER_FLOOR,
        'independent_device_verification': False, **result,
    }
    # Source and result are included so an explicit later attempt retains its
    # own history; identical processing produces the same evidence identifier.
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    payload['evidence_id'] = 'vision_' + digest[:32]
    return VisionEvidenceObservation.model_validate(payload).model_dump(mode='json')


def inspect_vision(image: dict, raw_base64: str, vision_url: str, source_id: str, is_simulated: bool) -> dict:
    """Process an explicitly declared phone-front image without claiming proof.

    Unrelated, other-view, or unknown-relevance images are recorded as skipped
    rather than sent to a classifier that cannot detect their domain or view.
    HTTP/validation failures never interrupt OCR or seller tracking.
    """
    if image['view'] != 'front_screen':
        return _observation(image, source_id, is_simulated, status='skipped', reason='front_screen_view_required')
    if image.get('relevance', 'unknown') != 'phone_front':
        return _observation(image, source_id, is_simulated, status='skipped', reason='declared_phone_front_relevance_required')
    try:
        raw = base64.b64decode(raw_base64, validate=True)
    except (ValueError, binascii.Error):
        return _observation(image, source_id, is_simulated, status='invalid_response', reason='invalid_image_encoding')
    if hashlib.sha256(raw).hexdigest() != image['sha256']:
        return _observation(image, source_id, is_simulated, status='invalid_response', reason='submitted_image_hash_mismatch')
    try:
        with httpx.Client(timeout=httpx.Timeout(6, connect=2), trust_env=False) as client:
            response = client.post(vision_url.rstrip('/') + '/predict', json={
                'data_base64': raw_base64, 'image_id': image['image_id'], 'view_type': 'front_screen',
            })
        response.raise_for_status()
    except (httpx.HTTPError, httpx.InvalidURL):
        return _observation(image, source_id, is_simulated, status='unavailable', reason='vision_service_unavailable')
    try:
        result = validate_prediction_response(response.json(), image)
    except (ValueError, TypeError):
        return _observation(image, source_id, is_simulated, status='invalid_response', reason='invalid_or_mismatched_vision_response')
    provenance = VisionModelProvenance.model_validate({key: getattr(result, key) for key in EXPECTED_MODEL}).model_dump(mode='json')
    common = {
        'finding': result.finding, 'model_score': result.model_score, 'score_type': result.score_type,
        'probabilities': result.probabilities, 'model_provenance': provenance,
    }
    if result.finding == 'abstain':
        return _observation(image, source_id, is_simulated, **common, status='abstained', reason=result.reason)
    if image.get('coverage', 'unknown') != 'full':
        return _observation(image, source_id, is_simulated, **common, status='uncertain', reason='incomplete_or_unknown_front_screen_coverage')
    if result.model_score < CLASSIFIER_FLOOR:
        return _observation(image, source_id, is_simulated, **common, status='uncertain', reason='below_uncalibrated_integration_score_floor')
    return _observation(image, source_id, is_simulated, **common, value=result.finding == 'crack',
                        status='provisional', reason='machine_prediction_requires_human_review')
