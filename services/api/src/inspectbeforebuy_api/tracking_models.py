from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from contracts.buyer_profiles import normalize_phone_model, normalize_storage_gb, normalize_usd_money
from contracts.models import Money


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


class ListingFacts(Input):
    """Advertised attributes; typed prices exclude tax and do not assume free shipping."""
    model: str | None = None
    storage_gb: int | str | None = None
    item_price: Money | None = None
    shipping_price: Money | None = None
    sale_type: Literal['fixed_price', 'auction', 'unknown'] = 'unknown'

    @field_validator('model', mode='before')
    @classmethod
    def model_name(cls, value):
        return None if value is None else normalize_phone_model(value)

    @field_validator('storage_gb', mode='before')
    @classmethod
    def storage(cls, value):
        return None if value is None else normalize_storage_gb(value)

    @field_validator('item_price', 'shipping_price', mode='before', json_schema_input_type=(
        Money | Annotated[str, Field(pattern=r'^\s*\$?\d+(?:\.\d{1,2})?\s*$')] | None
    ))
    @classmethod
    def money(cls, value):
        return None if value is None else normalize_usd_money(value)


class ListingInput(Input):
    creation_id: str | None = Field(default=None, min_length=1, max_length=160)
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
    listing_facts: ListingFacts | None = None

    @model_validator(mode='after')
    def pinned_profile(self):
        if (self.buyer_profile_id is None) != (self.buyer_profile_revision is None):
            raise ValueError('buyer_profile_id and buyer_profile_revision must be supplied together')
        return self


class Action(Input):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)


class RemoveDemoInput(Input):
    expected_revision: int = Field(ge=1)
    confirmation: bool

    @model_validator(mode='after')
    def confirmed(self):
        if self.confirmation is not True:
            raise ValueError('confirm permanent removal of this listing and its history')
        return self


class SentInput(Action):
    request_id: str
    mode: Literal['manual', 'simulation']
    confirmation: bool
    deadline_hours: int = Field(default=48, ge=1, le=168)


class ImageInput(Input):
    data_base64: str = Field(max_length=7000000)
    view: Literal['battery_settings', 'device_info', 'account_settings', 'parts_settings', 'exterior', 'front_screen', 'back', 'other']
    association: Literal['unknown', 'seller_asserted_unit', 'sample'] = 'unknown'
    relevance: Literal['phone_front', 'unrelated', 'unknown'] = 'unknown'
    coverage: Literal['full', 'partial', 'unknown'] = 'unknown'


class ReplyInput(Action):
    message: str = Field(default='', max_length=20000)
    request_id: str
    conversation_id: str = Field(default='', max_length=160)
    images: list[ImageInput] = Field(default_factory=list, max_length=2)
    context: Context | None = None
    associated_image_ids: list[str] = Field(default_factory=list, max_length=4)
    declined_fields: list[str] = Field(default_factory=list, max_length=10)
    listing_facts: ListingFacts | None = None


class UpdateInput(Action):
    goals: Goals | None = None
    context: Context | None = None
    status: Literal['active', 'sold', 'withdrawn'] | None = None
    variant: str | None = Field(default=None, max_length=300)
    asking_price: float | None = Field(default=None, ge=0)
    # A supplied object fully replaces the advertised facts; omission preserves them.
    listing_facts: ListingFacts | None = None


class ReviewInput(Action):
    image_id: str
    visible_crack: bool
    front_screen_confirmed: bool = False
    sufficient_coverage: bool = False


class EvidenceCorrectionInput(Action):
    superseded_ids: list[str] = Field(min_length=1, max_length=20)
    replacement_id: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=1000)

    @model_validator(mode='after')
    def explicit_correction(self):
        self.reason = self.reason.strip()
        if not self.reason or any(not value.strip() for value in self.superseded_ids):
            raise ValueError('correction needs explicit evidence IDs and a nonblank reason')
        if len(set(self.superseded_ids)) != len(self.superseded_ids) or self.replacement_id in self.superseded_ids:
            raise ValueError('correction IDs must be distinct and cannot supersede the replacement')
        return self

ListingInput.model_rebuild()
