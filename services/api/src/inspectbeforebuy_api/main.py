import base64
import copy
import hashlib
import os
from pathlib import Path

import httpx
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from .ocr import inspect_attachment
from .planner import ASSESSMENT_FIELDS, REGISTRY, extract
from .profile_routes import profile_snapshot, register_profile_routes
from .tracking import add_guidance, add_reply, apply_update, correct_evidence, create_record, expire, mark_sent, refresh_analysis
from .tracking_models import Action, EvidenceCorrectionInput, ListingInput, RemoveDemoInput, ReplyInput, ReviewInput, SentInput, UpdateInput
from .tracking_store import Conflict, DemoRemovalForbidden, Store
from .vision_evidence import inspect_vision


def create_app(storage_root=None, rag_url=None, vision_url=None):
    root = Path(storage_root or os.getenv('TRACKING_ROOT') or Path(__file__).resolve().parents[4] / 'data/runtime')
    store = Store(root)
    rag_url = rag_url or os.getenv('RAG_URL', 'http://rag:8001')
    vision_url = (vision_url or os.getenv('VISION_URL', 'http://vision:8002')).rstrip('/')
    app = FastAPI(title='InspectBeforeBuy', version='0.6.1')
    app.state.store = store
    register_profile_routes(app, store, lambda record: add_guidance(refresh_analysis(record), rag_url))

    def image_body(entry):
        body = entry.model_dump() if hasattr(entry, 'model_dump') else dict(entry)
        # Optional v3 metadata must not change historical v1/v2 action digests.
        for key in ('relevance', 'coverage'):
            if body.get(key) == 'unknown':
                body.pop(key)
        return body

    def process_images(entries, source_id, is_simulated, existing=()):
        images, known = [], {i['sha256']: i for i in existing}
        for entry in entries:
            entry = image_body(entry)
            try:
                digest = hashlib.sha256(base64.b64decode(entry['data_base64'], validate=True)).hexdigest()
            except ValueError as error:
                raise ValueError('invalid or oversized PNG/JPEG image') from error
            previous = known.get(digest)
            if previous is None:
                image = inspect_attachment(entry, root)
            else:
                image = copy.deepcopy(previous)
                old_view = image['view']
                if entry['view'] != old_view:
                    if old_view not in ('other', 'exterior') or entry['view'] != 'front_screen':
                        raise ValueError('the same image has conflicting views; retain its earlier provenance')
                    image.setdefault('metadata_history', []).append({'source_id': source_id,
                        'previous_view': old_view, 'reason': 'submitted image metadata explicitly identifies the phone front'})
                    image['view'] = 'front_screen'
                for key in ('relevance', 'coverage'):
                    incoming = entry.get(key, 'unknown')
                    prior = image.get(key, 'unknown')
                    if incoming != 'unknown' and prior != 'unknown' and incoming != prior:
                        raise ValueError('the same image has conflicting relevance or coverage metadata')
                    if incoming != 'unknown':
                        image[key] = incoming
                prior_association, incoming_association = image['association'], entry['association']
                if prior_association != 'unknown' and incoming_association != 'unknown' and prior_association != incoming_association:
                    raise ValueError('the same image has conflicting offered-unit or sample association')
                if prior_association == 'unknown' and incoming_association != 'unknown':
                    image.setdefault('association_history', []).append({'source_id': source_id,
                        'previous': prior_association, 'current': incoming_association})
                    image['association'] = incoming_association
                    for observation in image['observations']:
                        observation['association'] = incoming_association
            if image['view'] == 'front_screen':
                previous_vision = image.get('vision')
                needs_prediction = (previous_vision is None or previous_vision['status'] in ('unavailable', 'invalid_response')
                    or previous_vision.get('relevance') != image.get('relevance', 'unknown')
                    or previous_vision.get('coverage') != image.get('coverage', 'unknown'))
                if needs_prediction:
                    observation = inspect_vision(image, entry['data_base64'], vision_url, source_id, is_simulated)
                    image['vision'] = observation
                    if observation['evidence_id'] not in {o['evidence_id'] for o in image['observations']}:
                        image['observations'].append(observation)
            duplicate = next((i for i, value in enumerate(images) if value['sha256'] == digest), None)
            if duplicate is None:
                images.append(image)
            else:
                images[duplicate] = image
            known[digest] = image
        return images

    @app.exception_handler(KeyError)
    async def missing(request, error):
        return JSONResponse(status_code=404, content={'detail': 'tracker or attachment not found'})

    @app.exception_handler(Conflict)
    async def conflict(request, error):
        return JSONResponse(status_code=409, content={'detail': str(error)})

    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return JSONResponse(status_code=422, content={'detail': str(error)})

    @app.get('/health')
    def health():
        return {'service': 'api', 'status': 'ok', 'stage': 'tracking-mvp'}

    @app.get('/capabilities')
    async def capabilities():
        import shutil
        vision_ready = False
        try:
            async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
                response = await client.get(vision_url + '/ready')
            vision_ready = response.status_code == 200 and response.json().get('model_ready') is True
        except (httpx.HTTPError, ValueError):
            pass
        return {'registry_version': REGISTRY['version'], 'ocr': bool(shutil.which('tesseract')),
                'llm_configured': bool(os.getenv('DEEPSEEK_API_KEY')), 'vision_model': vision_ready,
                'buyer_profiles': True, 'buyer_profile_schema_version': '2.0', 'buyer_profile_assessment': True,
                'evidence_assessment_schema_version': '2.0', 'evidence_corrections': True,
                'vision_integration': True, 'vision_evidence_schema_version': '3.0',
                'vision_evidence_policy': 'provisional_machine_signal_requires_front_screen_review',
                'demo_removal': True,
                'outreach': 'manual_or_labelled_simulation', 'ebay_send': False, 'ebay_import': False}

    @app.get('/registry')
    def registry():
        return REGISTRY

    @app.post('/retrieve')
    async def retrieve(payload: dict = Body(...)):
        try:
            async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
                response = await client.post(rag_url + '/retrieve', json=payload)
            return JSONResponse(status_code=response.status_code, content=response.json())
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(502, 'Retrieval service is unavailable') from exc

    @app.post('/vision/predict')
    async def predict_image(payload: dict = Body(...)):
        try:
            async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
                response = await client.post(vision_url + '/predict', json=payload)
            return JSONResponse(status_code=response.status_code, content=response.json())
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(502, 'Vision service is unavailable') from exc

    @app.post('/trackers', status_code=201)
    def create(payload: ListingInput):
        # Profile metadata is separate from the frozen listing snapshot; legacy hashes stay stable.
        body = payload.model_dump(exclude={'buyer_profile_id', 'buyer_profile_revision'})
        if payload.listing_facts is None:
            body.pop('listing_facts')
        body['images'] = [image_body(i) for i in payload.images]
        snapshot = profile_snapshot(store, payload.buyer_profile_id, payload.buyer_profile_revision) if payload.buyer_profile_id is not None else None
        images = process_images(body['images'], 'listing', payload.is_simulated)
        record = add_guidance(create_record(body, images, snapshot), rag_url)
        return store.create(record)

    @app.get('/trackers')
    def trackers():
        records = []
        for record in store.list():
            updated = expire(record)
            if updated['status'] == 'NO_REPLY' and store.get(record['tracker_id'])['status'] != 'NO_REPLY':
                updated = store.update(record['tracker_id'], 'deadline_' + str(record['revision']), record['revision'],
                                       {'action': 'deadline_expired'}, expire)
            records.append(updated)
        return records

    @app.get('/trackers/{tracker_id}')
    def get(tracker_id: str):
        return store.get(tracker_id)

    @app.get('/trackers/{tracker_id}/history')
    def history(tracker_id: str):
        return store.history(tracker_id)

    @app.delete('/trackers/{tracker_id}')
    def remove_demo(tracker_id: str, payload: RemoveDemoInput):
        try:
            store.remove_demo(tracker_id, payload.expected_revision)
        except DemoRemovalForbidden as error:
            raise HTTPException(403, str(error)) from error
        return {'tracker_id': tracker_id, 'removed': True}

    def action_body(payload, action):
        body = {**payload.model_dump(), 'action': action}
        # Keep pre-existing event digests replayable when clients omit the new optional field.
        if body.get('listing_facts') is None:
            body.pop('listing_facts', None)
        if 'images' in body:
            body['images'] = [image_body(i) for i in body['images']]
        for key in ('front_screen_confirmed', 'sufficient_coverage'):
            if body.get(key) is False:
                body.pop(key)
        return body

    def mutate(tracker_id, payload, action, transform):
        body = action_body(payload, action)
        return store.update(tracker_id, payload.event_id, payload.expected_revision, body, transform)

    @app.post('/trackers/{tracker_id}/sent')
    def sent(tracker_id: str, payload: SentInput):
        return mutate(tracker_id, payload, 'sent', lambda r: mark_sent(r, payload.model_dump()))

    @app.post('/trackers/{tracker_id}/reply')
    def reply(tracker_id: str, payload: ReplyInput):
        body = action_body(payload, 'reply')
        replay = store.replay(tracker_id, payload.event_id, body)
        if replay:
            return replay
        record = store.get(tracker_id)
        if record['revision'] != payload.expected_revision:
            raise Conflict('revision changed; refresh before submitting')
        request = next((r for r in record['requests'] if r['request_id'] == payload.request_id), None)
        if request is None or request['status'] not in ('AWAITING_REPLY', 'NO_REPLY'):
            raise ValueError('reply must refer to an outstanding request on this tracker')
        if any(field not in ASSESSMENT_FIELDS for field in payload.declined_fields):
            raise ValueError('unknown declined field')
        if any(field not in request['fields'] for field in payload.declined_fields):
            raise ValueError('declined field was not requested')
        images = process_images(payload.images, 'reply_' + payload.event_id, record['is_simulated'], record['images'])
        extraction = extract(payload.message, 'reply_' + payload.event_id, record['use_llm'])
        return store.update(tracker_id, payload.event_id, payload.expected_revision, body,
            lambda r: add_guidance(add_reply(r, payload.model_dump(), images, extraction), rag_url))

    @app.post('/trackers/{tracker_id}/update')
    def update(tracker_id: str, payload: UpdateInput):
        return mutate(tracker_id, payload, 'update', lambda r: add_guidance(apply_update(r, payload.model_dump()), rag_url))

    @app.post('/trackers/{tracker_id}/correct-evidence')
    def correction(tracker_id: str, payload: EvidenceCorrectionInput):
        return mutate(tracker_id, payload, 'evidence_correction',
                      lambda r: add_guidance(correct_evidence(r, payload.model_dump()), rag_url))

    @app.post('/trackers/{tracker_id}/follow-up')
    def follow_up(tracker_id: str, payload: Action):
        def transform(record):
            if record['status'] != 'NO_REPLY':
                raise ValueError('follow-up only after no-reply deadline; unanswered reply gaps are drafted automatically')
            for request in record['requests']:
                if request['status'] == 'NO_REPLY':
                    request['status'] = 'CLOSED_NO_REPLY'
            return refresh_analysis(record)
        return mutate(tracker_id, payload, 'follow_up', transform)

    @app.get('/trackers/{tracker_id}/images/{image_id}')
    def image(tracker_id: str, image_id: str):
        entry = next((i for i in store.get(tracker_id)['images'] if i['image_id'] == image_id), None)
        if entry is None:
            raise KeyError(image_id)
        return FileResponse(root / 'attachments' / entry['sha256'], media_type=entry['media_type'])

    @app.post('/trackers/{tracker_id}/review-image')
    def review(tracker_id: str, payload: ReviewInput):
        def transform(record):
            entry = next((i for i in record['images'] if i['image_id'] == payload.image_id), None)
            if entry is None or entry['view'] not in ('exterior', 'front_screen'):
                raise ValueError('human crack review requires a front-screen or exterior image on this tracker')
            record['observations'].append({'field': 'visible_crack', 'value': payload.visible_crack,
                'evidence_id': 'review_' + payload.event_id, 'image_id': payload.image_id,
                'association': entry['association'], 'scope': 'image', 'method': 'buyer_image_review',
                **({'front_screen_confirmed': payload.front_screen_confirmed,
                    'sufficient_coverage': payload.sufficient_coverage} if payload.front_screen_confirmed or payload.sufficient_coverage
                    or entry['view'] == 'front_screen' else {})})
            for request in record['requests']:
                if request['status'] == 'DRAFT':
                    request['status'] = 'STALE'
            return refresh_analysis(record)
        return mutate(tracker_id, payload, 'human_image_review', transform)

    return app


app = create_app()
