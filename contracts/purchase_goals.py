from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from .investigation import Contract, Evidence, Intent, Product, Requirement
from .buyer_profiles import BuyerProfile


class GoalLimits(Contract):
    model_requests: int = Field(default=24, ge=2, le=60)
    search_requests: int = Field(default=12, ge=1, le=48)
    candidate_details: int = Field(default=40, ge=1, le=40)
    investigations: int = Field(default=8, ge=1, le=40)
    parallel_investigations: int = Field(default=2, ge=1, le=2)
    strategy_changes: int = Field(default=2, ge=0, le=4)


class CreateGoal(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    request: str = Field(min_length=3, max_length=3000)
    search_query: str | None = Field(default=None, min_length=2, max_length=300)
    conditions_confirmed: bool = False
    purchase_notes: str = Field(default='',max_length=1200)
    requirements: list[Requirement] = Field(default_factory=list, max_length=20)
    category: str = Field(default='unknown', min_length=1, max_length=100)
    deadline_at: str | None = None
    delivery_country: str = Field(default='US', pattern=r'^[A-Z]{2}$')
    delivery_postal_code: str | None = Field(default=None, pattern=r'^[A-Za-z0-9 -]{2,12}$')
    budget_scope: Literal['all_in', 'before_tax'] = 'all_in'
    beneficiary: Literal['self', 'other'] = 'self'
    beneficiary_id: str | None = Field(default=None, min_length=1, max_length=100)
    soft_preferences: list[dict] = Field(default_factory=list, max_length=12)
    limits: GoalLimits = Field(default_factory=GoalLimits)
    is_simulated: bool = False

    @field_validator('request')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('goal_request_required')
        return value.strip()

    @field_validator('deadline_at')
    @classmethod
    def timestamp(cls, value):
        if value is not None and datetime.fromisoformat(value.replace('Z', '+00:00')).utcoffset() is None:
            raise ValueError('goal_deadline_requires_timezone')
        return value

    @model_validator(mode='after')
    def intent(self):
        Intent(use=self.request[:1500], requirements=self.requirements)
        return self


class ChangeGoal(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    request: str = Field(min_length=3, max_length=3000)
    requirements: list[Requirement] = Field(default_factory=list, max_length=20)


class GoalAction(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    action: Literal['pause', 'resume', 'cancel', 'purchased', 'search_again', 'refresh_candidate', 'replan', 'apply_preferences', 'apply_experiences', 'continue_candidate', 'archive', 'restore_archived']
    candidate_id: str | None = None


class GoalEvidence(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    evidence: list[Evidence] = Field(min_length=1, max_length=20)


class GoalObservationInput(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    text: str = Field(min_length=3, max_length=3000)
    kind: Literal['observation', 'seller_statement', 'buyer_confirmation'] = 'observation'


class GoalEvidencePreview(Contract):
    text: str = Field(default='',max_length=15000)
    kind: Literal['observation','seller_statement','buyer_confirmation'] = 'seller_statement'
    image_base64: str | None = Field(default=None,max_length=6000000)


class GoalCheckoutInput(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    total_minor: int = Field(gt=0, le=10000000, strict=True)
    item_minor: int | None = Field(default=None, gt=0, le=10000000, strict=True)
    includes_item_shipping_and_tax: Literal[True]


class GoalNegotiationInput(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    action: Literal['start', 'cancel'] = 'start'
    offer_item_minor: int | None = Field(default=None, gt=0, le=10000000, strict=True)
    max_item_minor: int | None = Field(default=None, gt=0, le=10000000, strict=True)
    max_rounds: int = Field(default=2, ge=1, le=3, strict=True)
    reply_hours: int = Field(default=24, ge=1, le=72, strict=True)

    @model_validator(mode='after')
    def bounded_offer(self):
        if self.action == 'start' and (self.offer_item_minor is None or self.max_item_minor is None
                or self.offer_item_minor > self.max_item_minor):
            raise ValueError('offer_and_limit_required_in_ascending_order')
        if self.action == 'cancel' and (self.offer_item_minor is not None or self.max_item_minor is not None):
            raise ValueError('cancel_does_not_change_offer_amounts')
        return self


class AddGoalCandidate(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    url: str = Field(min_length=8, max_length=2000)


class GoalAllowanceChange(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    limits: GoalLimits


class GoalRequirement(Requirement):
    buyer_quote: str = Field(min_length=1, max_length=1000)


class GoalPlan(Contract):
    schema_version: Literal['purchase-goal-plan-v1'] = 'purchase-goal-plan-v1'
    title: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=100)
    requirements: list[GoalRequirement] = Field(default_factory=list, max_length=20)
    queries: list[str] = Field(default_factory=list, max_length=3)
    model_options: list[str] = Field(default_factory=list, max_length=5)
    model_basis_source_ids: list[str] = Field(default_factory=list, max_length=8)
    clarifications: list[str] = Field(default_factory=list, max_length=3)
    rationale: str = Field(min_length=1, max_length=1600)


class PreferenceChange(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=0)
    category: str = Field(min_length=1, max_length=100, pattern=r'^[a-z][a-z0-9_-]*$')
    text: str = Field(max_length=2000)
    beneficiary_id: str | None = Field(default=None, min_length=1, max_length=100)
    source_quote: str | None = Field(default=None, max_length=3000)


class GoalInputRequest(Contract):
    request: str = Field(min_length=3, max_length=3000)
    search_query: str | None = Field(default=None, min_length=2, max_length=300)
    conditions: list[Requirement] | None = Field(default=None,max_length=20)
    selected_goal_id: str | None = None
    category: str = Field(default='unknown', max_length=100)
    timezone: str = 'America/New_York'
    source_kind: Literal['text', 'transcript'] = 'text'
    transcript_reviewed: bool = False
    budget_scope: Literal['all_in', 'before_tax'] = 'all_in'
    budget_usd: float | None = Field(default=None, gt=0)
    clear_budget: bool = False
    beneficiary_id: str | None = Field(default=None, min_length=1, max_length=100)
    beneficiary: Literal['self', 'other'] = 'self'
    decision_days: int | None = Field(default=None, ge=1, le=30)
    delivery_postal_code: str | None = Field(default=None, pattern=r'^[A-Za-z0-9 -]{2,12}$')
    limits: GoalLimits = Field(default_factory=GoalLimits)

    @model_validator(mode='after')
    def budget_choice(self):
        if self.clear_budget and self.budget_usd is not None:
            raise ValueError('cannot_set_and_clear_budget_together')
        return self


class CommitGoalInput(Contract):
    draft_id: str = Field(pattern=r'^gd_[0-9a-f]{32}$')
    event_id: str = Field(min_length=1, max_length=160)


class GoalSpecification(Contract):
    event_id: str = Field(min_length=1,max_length=160)
    expected_revision: int = Field(ge=1)
    search_query: str = Field(min_length=2,max_length=300)
    category: str = Field(min_length=1,max_length=100)
    conditions: list[Requirement] = Field(default_factory=list,max_length=20)
    budget_scope: Literal['all_in','before_tax'] = 'all_in'
    notes: str = Field(default='',max_length=1200)


class GoalComparison(Contract):
    candidate_ids: list[str] = Field(min_length=2,max_length=4)


class ImportGoalProfile(Contract):
    profile: BuyerProfile
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=0)
    beneficiary_id: str | None = Field(default=None, min_length=1, max_length=100)


class ManualGoalCandidate(Contract):
    product: Product
    evidence: list[Evidence] = Field(default_factory=list, max_length=40)


SCHEMA_MODELS = (GoalPlan,)


class GoalValuePriority(Contract):
    attribute: Literal['total_price_usd', 'storage_gb', 'battery_health_pct', 'shutter_count']
    direction: Literal['lower', 'higher']

    @model_validator(mode='after')
    def direction_matches(self):
        if (self.attribute in ('total_price_usd', 'shutter_count')) != (self.direction == 'lower'):
            raise ValueError('unsupported_value_direction')
        return self


class GoalValueChange(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    priorities: list[GoalValuePriority] = Field(max_length=4)
    confirmed: Literal[True]

    @model_validator(mode='after')
    def unique(self):
        if len({r.attribute for r in self.priorities}) != len(self.priorities):
            raise ValueError('duplicate_value_priority')
        return self


class GoalCandidateFeedback(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    action: Literal['reject', 'deeper', 'restore', 'forget_rule']
    reason_code: str = Field(default='not_for_me', max_length=100, pattern=r'^[a-z][a-z0-9_]*$')
    reason_codes: list[str] = Field(default_factory=list, max_length=12)
    note: str = Field(default='', max_length=500)
    scope: Literal['listing', 'goal'] = 'listing'

    @model_validator(mode='after')
    def unique_reasons(self):
        if len(set(self.reason_codes)) != len(self.reason_codes):
            raise ValueError('duplicate_feedback_reason')
        if any(not code or len(code) > 100 for code in self.reason_codes):
            raise ValueError('invalid_feedback_reason')
        return self


class GoalCandidateException(Contract):
    event_id: str = Field(min_length=1,max_length=160)
    expected_revision: int = Field(ge=1)
    candidate_version: int = Field(ge=1)
    action: Literal['accept','revoke']
    requirement_id: str = Field(min_length=1,max_length=100)
    proposal_id: str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')
    confirmed: Literal[True]


class GoalHandoffInput(Contract):
    requirements_revision: int = Field(ge=1)
    candidate_version: int = Field(ge=1)
    case_revision: int | None = Field(default=None, ge=1)
    listing_snapshot_sha256: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
