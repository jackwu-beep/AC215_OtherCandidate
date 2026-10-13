"""Versioned buyer profiles, independent of the legacy evidence contracts.

Targets express exact model/lock/screen choices and minimum storage/battery or
maximum budget. These contracts do not assess evidence or rank candidates.
Unused criteria always serialize as an explicit object with a null target.
"""

import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .models import Identifier, Money

Importance = Literal['required', 'preferred', 'unused']


def normalize_phone_model(value: object) -> str:
    """Normalize an exact iPhone family/variant without inferring a device model."""
    if not isinstance(value, str):
        raise ValueError('model must be an exact iPhone name')
    text = ' '.join(value.strip().split())
    text = re.sub(r'^Apple\s+', '', text, flags=re.IGNORECASE)
    match = re.fullmatch(r'iPhone\s+(?P<family>[1-9][0-9]?|[4-6]s|X|XS|XR)(?:\s+(?P<variant>Pro Max|Pro|Plus|mini|Max|e))?',
                         text, flags=re.IGNORECASE)
    if match:
        family = match['family']
        family = family.upper() if family.lower() in ('x', 'xs', 'xr') else family.lower()
        variants = {'pro max': 'Pro Max', 'pro': 'Pro', 'plus': 'Plus', 'mini': 'mini', 'max': 'Max', 'e': 'e'}
        suffix = f" {variants[match['variant'].lower()]}" if match['variant'] else ''
        # A complete variant is required: an XS Max is distinct from an XS.
        return f'iPhone {family}{suffix}'
    se = re.fullmatch(r'iPhone\s+SE\s*\(\s*([123])(?:st|nd|rd)?\s+generation\s*\)', text, flags=re.IGNORECASE)
    if se:
        ordinal = {'1': '1st', '2': '2nd', '3': '3rd'}[se[1]]
        return f'iPhone SE ({ordinal} generation)'
    raise ValueError('provide one exact iPhone model, preserving its variant; SE requires its generation')


def normalize_storage_gb(value: object) -> int:
    """Return positive integer GB; advertised TB use decimal 1000 GB (Phase 0)."""
    if type(value) is int:
        if value > 0:
            return value
        raise ValueError('storage must be positive')
    if not isinstance(value, str):
        raise ValueError('storage must be integer GB or an explicit GB/TB string')
    match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*(GB|TB)\s*', value, flags=re.IGNORECASE)
    if not match:
        raise ValueError('storage strings require an unambiguous GB or TB unit')
    numerator, denominator = Decimal(match[1]).as_integer_ratio()
    scaled = numerator * (1000 if match[2].upper() == 'TB' else 1)
    if scaled <= 0 or scaled % denominator:
        raise ValueError('storage must resolve to positive integer GB')
    return scaled // denominator


