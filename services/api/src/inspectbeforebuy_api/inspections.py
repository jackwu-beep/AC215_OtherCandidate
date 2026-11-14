"""Saved, bounded inspections shared by the UI and future extraction/search clients.

Only the coordinator commits results. Photo workers can finish after a deadline
but cannot mutate trackers. SQLite transactions contain no network or OCR work.
"""
import base64
import copy
import hashlib
import json
import time
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from typing import Literal
from uuid import uuid4

from fastapi.responses import FileResponse
from pydantic import Field, model_validator

from .ocr import inspect_attachment, OCR_VERSION
from .tracking import refresh_analysis
from .requirements import requirement_reference
from .tracking_models import Action, Input, ImageInput
from .tracking_store import Conflict, now
from .vision_evidence import inspect_vision, SUPPORTED_MODELS


class InspectionInput(Input):
    event_id: str = Field(min_length=1, max_length=160)
    preview_id: str | None = None
    tracker_id: str | None = None
    expected_revision: int | None = Field(default=None, ge=1)
    image_ids: list[str] = Field(default_factory=list, max_length=12)
    gallery_start: int = Field(default=0, ge=0)

    @model_validator(mode='after')
    def target(self):
        if bool(self.preview_id) == bool(self.tracker_id):
            raise ValueError('provide exactly one preview_id or tracker_id')
        if self.tracker_id and self.expected_revision is None:
            raise ValueError('tracker inspection needs expected_revision')
        if self.preview_id and self.image_ids:
            raise ValueError('image_ids require a tracker')
        return self


ImageView = ImageInput.model_fields['view'].annotation
ImageAssociation = ImageInput.model_fields['association'].annotation


class ImageMetadata(Action):
    image_id: str
    view: ImageView
    association: ImageAssociation
    relevance: ImageInput.model_fields['relevance'].annotation = 'unknown'
    coverage: ImageInput.model_fields['coverage'].annotation = 'unknown'
    reason: str = Field(min_length=1, max_length=1000)

    @model_validator(mode='after')
    def reason_required(self):
        if not self.reason.strip():
            raise ValueError('explain this metadata correction')
        return self


class PhotoFinding(Input):
    field: str
    extracted_reading: object = None
    evidence_qualification: Literal['awaiting_association', 'sample_only', 'human_review_required', 'qualified_image']
    reason_code: str
    evidence_id: str
    image_id: str
    engine_version: str
    source_reference: str


def findings(image):
    rows = []
    for o in image.get('observations', []):
        kind = ('human_review_required' if o['method'] == 'resnet18_classifier' else
                'sample_only' if image['association'] == 'sample' else
                'awaiting_association' if image['association'] == 'unknown' else 'qualified_image')
        rows.append(PhotoFinding(field=o['field'], extracted_reading=o.get('value'),
            evidence_qualification=kind, reason_code=kind, evidence_id=o['evidence_id'],
            image_id=image['image_id'], engine_version=OCR_VERSION if o['method'] == 'tesseract_eng' else (o.get('model_provenance') or {}).get('model_version', 'unavailable'),
            source_reference='sha256:' + image['sha256']).model_dump())
    return rows


def retract_images(record, image_ids, event_id):
    ids = [o['evidence_id'] for o in record['observations'] if o.get('image_id') in image_ids]
    if ids:
        record.setdefault('evidence_retractions', []).append({'retraction_id': event_id,
            'evidence_ids': ids, 'source_id': event_id, 'reason': 'image metadata or processing superseded'})
    for q in record['requests']:
        if q['status'] == 'DRAFT':
            q['status'] = 'STALE'


