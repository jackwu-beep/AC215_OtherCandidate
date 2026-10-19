"""Review first, then import immutable server-side eBay preview data."""

from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import Field, model_validator

from .ebay import EbayError
from .profile_routes import profile_snapshot
from .requirements import requirement_reference
from .tracking import add_guidance, create_record
from .tracking_models import Context, Goals, Input, ListingInput


class PreviewInput(Input):
    url: str = Field(min_length=1, max_length=6000)
    goals: Goals | None = None
    context: Context | None = None
    buyer_profile_id: str | None = Field(default=None, min_length=1)
    buyer_profile_revision: int | None = Field(default=None, ge=1)

    @model_validator(mode='after')
    def pinned_pair(self):
        if (self.buyer_profile_id is None) != (self.buyer_profile_revision is None):
            raise ValueError('provide both buyer profile ID and revision')
        return self


class SelectedImage(Input):
    image_index: int = Field(ge=0)
    view: Literal['other', 'battery_settings', 'device_info', 'account_settings',
                  'parts_settings', 'exterior', 'front_screen', 'back'] = 'other'
    association: Literal['unknown', 'seller_asserted_unit', 'sample'] = 'unknown'
    relevance: Literal['unknown', 'phone_front', 'unrelated'] = 'unknown'
    coverage: Literal['unknown', 'full', 'partial'] = 'unknown'


class ImportInput(Input):
    preview_id: str = Field(min_length=1)
    confirmation: bool
    inspection_id: str | None = None
    goals: Goals = Field(default_factory=Goals)
    context: Context = Field(default_factory=Context)
    buyer_profile_id: str | None = Field(default=None, min_length=1)
    buyer_profile_revision: int | None = Field(default=None, ge=1)
    images: list[SelectedImage] = Field(default_factory=list, max_length=4)

    @model_validator(mode='after')
    def checked(self):
        if self.confirmation is not True:
            raise ValueError('confirm this reviewed listing before importing it')
        if (self.buyer_profile_id is None) != (self.buyer_profile_revision is None):
            raise ValueError('provide both buyer profile ID and revision')
        if len({i.image_index for i in self.images}) != len(self.images):
            raise ValueError('select each gallery image at most once')
        return self


def register_ebay_routes(app, store, client, process_images, rag_url):
    @app.exception_handler(EbayError)
    async def ebay_error(request, error):
        return JSONResponse(status_code=error.status, content={'detail': error.message, 'code': error.code},
                            headers={'Retry-After': error.retry_after} if error.retry_after else None)

    @app.post('/ebay/previews', status_code=201)
    def preview(payload: PreviewInput):
        snapshot = profile_snapshot(store, payload.buyer_profile_id, payload.buyer_profile_revision) if payload.buyer_profile_id else None
        fetched = client.fetch(payload.url)
        fetched['buyer_requirements'] = requirement_reference(snapshot,
            payload.goals.model_dump() if payload.goals else None, payload.context.model_dump() if payload.context else None)
        result = store.save_ebay_preview(fetched)
        # Raw responses remain server-side until explicitly inspected by source endpoint.
        return {k: v for k, v in result.items() if k != 'raw'}

    @app.get('/ebay/previews/{preview_id}')
    def saved_preview(preview_id: str):
        return {k:v for k,v in store.ebay_preview(preview_id).items() if k != 'raw'}

    @app.post('/ebay/imports')
    def import_listing(payload: ImportInput):
        preview = store.ebay_preview(payload.preview_id)
        if preview['requires_variant_selection']:
            raise ValueError('Select and preview a specific variant before importing this group listing.')
        item = preview['items'][0]
        source = {k: preview[k] for k in ('preview_id', 'canonical_url', 'legacy_item_id',
                  'marketplace', 'environment', 'fetched_at', 'sha256')}
        source.update(item_id=item['item_id'], condition=item['condition'], gallery=item['gallery'],
                      fact_sources=item['fact_sources'], warnings=item['warnings'],
                      text_sources=['/description', '/shortDescription', '/conditionDescription', '/localizedAspects'])
        # A repeated confirmation opens existing history, regardless of new input controls.
        existing = store.existing_ebay(source['environment'], source['marketplace'], source['item_id'])
        if existing:
            return {'tracker': existing, 'created': False}
        if item.get('unavailable_reason'):
            raise ValueError(item['unavailable_reason'])
        if datetime.now(timezone.utc) - datetime.fromisoformat(preview['fetched_at']) > timedelta(minutes=30):
            raise ValueError('This preview is older than 30 minutes. Fetch the listing again before importing.')
        if preview['environment'] != client.settings.environment or preview['marketplace'] != client.settings.marketplace:
            raise ValueError('The eBay environment changed. Fetch a new preview.')
        inspected = None
        if payload.inspection_id:
            run = store.inspection(payload.inspection_id)
            if run.get('preview_id') != payload.preview_id or run['status'] not in ('completed', 'partial'):
                raise ValueError('inspection must be finished and belong to this preview')
            if payload.images:
                raise ValueError('use either inspected gallery or manually selected photos')
            inspected = run['images']
        entries = []
        for image in payload.images:
            if image.image_index >= len(item['gallery']):
                raise ValueError('A selected photo is not in this listing preview.')
            entry = image.model_dump(exclude={'image_index'})
            entry['data_base64'] = client.download_image(item['gallery'][image.image_index])
            entries.append(entry)
        body = ListingInput.model_validate({
            'listing_id': 'ebay-' + item['item_id'].replace('|', '-'), 'seller': item['seller'],
            'title': item['title'], 'description': item['description'], 'url': preview['canonical_url'],
            'variant': item['item_id'], 'listing_facts': item['listing_facts'],
            'goals': payload.goals.model_dump(), 'context': payload.context.model_dump(),
            'is_simulated': preview['environment'] == 'sandbox', 'use_llm': False, 'images': entries})
        snapshot = profile_snapshot(store, payload.buyer_profile_id, payload.buyer_profile_revision) if payload.buyer_profile_id else None
        data = body.model_dump(exclude={'buyer_profile_id', 'buyer_profile_revision', 'creation_id'})
        images = inspected if inspected is not None else process_images(entries, 'listing', body.is_simulated)
        record = add_guidance(create_record(data, images, snapshot), rag_url)
        if payload.inspection_id: record['inspection_run_ids'] = [payload.inspection_id]
        record, created = store.create_ebay(record, source)
        return JSONResponse(status_code=201 if created else 200, content={'tracker': record, 'created': created})

    @app.get('/trackers/{tracker_id}/ebay-source')
    def source(tracker_id: str):
        record = store.get(tracker_id)
        if not record.get('ebay_source'):
            raise HTTPException(404, 'This tracker has no imported eBay source.')
        return store.ebay_preview(record['ebay_source']['preview_id'])
