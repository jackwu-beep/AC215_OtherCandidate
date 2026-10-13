"""Conservative, versioned assessment results for pinned buyer profiles.

These contracts extend the tracker without changing its original v1 evidence
bundle. Advertised listing attributes are distinct from observed device facts.
"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .buyer_profiles import normalize_phone_model
from .models import Identifier, Money

AssessmentField = Literal[
    'model', 'storage_gb', 'asking_price_plus_shipping',
    'battery_capacity_pct', 'carrier_lock', 'visible_crack',
]
AssessmentValue = str | int | float | bool | Money
SourceId = Annotated[str, Field(min_length=1)]  # Existing tracker IDs include colons.


class AssessmentContract(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class AssessmentProfileRef(AssessmentContract):
    profile_id: Identifier
    revision: Annotated[int, Field(ge=1)]


class AuxiliaryRequirementAssessment(AssessmentContract):
    """Explicit legacy checks retained alongside a linked buyer profile.

    A disclosed defect can conservatively stop a purchase without being
    mislabeled as an independently verified observation.
    """

    field: Literal['activation_lock', 'fully_working', 'parts_replacement', 'parts_origin']
    importance: Literal['required'] = 'required'
    evidence_status: Literal['SUPPORTED', 'CONFLICTING', 'UNKNOWN']
    requirement_status: Literal['MET', 'UNMET', 'UNKNOWN']
    declared_failure: bool = False
    claim_ids: list[SourceId]
    evidence_ids: list[SourceId]
    reason: Annotated[str, Field(min_length=1)]

    @model_validator(mode='after')
    def consistent(self) -> Self:
        if self.evidence_status != 'SUPPORTED' and self.requirement_status != 'UNKNOWN':
            raise ValueError('unverified auxiliary checks must remain unknown')
        if self.evidence_status == 'SUPPORTED' and self.requirement_status == 'UNKNOWN':
            raise ValueError('supported auxiliary checks must have a requirement outcome')
        if self.evidence_status == 'CONFLICTING' and self.declared_failure:
            raise ValueError('a conflicting disclosure cannot be treated as a resolved failure')
        return self


class BuyerRequirementAssessment(AssessmentContract):
    schema_version: Literal['2.0'] = '2.0'
    field: AssessmentField
    profile_criterion: Literal['model', 'storage', 'budget', 'battery', 'carrier', 'screen']
    importance: Literal['required', 'preferred']
    operator: Literal['eq', 'gte', 'lte']
    target: AssessmentValue
    observed_value: AssessmentValue | None
    declared_value: AssessmentValue | None
    evidence_status: Literal['SUPPORTED', 'CONFLICTING', 'UNKNOWN']
    requirement_status: Literal['MET', 'UNMET', 'UNKNOWN']
    scope: Literal['listing_attribute', 'seller_associated_settings', 'image']
    claim_ids: list[SourceId]
    evidence_ids: list[SourceId]
    active_source_ids: list[SourceId]
    superseded_source_ids: list[SourceId]
    discrepancy: bool
    material_conflict: bool
    basis: str
    reason: Annotated[str, Field(min_length=1)]
    device_verification: Literal['not_independently_verified'] = 'not_independently_verified'

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema, handler):
        schema = handler(core_schema)
        money_schema = next(dict(item) for item in schema['properties']['target']['anyOf'] if '$ref' in item)
        types = {
            'model': {'type': 'string', 'pattern': r'^iPhone (?:[1-9][0-9]?|[4-6]s|X|XS|XR)(?: (?:Pro Max|Pro|Plus|mini|Max|e))?$|^iPhone SE \([123](?:st|nd|rd) generation\)$'},
            'storage_gb': {'type': 'integer', 'minimum': 1},
            'asking_price_plus_shipping': money_schema,
            'battery_capacity_pct': {'type': 'number', 'minimum': 0, 'maximum': 100},
            'carrier_lock': {'type': 'string', 'enum': ['locked', 'unlocked']},
            'visible_crack': {'type': 'boolean'},
        }
        mapping = {'model': ('model', 'eq', 'listing_attribute'),
                   'storage_gb': ('storage', 'gte', 'listing_attribute'),
                   'asking_price_plus_shipping': ('budget', 'lte', 'listing_attribute'),
                   'battery_capacity_pct': ('battery', 'gte', 'seller_associated_settings'),
                   'carrier_lock': ('carrier', 'eq', 'seller_associated_settings'),
                   'visible_crack': ('screen', 'eq', 'image')}
        constraints = []
        for field, (criterion, operator, scope) in mapping.items():
            value_schema = types[field]
            constraints.append({
                'if': {'required': ['field'], 'properties': {'field': {'const': field}}},
                'then': {'properties': {
                    'profile_criterion': {'const': criterion}, 'operator': {'const': operator}, 'scope': {'const': scope},
                    'target': {'const': False} if field == 'visible_crack' else value_schema,
                    'observed_value': {'anyOf': [value_schema, {'type': 'null'}]},
                    'declared_value': {'anyOf': [value_schema, {'type': 'null'}]},
                }},
            })
        constraints.extend([{
            'if': {'required': ['evidence_status'], 'properties': {'evidence_status': {'enum': ['UNKNOWN', 'CONFLICTING']}}},
            'then': {'properties': {'observed_value': {'type': 'null'}, 'requirement_status': {'const': 'UNKNOWN'}}},
        }, {
            'if': {'required': ['evidence_status'], 'properties': {'evidence_status': {'const': 'SUPPORTED'}}},
            'then': {'properties': {'observed_value': {'not': {'type': 'null'}},
                                    'requirement_status': {'enum': ['MET', 'UNMET']},
                                    'active_source_ids': {'minItems': 1}, 'discrepancy': {'const': False}}},
        }, {
            'if': {'required': ['evidence_status'], 'properties': {'evidence_status': {'const': 'CONFLICTING'}}},
            'then': {'properties': {'discrepancy': {'const': True}}},
        }, {
            'if': {'required': ['discrepancy'], 'properties': {'discrepancy': {'const': True}}},
            'then': {'properties': {'evidence_status': {'const': 'CONFLICTING'}}},
        }, {
            'if': {'required': ['material_conflict'], 'properties': {'material_conflict': {'const': True}}},
            'then': {'properties': {'discrepancy': {'const': True}}},
        }])
        schema['allOf'] = constraints
        return schema

    @model_validator(mode='after')
    def consistent(self) -> Self:
        mapping = {'model': ('model', 'eq'), 'storage_gb': ('storage', 'gte'),
                   'asking_price_plus_shipping': ('budget', 'lte'),
                   'battery_capacity_pct': ('battery', 'gte'),
                   'carrier_lock': ('carrier', 'eq'), 'visible_crack': ('screen', 'eq')}
        if mapping[self.field] != (self.profile_criterion, self.operator):
            raise ValueError('field, buyer criterion, and operator must agree')
        expected_scope = ('listing_attribute' if self.field in ('model', 'storage_gb', 'asking_price_plus_shipping')
                          else 'image' if self.field == 'visible_crack' else 'seller_associated_settings')
        if self.scope != expected_scope:
            raise ValueError('assessment scope must agree with its field')
        for value in (self.target, self.observed_value, self.declared_value):
            if value is None:
                continue
            valid = (type(value) is str if self.field == 'model' else
                     type(value) is int and value > 0 if self.field == 'storage_gb' else
                     isinstance(value, Money) if self.field == 'asking_price_plus_shipping' else
                     type(value) in (int, float) and 0 <= value <= 100 if self.field == 'battery_capacity_pct' else
                     value in ('locked', 'unlocked') and type(value) is str if self.field == 'carrier_lock' else
                     type(value) is bool)
            if not valid:
                raise ValueError('assessment value does not match its field')
            if self.field == 'model' and normalize_phone_model(value) != value:
                raise ValueError('model assessment values must preserve the canonical exact variant')
        if self.field == 'visible_crack' and self.target is not False:
            raise ValueError('screen criterion targets absence of visible cracks')
        if self.evidence_status != 'SUPPORTED':
            if self.requirement_status != 'UNKNOWN' or self.observed_value is not None:
                raise ValueError('unverified or conflicting evidence cannot satisfy or fail a requirement')
        else:
            if self.observed_value is None or not self.active_source_ids or self.discrepancy:
                raise ValueError('supported assessment needs active, consistent evidence')
            actual = self.observed_value.amount_minor if isinstance(self.observed_value, Money) else self.observed_value
            target = self.target.amount_minor if isinstance(self.target, Money) else self.target
            met = actual >= target if self.operator == 'gte' else actual <= target if self.operator == 'lte' else actual == target
            if self.requirement_status != ('MET' if met else 'UNMET'):
                raise ValueError('requirement status must agree with target and observation')
        if self.evidence_status == 'CONFLICTING' and not self.discrepancy:
            raise ValueError('conflicting assessment must record a discrepancy')
        if self.discrepancy and self.evidence_status != 'CONFLICTING':
            raise ValueError('an active discrepancy must remain conflicting')
        if self.material_conflict and not self.discrepancy:
            raise ValueError('material conflict requires a discrepancy')
        if set(self.active_source_ids) & set(self.superseded_source_ids):
            raise ValueError('superseded evidence cannot remain active')
        return self


class BuyerEvidenceAssessment(AssessmentContract):
    schema_version: Literal['2.0'] = '2.0'
    profile_ref: AssessmentProfileRef
    listing_available: bool
    suitability: Literal['SUITABLE', 'UNSUITABLE', 'INSUFFICIENTLY_VERIFIED']
    criteria: list[BuyerRequirementAssessment]
    auxiliary_requirements: list[AuxiliaryRequirementAssessment] = Field(default_factory=list)
    all_device_facts_independently_verified: Literal[False] = False

    @model_validator(mode='after')
    def consistent(self) -> Self:
        if len({item.field for item in self.criteria}) != len(self.criteria):
            raise ValueError('buyer criterion assessments must be unique')
        if len({item.field for item in self.auxiliary_requirements}) != len(self.auxiliary_requirements):
            raise ValueError('auxiliary requirement assessments must be unique')
        required = [item for item in self.criteria if item.importance == 'required']
        all_required = required + self.auxiliary_requirements
        expected = ('UNSUITABLE' if not self.listing_available
                    or any(item.requirement_status == 'UNMET' for item in all_required)
                    or any(item.declared_failure for item in self.auxiliary_requirements)
                    else 'INSUFFICIENTLY_VERIFIED' if any(item.requirement_status == 'UNKNOWN' for item in all_required)
                    else 'SUITABLE')
        if self.suitability != expected:
            raise ValueError('suitability must reflect only required criteria and listing availability')
        return self


SCHEMA_MODELS = (BuyerRequirementAssessment, BuyerEvidenceAssessment)
