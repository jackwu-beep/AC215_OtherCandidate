from typing import Literal

from pydantic import Field

from .investigation import Contract


class GoalExperienceInput(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    expected_memory_revision: int = Field(default=0, ge=0)
    outcome: Literal['satisfied', 'problem', 'returned', 'decided_against', 'cancelled']
    lesson: str = Field(min_length=3, max_length=600)
    topics: list[Literal['general', 'price', 'storage', 'battery', 'condition', 'portability', 'compatibility', 'seller']] = Field(min_length=1, max_length=3)
    reuse_for_future: bool = False
    expires_in_days: int = Field(default=365, ge=1, le=365)
    confirmed: Literal[True]


class ForgetGoalExperience(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
