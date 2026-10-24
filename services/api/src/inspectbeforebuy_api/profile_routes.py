"""Reusable profiles with immutable revisions and explicit tracker reassessment."""
import copy
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path
from pydantic import Field, field_validator, model_validator

from contracts.buyer_profiles import BuyerProfile, BuyerProfileRequirements

from .tracking_models import Action, Input


class CreateBuyerProfile(Input):
    name: str = Field(min_length=1, max_length=100)
    requirements: BuyerProfileRequirements

    @field_validator('name')
    @classmethod
    def nonblank_name(cls, value):
        value = value.strip()
        if not value:
            raise ValueError('profile name cannot be blank')
        return value


class UpdateBuyerProfile(CreateBuyerProfile, Action):
    """PUT replaces name and all requirements; omitted criteria become unused."""


class RemoveBuyerProfile(Input):
    expected_revision: int = Field(ge=1)
    confirmation: bool

    @model_validator(mode='after')
    def confirmed(self):
        if self.confirmation is not True:
            raise ValueError('confirm permanent removal of this buyer profile and its revisions')
        return self


class LinkBuyerProfile(Action):
    profile_id: str | None = Field(min_length=1, max_length=160)
    profile_revision: int | None = Field(ge=1)

    @model_validator(mode='after')
    def pinned_pair(self):
        if (self.profile_id is None) != (self.profile_revision is None):
            raise ValueError('profile_id and profile_revision must be supplied together')
        return self


def profile_snapshot(store, profile_id, revision=None):
    try:
        profile = BuyerProfile.model_validate(store.get_buyer_profile(profile_id, revision))
    except KeyError as error:
        raise HTTPException(404, 'buyer profile or revision not found') from error
    return {'profile': profile.model_dump(mode='json'), 'applied_to_assessment': True}


def register_profile_routes(app: FastAPI, store, reassess):
    @app.post('/buyer-profiles', status_code=201, response_model=BuyerProfile)
    def create_profile(payload: CreateBuyerProfile):
        return store.create_buyer_profile(payload.name, payload.requirements.model_dump(mode='json'))

    @app.get('/buyer-profiles', response_model=list[BuyerProfile])
    def profiles():
        return store.list_buyer_profiles()

    @app.get('/buyer-profiles/{profile_id}', response_model=BuyerProfile)
    def get_profile(profile_id: str):
        return profile_snapshot(store, profile_id)['profile']

    @app.get('/buyer-profiles/{profile_id}/history', response_model=list[BuyerProfile])
    def history(profile_id: str):
        # Resolve first so the API consistently reports a profile-specific 404.
        profile_snapshot(store, profile_id)
        return store.buyer_profile_history(profile_id)

    @app.get('/buyer-profiles/{profile_id}/revisions/{revision}', response_model=BuyerProfile)
    def revision(profile_id: str, revision: Annotated[int, Path(ge=1)]):
        return profile_snapshot(store, profile_id, revision)['profile']

    @app.put('/buyer-profiles/{profile_id}', response_model=BuyerProfile)
    def update_profile(profile_id: str, payload: UpdateBuyerProfile):
        try:
            return store.update_buyer_profile(profile_id, payload.event_id, payload.expected_revision,
                                             payload.model_dump(mode='json'))
        except KeyError as error:
            raise HTTPException(404, 'buyer profile not found') from error

    @app.delete('/buyer-profiles/{profile_id}')
    def remove_profile(profile_id: str, payload: RemoveBuyerProfile):
        try:
            store.remove_buyer_profile(profile_id, payload.expected_revision)
        except KeyError as error:
            raise HTTPException(404, 'buyer profile not found') from error
        return {'profile_id': profile_id, 'removed': True}

    @app.post('/trackers/{tracker_id}/buyer-profile')
    def link_profile(tracker_id: str, payload: LinkBuyerProfile):
        body = {**payload.model_dump(), 'action': 'buyer_profile_link'}
        replay = store.replay(tracker_id, payload.event_id, body)
        if replay is not None:
            return replay
        snapshot = profile_snapshot(store, payload.profile_id, payload.profile_revision) if payload.profile_id is not None else None

        def transform(record):
            if snapshot is None:
                record.pop('buyer_profile', None)
            else:
                record['buyer_profile'] = copy.deepcopy(snapshot)
            for request in record['requests']:
                if request['status'] == 'DRAFT':
                    request['status'] = 'STALE'
            return reassess(record)

        current = store.get(tracker_id)
        from .tracking_store import Conflict
        if current['revision'] != payload.expected_revision:
            raise Conflict('revision changed; refresh before linking this profile')
        prepared = transform(copy.deepcopy(current))
        return store.update(tracker_id, payload.event_id, payload.expected_revision, body, lambda _: prepared)