def normalize_usd_money(value: object) -> Money:
    """Accept explicit USD cents or exact dollar strings/Decimals, never floats."""
    if isinstance(value, Money):
        return Money.model_validate(value.model_dump())
    if isinstance(value, dict):
        return Money.model_validate(value)
    if isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r'\$?\d+(?:\.\d{1,2})?', text):
            raise ValueError('USD dollars require at most two decimal places')
        amount = Decimal(text.removeprefix('$'))
    elif isinstance(value, Decimal):
        amount = value
    else:
        raise ValueError('use USD amount_minor cents or an exact dollar string')
    if not amount.is_finite() or amount < 0:
        raise ValueError('USD amount must be finite and nonnegative')
    numerator, denominator = amount.as_integer_ratio()
    cents = numerator * 100
    if cents % denominator:
        raise ValueError('USD amount must have integral cents')
    return Money(amount_minor=cents // denominator, currency='USD')


def known_purchase_total(item_price: Money | None, shipping: Money | None) -> Money | None:
    """Item plus known shipping, excluding taxes; missing shipping is not free."""
    if item_price is None or shipping is None:
        return None
    item = normalize_usd_money(item_price)
    delivery = normalize_usd_money(shipping)
    return Money(amount_minor=item.amount_minor + delivery.amount_minor, currency='USD')


class ProfileContract(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class Criterion(ProfileContract):
    importance: Importance = 'unused'

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema, handler):
        schema = handler(core_schema)
        # Dormant targets may be retained in saved fixture inputs and are ignored.
        # Active criteria require a non-null target of their own typed shape.
        target_schema = schema.get('properties', {}).get('target')
        if target_schema is not None:
            target_schema = dict(target_schema)
            target_schema.pop('default', None)
            if 'anyOf' in target_schema:
                target_schema['anyOf'] = [item for item in target_schema['anyOf'] if item != {'type': 'null'}]
            schema['properties']['target'] = {}
            schema['allOf'] = [{
                'if': {'required': ['importance'], 'properties': {'importance': {'enum': ['required', 'preferred']}}},
                'then': {'required': ['target'], 'properties': {'target': target_schema}},
            }, {
                'if': {'required': ['target'], 'properties': {'target': {'not': {'type': 'null'}}}},
                'then': {'required': ['importance']},
            }]
        return schema

    @model_validator(mode='before')
    @classmethod
    def drop_unused_target(cls, value):
        if isinstance(value, dict) and 'importance' not in value and value.get('target') is not None:
            raise ValueError('an explicit target requires its importance')
        if isinstance(value, dict) and value.get('importance', 'unused') == 'unused':
            # Preserve strict extra-key validation while discarding dormant targets.
            return {**value, 'target': None}
        return value

    @model_validator(mode='after')
    def target_required(self) -> Self:
        if self.importance != 'unused' and self.target is None:
            raise ValueError('required and preferred criteria need a target')
        return self


class ModelCriterion(Criterion):
    target: str | None = None

    @field_validator('target', mode='before')
    @classmethod
    def normalize(cls, value):
        return None if value is None else normalize_phone_model(value)


class StorageCriterion(Criterion):
    target: Annotated[int, Field(gt=0)] | None = None

    @field_validator('target', mode='before', json_schema_input_type=(
        Annotated[int, Field(gt=0)]
        | Annotated[str, Field(pattern=r'^\s*\d+(?:\.\d+)?\s*[GgTt][Bb]\s*$')]
        | None
    ))
    @classmethod
    def normalize(cls, value):
        return None if value is None else normalize_storage_gb(value)


class BudgetCriterion(Criterion):
    target: Money | None = None

    @field_validator('target', mode='before', json_schema_input_type=(
        Money
        | Annotated[str, Field(pattern=r'^\s*\$?\d+(?:\.\d{1,2})?\s*$')]
        | None
    ))
    @classmethod
    def normalize(cls, value):
        return None if value is None else normalize_usd_money(value)


class BatteryCriterion(Criterion):
    target: Annotated[float, Field(ge=0, le=100)] | None = None


class CarrierCriterion(Criterion):
    target: Literal['locked', 'unlocked'] | None = None


class ScreenCriterion(Criterion):
    target: Literal['no_visible_crack'] | None = None


class BuyerProfileRequirements(ProfileContract):
    schema_version: Literal['2.0'] = '2.0'
    model: ModelCriterion = Field(default_factory=ModelCriterion)
    storage: StorageCriterion = Field(default_factory=StorageCriterion)
    budget: BudgetCriterion = Field(default_factory=BudgetCriterion)
    battery: BatteryCriterion = Field(default_factory=BatteryCriterion)
    carrier: CarrierCriterion = Field(default_factory=CarrierCriterion)
    screen: ScreenCriterion = Field(default_factory=ScreenCriterion)

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema, handler):
        schema = handler(core_schema)
        for field in ('model', 'storage', 'budget', 'battery', 'carrier', 'screen'):
            criterion_schema = schema['properties'][field]
            schema['properties'][field] = {'anyOf': [criterion_schema, {'type': 'null'}]}
        return schema

    @field_validator('model', 'storage', 'budget', 'battery', 'carrier', 'screen', mode='before')
    @classmethod
    def null_means_unused(cls, value):
        return {'importance': 'unused', 'target': None} if value is None else value


class BuyerProfile(ProfileContract):
    schema_version: Literal['2.0'] = '2.0'
    profile_id: Identifier
    revision: Annotated[int, Field(ge=1)]
    name: Annotated[str, Field(min_length=1, max_length=100)]
    requirements: BuyerProfileRequirements
    created_at: str
    updated_at: str

    @field_validator('name')
    @classmethod
    def nonblank_name(cls, value):
        value = value.strip()
        if not value:
            raise ValueError('profile name cannot be blank')
        return value

    @field_validator('created_at', 'updated_at')
    @classmethod
    def timezone_timestamp(cls, value):
        try:
            timestamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError as error:
            raise ValueError('timestamp must use ISO 8601') from error
        if timestamp.utcoffset() is None:
            raise ValueError('timestamp must include a timezone')
        return value


SCHEMA_MODELS = (BuyerProfileRequirements, BuyerProfile)
