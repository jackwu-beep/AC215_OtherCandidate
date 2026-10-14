"""Versioned image-scoped machine evidence; classifier output is provisional.

Scores are uncalibrated softmax values. Caller-supplied view, relevance,
coverage, and unit association are declarations, not model detections.
"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Sha256 = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
Nonblank = Annotated[str, Field(min_length=1)]
Probability = Annotated[float, Field(ge=0, le=1)]
ImageView = Literal[
    'front_screen', 'battery_settings', 'device_info', 'account_settings',
    'parts_settings', 'back', 'exterior', 'other',
]


class VisionContract(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class VisionModelProvenance(VisionContract):
    model_version: Nonblank
    dataset_version: Nonblank
    head_sha256: Sha256
    backbone_sha256: Sha256
    preprocessing_version: Nonblank
    threshold: Annotated[float, Field(ge=0.5, le=1)]
    execution_mode: Literal['live'] = 'live'


class VisionEvidenceObservation(VisionContract):
    schema_version: Literal['3.0'] = '3.0'
    evidence_id: Nonblank
    image_id: Nonblank
    image_sha256: Sha256
    field: Literal['visible_crack'] = 'visible_crack'
    value: bool | None
    method: Literal['resnet18_classifier'] = 'resnet18_classifier'
    source_id: Nonblank
    association: Literal['unknown', 'seller_asserted_unit', 'sample']
    scope: Literal['image'] = 'image'
    image_view: ImageView
    relevance: Literal['phone_front', 'unrelated', 'unknown']
    coverage: Literal['full', 'partial', 'unknown']
    image_metadata_source: Literal['caller_declared'] = 'caller_declared'
    is_simulated: bool
    status: Literal['provisional', 'uncertain', 'abstained', 'skipped', 'unavailable', 'invalid_response']
    finding: Literal['crack', 'no_crack', 'abstain'] | None
    model_score: Probability | None
    score_type: Literal['softmax_uncalibrated'] | None
    probabilities: dict[str, Probability] | None
    model_provenance: VisionModelProvenance | None
    # Integration heuristic, not a newly calibrated threshold or asset change.
    classifier_floor: Literal[0.9] = 0.9
    reason: Nonblank
    independent_device_verification: Literal[False] = False

    @field_validator('evidence_id', 'image_id', 'source_id', 'reason')
    @classmethod
    def nonblank_text(cls, value):
        if not value.strip():
            raise ValueError('evidence identifiers and reasons must be nonblank')
        return value

    @field_validator('independent_device_verification', mode='before')
    @classmethod
    def no_independent_verification(cls, value):
        if value is not False:
            raise ValueError('machine evidence must explicitly remain unverified')
        return value

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema, handler):
        schema = handler(core_schema)
        schema['allOf'] = [
            {
                'if': {'required': ['status'], 'properties': {'status': {'enum': ['skipped', 'unavailable', 'invalid_response']}}},
                'then': {'properties': {name: {'type': 'null'} for name in (
                    'value', 'finding', 'model_score', 'score_type', 'probabilities', 'model_provenance')}},
            },
            {
                'if': {'required': ['status'], 'properties': {'status': {'const': 'provisional'}}},
                'then': {'properties': {
                    'value': {'type': 'boolean'}, 'image_view': {'const': 'front_screen'},
                    'relevance': {'const': 'phone_front'}, 'coverage': {'const': 'full'},
                    'finding': {'enum': ['crack', 'no_crack']}, 'model_score': {'type': 'number', 'minimum': 0.9, 'maximum': 1},
                    'score_type': {'const': 'softmax_uncalibrated'}, 'model_provenance': {'not': {'type': 'null'}},
                    'probabilities': {'type': 'object', 'required': ['crack', 'no_crack'], 'additionalProperties': False,
                                      'properties': {'crack': {'type': 'number', 'minimum': 0, 'maximum': 1},
                                                     'no_crack': {'type': 'number', 'minimum': 0, 'maximum': 1}}},
                }},
            },
            {
                'if': {'required': ['status'], 'properties': {'status': {'const': 'uncertain'}}},
                'then': {'properties': {
                    'value': {'type': 'null'}, 'image_view': {'const': 'front_screen'},
                    'relevance': {'const': 'phone_front'}, 'finding': {'enum': ['crack', 'no_crack']},
                    'model_score': {'type': 'number', 'minimum': 0.5, 'maximum': 1},
                    'score_type': {'const': 'softmax_uncalibrated'}, 'model_provenance': {'not': {'type': 'null'}},
                    'probabilities': {'type': 'object', 'required': ['crack', 'no_crack'], 'additionalProperties': False,
                                      'properties': {'crack': {'type': 'number', 'minimum': 0, 'maximum': 1},
                                                     'no_crack': {'type': 'number', 'minimum': 0, 'maximum': 1}}},
                }},
            },
            {
                'if': {'required': ['status'], 'properties': {'status': {'const': 'abstained'}}},
                'then': {'properties': {
                    'value': {'type': 'null'}, 'finding': {'const': 'abstain'},
                    'model_score': {'type': 'null'}, 'score_type': {'type': 'null'}, 'probabilities': {'type': 'null'},
                    'model_provenance': {'not': {'type': 'null'}},
                }},
            },
            {
                'if': {'required': ['value'], 'properties': {'value': {'const': True}}},
                'then': {'properties': {'finding': {'const': 'crack'}}},
            },
            {
                'if': {'required': ['value'], 'properties': {'value': {'const': False}}},
                'then': {'properties': {'finding': {'const': 'no_crack'}}},
            },
        ]
        return schema

    @model_validator(mode='after')
    def consistent(self) -> Self:
        failed = self.status in ('skipped', 'unavailable', 'invalid_response')
        if failed:
            if any(value is not None for value in (
                    self.value, self.finding, self.model_score, self.score_type,
                    self.probabilities, self.model_provenance)):
                raise ValueError('unexecuted or rejected predictions must not invent model results')
            return self
        if self.model_provenance is None:
            raise ValueError('accepted model results require live model provenance')
        if self.status == 'abstained':
            if self.finding != 'abstain' or any(value is not None for value in (
                    self.value, self.model_score, self.score_type, self.probabilities)):
                raise ValueError('abstention requires no value, score, or probabilities')
            return self
        if self.image_view != 'front_screen' or self.relevance != 'phone_front':
            raise ValueError('classification requires declared phone-front input')
        if self.finding not in ('crack', 'no_crack') or self.score_type != 'softmax_uncalibrated':
            raise ValueError('classification requires a crack label and uncalibrated score')
        if self.probabilities is None or set(self.probabilities) != {'crack', 'no_crack'}:
            raise ValueError('classification requires exactly both class probabilities')
        if abs(sum(self.probabilities.values()) - 1) > 1e-5:
            raise ValueError('class probabilities must sum to one')
        expected = 'no_crack' if self.probabilities['no_crack'] >= self.probabilities['crack'] else 'crack'
        if self.finding != expected or self.model_score is None:
            raise ValueError('finding must agree with the maximum probability')
        if abs(self.model_score - self.probabilities[self.finding]) > 1e-6:
            raise ValueError('reported score must match the selected probability')
        if self.model_score < self.model_provenance.threshold:
            raise ValueError('classification cannot fall below the model threshold')
        provisional = self.coverage == 'full' and self.model_score >= self.classifier_floor
        if self.status == 'provisional':
            if not provisional or self.value is not (self.finding == 'crack'):
                raise ValueError('provisional value requires complete declared coverage and heuristic score floor')
        elif self.status != 'uncertain' or provisional or self.value is not None:
            raise ValueError('incomplete or uncertain classifications cannot have a requirement value')
        return self


SCHEMA_MODELS = (VisionEvidenceObservation,)
