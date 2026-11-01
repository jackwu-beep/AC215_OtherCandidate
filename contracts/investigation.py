import math
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


Value = str | int | float | bool | None


class Requirement(Contract):
    requirement_id: str = Field(min_length=1, max_length=80)
    attribute: str = Field(min_length=1, max_length=100, pattern=r'^[a-z][a-z0-9_]*$')
    operator: Literal['eq', 'gte', 'lte', 'known'] = 'known'
    target: Value = None
    unit: str = Field(default='', max_length=40)
    evidence_kind: Literal['observation', 'seller_statement', 'manufacturer_spec', 'platform_policy', 'buyer_confirmation'] = 'observation'

    @model_validator(mode='after')
    def typed_target(self):
        if self.operator in ('gte', 'lte') and (type(self.target) not in (int, float) or not math.isfinite(self.target)):
            raise ValueError('numeric_requirement_target_required')
        if self.operator != 'known' and self.target is None:
            raise ValueError('requirement_target_required')
        return self


class Intent(Contract):
    use: str = Field(min_length=1, max_length=1500)
    requirements: list[Requirement] = Field(default_factory=list, max_length=20)

    @model_validator(mode='after')
    def unique(self):
        if len({r.requirement_id for r in self.requirements}) != len(self.requirements):
            raise ValueError('duplicate_requirement_id')
        return self


class Product(Contract):
    title: str = Field(min_length=1, max_length=500)
    category: str = Field(default='unknown', max_length=100)
    model: str = Field(default='', max_length=160)
    subject: str = Field(min_length=1, max_length=160)
    description: str = Field(default='', max_length=10000)
    attributes: dict[str, Value] = Field(default_factory=dict, max_length=100)
    listing_url: str = Field(default='', max_length=2000)


class Evidence(Contract):
    evidence_id: str = Field(min_length=1, max_length=160)
    attribute: str = Field(min_length=1, max_length=100)
    value: Value = None
    kind: Literal['observation', 'seller_statement', 'buyer_confirmation']
    text: str = Field(min_length=1, max_length=20000)
    subject: str = Field(min_length=1, max_length=160)
    time: Literal['current', 'past', 'conditional', 'unknown'] = 'unknown'
    certainty: Literal['asserted', 'negated', 'uncertain', 'unknown'] = 'unknown'
    supersedes: list[str] = Field(default_factory=list, max_length=10)


class Context(Contract):
    declined_attributes: list[str] = Field(default_factory=list, max_length=30)
    declined_human_attributes: list[str] = Field(default_factory=list, max_length=30)


class InvestigationInput(Contract):
    product: Product
    intent: Intent
    evidence: list[Evidence] = Field(default_factory=list, max_length=60)
    context: Context = Field(default_factory=Context)
    is_simulated: bool = False
    engine_version: Literal['investigator-v1'] = 'investigator-v1'
    initial_retrieval: bool = False

    @model_validator(mode='after')
    def unique(self):
        if len({r.evidence_id for r in self.evidence}) != len(self.evidence):
            raise ValueError('duplicate_evidence_id')
        validate_corrections([e.model_dump() for e in self.evidence])
        return self


def validate_corrections(entries):
    earlier = {}
    for entry in entries:
        for identity in entry.get('supersedes', []):
            old = earlier.get(identity)
            if not old or any(old[k] != entry[k] for k in ('attribute', 'subject', 'kind')):
                raise ValueError('invalid_evidence_correction')
        earlier[entry['evidence_id']] = entry


class Check(Contract):
    check_id: str | None = Field(default=None, pattern=r'^check_[0-9a-f]{24}$',
        description='Optional read-only existing check identity; omit for a new check. When present it must match the server-derived identity.')
    attribute: str = Field(min_length=1, max_length=100, pattern=r'^[a-z][a-z0-9_]*$')
    question: str = Field(min_length=1, max_length=1200)
    why_material: str = Field(min_length=1, max_length=1200)
    requirement_id: str | None = None
    importance: Literal['required', 'material', 'preferred'] = 'material'
    applicability: Literal['APPLICABLE', 'NOT_APPLICABLE', 'UNKNOWN'] = 'UNKNOWN'
    origin: Literal['buyer', 'model_prior', 'source'] = 'model_prior'
    source_ids: list[str] = Field(default_factory=list, max_length=12)
    evidence_kind: Literal['observation', 'seller_statement', 'manufacturer_spec', 'platform_policy', 'buyer_confirmation'] = 'observation'
    expected_boolean: bool | None = Field(default=None,
        description='Immutable desired buyer condition, never the observed answer. If buyer needs compatibility, this stays true even when actual compatibility is false; put the observed false in assertions.value.')
    operator: Literal['known', 'eq', 'gte', 'lte'] = 'known'
    target: Value = Field(default=None, description='Desired buyer comparison target for eq/gte/lte, never an observed result; known checks use null.')
    buyer_quote: str | None = Field(default=None, max_length=1500)

    @model_validator(mode='after')
    def numeric_target(self):
        if self.operator in ('gte', 'lte') and type(self.target) not in (int, float):
            raise ValueError('check_numeric_target_required')
        return self


