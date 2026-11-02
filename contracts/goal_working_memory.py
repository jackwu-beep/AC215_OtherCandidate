from typing import Literal

from pydantic import Field

from .investigation import Contract, Requirement


class GoalWorkingMemory(Contract):
    schema_version: Literal['goal-working-memory-v1'] = 'goal-working-memory-v1'
    context_id: str
    goal_id: str
    goal_revision: int
    requirements_revision: int
    strategy_revision: int
    role: Literal['goal', 'planner', 'reviewer', 'user']
    focus_candidate_id: str | None
    lifecycle: str
    request: str
    requirements: list[Requirement]
    deadline_at: str | None
    deadline_reached: bool
    value_priorities: list[dict]
    strategy: dict
    candidates: list[dict] = Field(max_length=40)
    candidate_counts: dict[str, int]
    next_steps: list[dict] = Field(max_length=40)
    recent_user_changes: list[dict] = Field(max_length=8)
    allowances: dict
    retention: dict
    review_rules: list[dict] = Field(default_factory=list, max_length=20)
    review_notes: list[dict] = Field(default_factory=list, max_length=20)
    candidate_feedback: list[dict] = Field(default_factory=list, max_length=40)
    marketplace_activity: dict = Field(default_factory=dict)
    device_evidence: Literal[False] = False
    grants_action_authority: Literal[False] = False
