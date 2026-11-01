import base64
import copy
import hashlib
import os
from pathlib import Path

import httpx
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from .ebay import EbayClient
from .ebay_routes import register_ebay_routes

from .ocr import inspect_attachment
from .planner import ASSESSMENT_FIELDS, REGISTRY, extract
from .profile_routes import profile_snapshot, register_profile_routes
from .tracking import add_guidance, add_reply, apply_update, correct_evidence, create_record, expire, mark_sent, refresh_analysis
from .tracking_models import Action, EvidenceCorrectionInput, ListingInput, RemoveDemoInput, ReplyInput, ReviewInput, SentInput, UpdateInput
from .tracking_store import Conflict, DemoRemovalForbidden, Store
from .vision_evidence import inspect_vision
from .object_storage import ArtifactError


def create_app(storage_root=None, rag_url=None, vision_url=None, ebay_client=None, *, agent_background=None, store=None):
    from .observability import RequestLogging, configure
    configure()
    root = Path(storage_root or os.getenv('TRACKING_ROOT') or Path(__file__).resolve().parents[4] / 'data/runtime')
    store = store or Store(root)
    root = store.root
    rag_url = rag_url or os.getenv('RAG_URL', 'http://rag:8001')
    vision_url = (vision_url or os.getenv('VISION_URL', 'http://vision:8002')).rstrip('/')
    app = FastAPI(title='InspectBeforeBuy', version='0.8.1')
    app.add_middleware(RequestLogging)
    ebay_client = ebay_client or EbayClient()
    app.state.store = store
    register_profile_routes(app, store, lambda record: add_guidance(refresh_analysis(record), rag_url))

    def image_body(entry):
        from .image_processing import image_body as normalize
        return normalize(entry)

    def process_images(entries, source_id, is_simulated, existing=()):
        from .image_processing import process_images as process
        images = process(entries, root, vision_url, source_id, is_simulated, existing,
                         attachment_reader=inspect_attachment, vision_reader=inspect_vision)
        for image in images:
            store.persist_image(image)
        return images

    @app.exception_handler(ArtifactError)
    async def artifact_unavailable(request, error):
        return JSONResponse(status_code=503, content={'detail': str(error)})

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

    @app.get('/ready')
    def ready():
        try:
            with store.connect() as db:
                db.execute('SELECT 1').fetchone()
        except Exception:
            return JSONResponse(status_code=503, content={'ready': False, 'reason': 'database_unavailable'})
        return {'ready': True, 'database': store.dialect, 'artifacts': store.artifacts.objects.backend}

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
        from .llm import ModelSettings
        return {'registry_version': REGISTRY['version'], 'ocr': bool(shutil.which('tesseract')),
                'llm_configured': ModelSettings.from_env().configured, 'vision_model': vision_ready,
                'purchase_agent': True,
                'buyer_profiles': True, 'buyer_profile_schema_version': '2.0', 'buyer_profile_assessment': True,
                'buyer_profile_removal': True,
                'evidence_assessment_schema_version': '2.0', 'evidence_corrections': True,
                'vision_integration': True, 'vision_evidence_schema_version': '3.0',
                'vision_evidence_policy': 'provisional_machine_signal_requires_front_screen_review',
                'demo_removal': True,
                'listing_removal': True, 'guided_inspections': True,
                'outreach': 'manual_or_labelled_simulation', 'ebay_send': False, 'ebay_import': True,
                'ebay_configured': ebay_client.settings.configured,
                'ebay_environment': ebay_client.settings.environment,
                'ebay_marketplace': ebay_client.settings.marketplace}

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
        body = payload.model_dump(exclude={'buyer_profile_id', 'buyer_profile_revision', 'creation_id'})
        if payload.listing_facts is None:
            body.pop('listing_facts')
        body['images'] = [image_body(i) for i in payload.images]
        snapshot = profile_snapshot(store, payload.buyer_profile_id, payload.buyer_profile_revision) if payload.buyer_profile_id is not None else None
        images = process_images(body['images'], 'listing', payload.is_simulated)
        record = add_guidance(create_record(body, images, snapshot), rag_url)
        digest = hashlib.sha256(payload.model_dump_json().encode()).hexdigest()
        return store.create(record, payload.creation_id, digest)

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
            store.remove_listing(tracker_id, payload.expected_revision)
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

    def mutate_with_guidance(tracker_id, payload, action, transform):
        body = action_body(payload, action)
        replay = store.replay(tracker_id, payload.event_id, body)
        if replay:
            return replay
        current = store.get(tracker_id)
        if current['revision'] != payload.expected_revision:
            raise Conflict('revision changed; refresh before submitting')
        prepared = add_guidance(transform(copy.deepcopy(current)), rag_url)
        return store.update(tracker_id, payload.event_id, payload.expected_revision, body, lambda _: prepared)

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
        prepared = add_guidance(add_reply(copy.deepcopy(record), payload.model_dump(), images, extraction), rag_url)
        return store.update(tracker_id, payload.event_id, payload.expected_revision, body, lambda _: prepared)

    @app.post('/trackers/{tracker_id}/update')
    def update(tracker_id: str, payload: UpdateInput):
        return mutate_with_guidance(tracker_id, payload, 'update', lambda r: apply_update(r, payload.model_dump()))

    @app.post('/trackers/{tracker_id}/correct-evidence')
    def correction(tracker_id: str, payload: EvidenceCorrectionInput):
        return mutate_with_guidance(tracker_id, payload, 'evidence_correction',
                      lambda r: correct_evidence(r, payload.model_dump()))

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
        return FileResponse(store.image_path(entry['sha256']), media_type=entry['media_type'])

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

    from .inspections import InspectionService, register_inspection_routes
    register_inspection_routes(app, InspectionService(store, ebay_client, root, vision_url))
    register_ebay_routes(app, store, ebay_client, process_images, rag_url)
    from .messaging_routes import register_messaging_routes
    register_messaging_routes(app, store, process_images)
    from .agent.routes import register_agent_routes
    register_agent_routes(app, store, process_images,
                          background=(os.getenv('AGENT_EMBEDDED_WORKER', '0') == '1') if agent_background is None else agent_background)
    from .investigation_routes import register_investigation_routes
    register_investigation_routes(app, store, ebay_client)
    return app


app = create_app()
