from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class Goals(Input):
    minimum_battery: float | None = Field(default=None, ge=0, le=100)
    carrier_unlocked: bool = False
    account_unlocked: bool = False
    fully_working: bool = False
    no_cracks: bool = False
    parts: Literal['any', 'known_history', 'OEM'] = 'any'
    evidence: Literal['seller_statement', 'observable_artifact'] = 'observable_artifact'


class Context(Input):
    inventory: Literal['single', 'batch', 'unknown'] = 'unknown'
    access: Literal['available', 'unavailable', 'unknown'] = 'unknown'
    power: Literal['available', 'unavailable', 'unknown'] = 'unknown'
    parts_menu: Literal['available', 'unavailable', 'unknown'] = 'unknown'
    records: Literal['available', 'unavailable', 'unknown'] = 'unknown'
    sealed: bool = False


class ListingInput(Input):
    listing_id: str = Field(min_length=1, max_length=160)
    seller: str = Field(min_length=1, max_length=160)
    title: str = Field(min_length=1, max_length=500)
    description: str = Field(default='', max_length=20000)
    url: str = Field(default='', max_length=2000)
    variant: str = Field(default='', max_length=300)
    asking_price: float | None = Field(default=None, ge=0)
    goals: Goals = Field(default_factory=Goals)
    context: Context = Field(default_factory=Context)
    is_simulated: bool = False
    use_llm: bool = False
    images: list['ImageInput'] = Field(default_factory=list, max_length=4)
    buyer_profile_id: str | None = Field(default=None, min_length=1, max_length=160)
    buyer_profile_revision: int | None = Field(default=None, ge=1)

    @model_validator(mode='after')
    def pinned_profile(self):
        if (self.buyer_profile_id is None) != (self.buyer_profile_revision is None):
            raise ValueError('buyer_profile_id and buyer_profile_revision must be supplied together')
        return self


class Action(Input):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)


class SentInput(Action):
    request_id: str
    mode: Literal['manual', 'simulation']
    confirmation: bool
    deadline_hours: int = Field(default=48, ge=1, le=168)


class ImageInput(Input):
    data_base64: str = Field(max_length=7000000)
    view: Literal['battery_settings', 'device_info', 'account_settings', 'parts_settings', 'exterior', 'other']
    association: Literal['unknown', 'seller_asserted_unit', 'sample'] = 'unknown'


class ReplyInput(Action):
    message: str = Field(default='', max_length=20000)
    request_id: str
    conversation_id: str = Field(default='', max_length=160)
    images: list[ImageInput] = Field(default_factory=list, max_length=2)
    context: Context | None = None
    associated_image_ids: list[str] = Field(default_factory=list, max_length=4)
    declined_fields: list[str] = Field(default_factory=list, max_length=7)


class UpdateInput(Action):
    goals: Goals | None = None
    context: Context | None = None
    status: Literal['active', 'sold', 'withdrawn'] | None = None
    variant: str | None = Field(default=None, max_length=300)
    asking_price: float | None = Field(default=None, ge=0)


class ReviewInput(Action):
    image_id: str
    visible_crack: bool

ListingInput.model_rebuild()