class InspectionService:
    def __init__(self, store, client, root, vision_url, *, deadline=120, reader=inspect_attachment):
        self.store, self.client, self.root, self.vision_url = store, client, root, vision_url
        self.deadline, self.reader = deadline, reader
        self.workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix='photo')
        self.coordinator = ThreadPoolExecutor(max_workers=1, thread_name_prefix='inspection')

    def close(self):
        self.coordinator.shutdown(wait=False, cancel_futures=True)
        self.workers.shutdown(wait=False, cancel_futures=True)

    def start(self, payload):
        body = payload.model_dump()
        # Replay is checked before revision validation: retried submissions open the same run.
        run = dict(run_id='ins_' + uuid4().hex, status='queued', created_at=now(), updated_at=now(),
                   preview_id=payload.preview_id, tracker_id=payload.tracker_id, input=body,
                   images=[], failures=[], total=0, processed=0, message='Waiting for inspection',
                   engine_versions={'ocr': OCR_VERSION, 'vision': 'not_run'})
        if payload.preview_id:
            preview = self.store.ebay_preview(payload.preview_id)
            if preview['requires_variant_selection']:
                raise ValueError('select an exact variant before inspecting photos')
            run['buyer_requirements'] = copy.deepcopy(preview.get('buyer_requirements') or requirement_reference())
        else:
            record = self.store.get(payload.tracker_id)
            run['buyer_requirements'] = requirement_reference(record.get('buyer_profile'), record['goals'], record['context'])
        saved, created = self.store.save_inspection(run, (payload.tracker_id or payload.preview_id) + ':' + payload.event_id)
        if saved['input'] != body:
            raise Conflict('inspection event ID reused with different content')
        if created:
            self.coordinator.submit(self.execute, saved['run_id'])
        return saved

    def tasks(self, run):
        data = run['input']
        if run['tracker_id']:
            record = self.store.get(run['tracker_id'])
            if record['revision'] != data['expected_revision']:
                raise Conflict('Listing changed. Retry against its current revision.')
            images = record['images']
            if data['image_ids']:
                if any(i not in {r['image_id'] for r in images} for i in data['image_ids']):
                    raise ValueError('selected photo is not on this tracker')
                return [(None, i, record['is_simulated']) for i in images if i['image_id'] in data['image_ids']]
            gallery = record.get('ebay_source', {}).get('gallery')
            if not gallery:
                return [(None, i, record['is_simulated']) for i in images[:12]]
            return [(url, images, record['is_simulated']) for url in gallery[data['gallery_start']:data['gallery_start']+12]]
        preview = self.store.ebay_preview(run['preview_id'])
        return [(url, [], preview['environment'] == 'sandbox') for url in preview['items'][0]['gallery'][data['gallery_start']:data['gallery_start']+12]]

    def photo(self, task, run_id, deadline):
        if time.monotonic() >= deadline:
            raise TimeoutError()
        url, old, simulated = task
        raw = self.client.download_image(url) if url else base64.b64encode(self.store.image_bytes(old['sha256'])).decode()
        digest = hashlib.sha256(base64.b64decode(raw)).hexdigest()
        old = next((i for i in old if i['sha256'] == digest), {}) if isinstance(old, list) else old
        meta = {k: old.get(k, 'other' if k == 'view' else 'unknown') for k in ('view','association','relevance','coverage')}
        key = hashlib.sha256(json.dumps([digest, meta, OCR_VERSION, SUPPORTED_MODELS], sort_keys=True).encode()).hexdigest()
        image = self.store.cached_inspection_image(key)
        # An explicit inspection must observe the currently running model, including after rollback.
        # Keep OCR caching, but never reuse a front-screen classifier result across inspections.
        if meta['view'] == 'front_screen' or (image and image['view'] == 'front_screen'):
            image = None
        if not image:
            image = self.reader({'data_base64': raw, **meta}, self.root,
                                auto_detect=meta['view'] in ('other','exterior'), timeout=min(12, max(1, deadline-time.monotonic())))
            if image['view'] == 'front_screen':
                image['vision']=inspect_vision(image, raw, self.vision_url, run_id, simulated)
                image['observations'].append(image['vision'])
            self.store.persist_image(image)
            if image['view'] != 'front_screen' and image.get('processing_status') != 'service_unavailable' and not any(o.get('status') in ('unavailable','invalid_response') for o in image['observations']):
                self.store.cache_inspection_image(key, image)
        image = copy.deepcopy(image)
        for n, o in enumerate(image['observations']):
            o.update(evidence_id=run_id + '_' + digest[:16] + '_' + str(n), source_id=run_id)
        if image['view']=='front_screen':
            image['vision']=next((o for o in image['observations'] if o['method']=='resnet18_classifier'),{})
        if not url and 'gallery_index' in old: image['gallery_index']=old['gallery_index']
        image.update(source_reference=url or 'sha256:' + digest, inspection_id=run_id)
        image['findings'] = findings(image)
        return image

    def execute(self, run_id):
        try:
            run = self.store.update_inspection(run_id, status='running', message='Inspecting photos')
            if run['status'] != 'running':
                return
            tasks = self.tasks(run)
            self.store.update_inspection(run_id, total=len(tasks))
            deadline = time.monotonic() + self.deadline
            pending = {self.workers.submit(self.photo, task, run_id, deadline): n for n, task in enumerate(tasks)}
            images, failures = [], []
            while pending and time.monotonic() < deadline:
                if self.store.inspection(run_id)['status'] != 'running':
                    for f in pending: f.cancel()
                    return
                done, _ = wait(pending, timeout=min(.5, max(0, deadline-time.monotonic())), return_when=FIRST_COMPLETED)
                for f in done:
                    index = pending.pop(f)
                    try:
                        image = f.result()
                        image.setdefault('gallery_index', run['input']['gallery_start'] + index)
                        images.append(image)
                    except Exception:
                        failures.append({'photo': index+1, 'reason_code':'photo_processing_failed',
                                         'message':'Photo could not be processed. Retry or check the source image.'})
                self.store.update_inspection(run_id, images=sorted(images,key=lambda i:i['gallery_index']), failures=failures, processed=len(images)+len(failures))
            for f, index in pending.items():
                f.cancel()
                failures.append({'photo':index+1,'reason_code':'deadline_exceeded','message':'Run reached its 120-second deadline. Retry remaining photos.'})
            if self.store.inspection(run_id)['status'] != 'running':
                return
            # Deduplicate identical gallery bytes while retaining every original gallery reference in the source.
            images = list({i['image_id']: i for i in sorted(images,key=lambda i:i['gallery_index'])}.values())
            if run['tracker_id'] and images:
                def apply(record):
                    before = copy.deepcopy(record['analysis']['findings'])
                    retract_images(record, {i['image_id'] for i in images}, run_id)
                    by_id = {i['image_id']: i for i in record['images']}
                    by_id.update({i['image_id']: i for i in images})
                    record['images'] = list(by_id.values())
                    record.setdefault('inspection_run_ids', []).append(run_id)
                    record['observations'].extend(o for i in images for o in i['observations'])
                    refresh_analysis(record)
                    record['last_change'] = {'inspection_id':run_id,'before':before,'after':copy.deepcopy(record['analysis']['findings'])}
                    return record
                updated = self.store.update(run['tracker_id'], run_id, run['input']['expected_revision'], {'action':'inspection','run_id':run_id}, apply)
                revision = updated['revision']
            else:
                revision = None
            self.store.update_inspection(run_id, status='partial' if failures and images else 'failed' if failures else 'completed',
                                         images=images, failures=failures, processed=len(tasks)-len(pending),
                                         engine_versions={'ocr': OCR_VERSION, 'vision': ','.join(sorted({
                                             o['model_provenance']['model_version'] for i in images for o in i['observations']
                                             if o.get('model_provenance')})) or 'not_run'},
                                         applied_revision=revision, message='Inspection finished. Review extracted readings and evidence qualification.')
        except KeyError:
            self.store.update_inspection(run_id, status='cancelled', message='The listing or saved source no longer exists.')
        except Conflict as e:
            self.store.update_inspection(run_id, status='stale', message=str(e))
        except Exception:
            self.store.update_inspection(run_id, status='failed', message='Inspection could not finish. Retry this run.')