class Assertion(Contract):
    attribute: str
    source_id: str
    quote: str = Field(min_length=6, max_length=20000)
    number_quote: str | None = Field(default=None, max_length=160)
    value: Value = None
    support: Literal['SUPPORTED', 'UNSUPPORTED', 'UNKNOWN'] = 'UNKNOWN'
    unit: Literal['offered', 'other', 'example', 'unknown'] = 'unknown'
    time: Literal['current', 'past', 'conditional', 'unknown'] = 'unknown'
    certainty: Literal['asserted', 'negated', 'uncertain', 'unknown'] = 'unknown'


class Assumption(Contract):
    assumption_id: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=1200)
    material: bool = True
    resolved: bool = False
    source_id: str | None = None
    quote: str | None = None


class ResearchAction(Contract):
    tool: Literal['search_knowledge', 'search_web', 'read_source', 'inspect_evidence', 'prepare_seller_question', 'request_human_check', 'search_community', 'read_comments']
    params: dict = Field(default_factory=dict)


class Review(Contract):
    coverage_complete: bool
    unsupported_claims: list[str] = Field(max_length=30)
    unresolved_conflicts: list[str] = Field(max_length=30)
    unverified_assumptions: list[str] = Field(max_length=30)
    reasonable_actions: bool
    reason: str = Field(min_length=1, max_length=2000)


class InvestigationDecision(Contract):
    schema_version: Literal['investigation-decision-v1']
    checks: list[Check] = Field(max_length=20)
    assertions: list[Assertion] = Field(max_length=30)
    assumptions: list[Assumption] = Field(max_length=20)
    actions: list[ResearchAction] = Field(max_length=3)
    disposition: Literal['CONTINUE', 'WAIT', 'FINISH']
    reason: str = Field(min_length=1, max_length=2000)
    review: Review | None


class PlannerDecision(Contract):
    schema_version: Literal['investigation-plan-v1']
    checks: list[Check] = Field(max_length=20)
    assertions: list[Assertion] = Field(max_length=30)
    assumptions: list[Assumption] = Field(max_length=20)
    actions: list[ResearchAction] = Field(max_length=3)
    disposition: Literal['CONTINUE', 'WAIT', 'FINISH']
    reason: str = Field(min_length=1, max_length=2000)


class ReviewIssue(Contract):
    kind: Literal['coverage', 'evidence', 'conflict', 'assumption', 'action']
    check_ids: list[str] = Field(default_factory=list, max_length=20)
    source_ids: list[str] = Field(default_factory=list, max_length=20)
    attribute: str | None = Field(default=None, max_length=100, pattern=r'^[a-z][a-z0-9_]*$')
    reason: str = Field(min_length=1, max_length=2000)
    required_fix: str = Field(min_length=1, max_length=2000)


class ReviewerDecision(Contract):
    model_config = ConfigDict(json_schema_extra={'allOf': [
        {'if': {'properties': {'decision': {'const': 'APPROVE'}}, 'required': ['decision']},
         'then': {'properties': {'issues': {'maxItems': 0}}}},
        {'if': {'properties': {'decision': {'const': 'REVISE'}}, 'required': ['decision']},
         'then': {'properties': {'issues': {'minItems': 1}}}},
    ]})
    schema_version: Literal['investigation-review-v1']
    decision: Literal['APPROVE', 'REVISE'] = Field(description='APPROVE requires issues=[]; REVISE requires one or more actionable blocking issues.')
    issues: list[ReviewIssue] = Field(max_length=30, description='Only problems that require a concrete correction. Never include passed checks, praise, or no-fix-required commentary. Must be empty for APPROVE.')
    notes: list[Annotated[str, Field(min_length=1, max_length=2000)]] = Field(default_factory=list, max_length=10,
        description='Optional non-blocking observations and explanation of passed checks.')
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode='after')
    def consistent(self):
        if (self.decision == 'APPROVE') != (not self.issues):
            raise ValueError('review_decision_issues_mismatch')
        return self


SCHEMA_MODELS = (PlannerDecision, ReviewerDecision)
