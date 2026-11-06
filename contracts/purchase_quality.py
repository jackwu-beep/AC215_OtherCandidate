from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from .investigation import Contract, Evidence, Requirement
from .purchase_goals import GoalLimits, GoalValuePriority


Eligibility = Literal['PASS', 'FAIL', 'UNKNOWN']
MissReason = Literal['not_discovered', 'screened_out', 'detail_not_read', 'not_allocated', 'evidence_unavailable', 'evidence_misread', 'review_blocked', 'budget_exhausted', 'deadline_reached', 'execution_failed', 'unexplained']


class QualityCandidate(Contract):
    candidate_id: str = Field(min_length=1, max_length=160)
    snapshot_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    seller_group: str = Field(min_length=1, max_length=160)
    snapshot_file: str = Field(min_length=1, max_length=500)


class QualityEvidenceEvent(Contract):
    candidate_id: str = Field(min_length=1, max_length=160)
    source_id: str = Field(min_length=1, max_length=160)
    available_after_seconds: int = Field(ge=0)
    action: Literal['read_source', 'ask_seller', 'inspect_unit', 'refresh_listing']
    artifact_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    artifact_file: str = Field(min_length=1, max_length=500)
    binding_reviewed: bool = False
    observations: list[Evidence] = Field(default_factory=list, max_length=30)


class QualityCase(Contract):
    schema_version: Literal['purchase-quality-case-v1'] = 'purchase-quality-case-v1'
    case_id: str = Field(min_length=1, max_length=160)
    category: Literal['phone', 'camera']
    split: Literal['development', 'validation', 'test']
    cohort: Literal['core', 'capacity_pressure'] = 'core'
    source_mode: Literal['synthetic', 'marketplace_snapshot']
    collected_at: str
    request: str = Field(min_length=3, max_length=3000)
    search_query: str | None = Field(default=None,min_length=2,max_length=300)
    deadline_seconds: int = Field(gt=0, le=2592000)
    budget_scope: Literal['before_tax', 'all_in']
    requirements: list[Requirement] = Field(min_length=1, max_length=20)
    value_priorities: list[GoalValuePriority] = Field(default_factory=list, max_length=4)
    limits: GoalLimits
    candidates: list[QualityCandidate] = Field(min_length=1, max_length=100)
    evidence_schedule: list[QualityEvidenceEvent] = Field(default_factory=list, max_length=500)

    @model_validator(mode='after')
    def identities(self):
        if datetime.fromisoformat(self.collected_at.replace('Z', '+00:00')).utcoffset() is None:
            raise ValueError('quality_timestamp_requires_timezone')
        if len({r.attribute for r in self.value_priorities}) != len(self.value_priorities):
            raise ValueError('quality_duplicate_value_priority')
        ids = [c.candidate_id for c in self.candidates]
        if len(set(ids)) != len(ids):
            raise ValueError('quality_duplicate_candidate')
        if any(e.candidate_id not in ids for e in self.evidence_schedule):
            raise ValueError('quality_evidence_candidate_unknown')
        for path in [c.snapshot_file for c in self.candidates] + [e.artifact_file for e in self.evidence_schedule]:
            if path.startswith(('/', '\\')) or '..' in path.replace('\\', '/').split('/'):
                raise ValueError('quality_artifact_path_must_be_relative')
        return self


class CandidateAnnotation(Contract):
    candidate_id: str = Field(min_length=1, max_length=160)
    eligibility: Eligibility
    worth_investigating: bool
    value_grade: int | None = Field(default=None, ge=0, le=3)
    source_ids: list[str] = Field(default_factory=list, max_length=50)
    reason: str = Field(min_length=3, max_length=2000)

    @model_validator(mode='after')
    def support(self):
        if self.eligibility in ('PASS', 'FAIL') and not self.source_ids:
            raise ValueError('quality_decided_label_requires_sources')
        if self.eligibility == 'PASS' and self.value_grade not in (1, 2, 3):
            raise ValueError('quality_pass_requires_positive_value_grade')
        if self.eligibility == 'FAIL' and self.value_grade != 0:
            raise ValueError('quality_fail_requires_zero_value_grade')
        if self.eligibility == 'UNKNOWN' and self.value_grade is not None:
            raise ValueError('quality_unknown_has_no_verified_value_grade')
        return self


class AnnotationSheet(Contract):
    case_id: str = Field(min_length=1, max_length=160)
    annotator_id: str = Field(min_length=1, max_length=160)
    attests_independent: Literal[True]
    labels: list[CandidateAnnotation] = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def unique(self):
        if len({c.candidate_id for c in self.labels}) != len(self.labels):
            raise ValueError('quality_duplicate_annotation')
        return self


class QualityGold(Contract):
    case_id: str = Field(min_length=1, max_length=160)
    annotator_ids: list[str] = Field(min_length=2, max_length=10)
    adjudicator_id: str | None = None
    labels: list[CandidateAnnotation] = Field(min_length=1, max_length=100)
    disputed_candidate_ids: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode='after')
    def provenance(self):
        if len(set(self.annotator_ids)) != len(self.annotator_ids):
            raise ValueError('quality_independent_annotators_required')
        if self.disputed_candidate_ids and (not self.adjudicator_id or self.adjudicator_id in self.annotator_ids):
            raise ValueError('quality_independent_adjudicator_required')
        if len({c.candidate_id for c in self.labels}) != len(self.labels):
            raise ValueError('quality_duplicate_gold')
        return self


class QualityTrace(Contract):
    case_id: str = Field(min_length=1, max_length=160)
    model_mode: Literal['fixture', 'native', 'stored_response', 'mixed']
    discovered: list[str] = Field(default_factory=list, max_length=100)
    screened: list[str] | None = Field(default=None, max_length=100)
    screening_exclusions: dict[str, str] = Field(default_factory=dict, max_length=100)
    detailed: list[str] = Field(default_factory=list, max_length=100)
    investigated: list[str] = Field(default_factory=list, max_length=100)
    ranked: list[str] = Field(default_factory=list, max_length=100)
    recommended: list[str] = Field(default_factory=list, max_length=100)
    miss_reasons: dict[str, MissReason] = Field(default_factory=dict, max_length=100)
    model_requests: int = Field(default=0, ge=0)
    search_requests: int = Field(default=0, ge=0)
    detail_requests: int = Field(default=0, ge=0)
    elapsed_seconds: int = Field(default=0, ge=0)
    error_code: str | None = None

    @model_validator(mode='after')
    def unique(self):
        for key in ('discovered', 'screened', 'detailed', 'investigated', 'ranked', 'recommended'):
            ids = getattr(self, key)
            if ids is not None and len(ids) != len(set(ids)):
                raise ValueError('quality_duplicate_trace_candidate')
        return self