def register_inspection_routes(app, service):
    store = service.store
    app.state.inspections = service

    @asynccontextmanager
    async def lifespan(app):
        store.interrupt_inspections(older_than=time.time() - 180 if store.dialect == 'postgres' else None)
        yield
        service.close()

    app.router.lifespan_context=lifespan

    @app.post('/inspections', status_code=202)
    def start(payload: InspectionInput):
        return service.start(payload)

    @app.get('/inspections/{run_id}')
    def get(run_id: str):
        return store.inspection(run_id)

    @app.get('/inspections/{run_id}/images/{image_id}')
    def image(run_id: str, image_id: str):
        run = store.inspection(run_id)
        if run.get('tracker_id'): store.get(run['tracker_id'])
        entry = next((i for i in run['images'] if i['image_id'] == image_id), None)
        if not entry: raise KeyError(image_id)
        return FileResponse(store.image_path(entry['sha256']), media_type=entry['media_type'])

    @app.post('/trackers/{tracker_id}/image-metadata')
    def metadata(tracker_id: str, payload: ImageMetadata):
        body = {**payload.model_dump(), 'action':'image_metadata'}
        def apply(record):
            image = next((i for i in record['images'] if i['image_id'] == payload.image_id), None)
            if not image: raise KeyError(payload.image_id)
            record.setdefault('image_metadata_history', []).append({'event_id':payload.event_id, 'reason':payload.reason,
                'image_id':payload.image_id, 'before':{k:image.get(k) for k in ('view','association','relevance','coverage')},
                'after':payload.model_dump(include={'view','association','relevance','coverage'})})
            retract_images(record, {payload.image_id}, payload.event_id)
            image.update(payload.model_dump(include={'view','association','relevance','coverage'}), view_origin='human_correction')
            image['observations'], image['findings'] = [], []
            return refresh_analysis(record)
        updated = store.update(tracker_id, payload.event_id, payload.expected_revision, body, apply)
        run = service.start(InspectionInput(event_id='metadata_' + payload.event_id, tracker_id=tracker_id,
                            expected_revision=payload.expected_revision+1, image_ids=[payload.image_id]))
        return {'tracker':updated,'inspection':run}
