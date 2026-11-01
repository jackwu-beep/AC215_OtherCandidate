"""Explicit user commands and read-only purchase-task projections."""
from contextlib import asynccontextmanager
import threading
from typing import Literal

from pydantic import Field, model_validator

from ..llm import ModelSettings
from ..planner import ASSESSMENT_FIELDS, extract
from ..tracking import add_reply, refresh_analysis
from ..tracking_models import Action, ImageInput, Input
from .repository import AgentRepository, TERMINAL
from .worker import Worker


class Start(Input):
    tracker_id: str = Field(min_length=1, max_length=160)
    event_id: str = Field(min_length=1, max_length=160)


class Decision(Action):
    decision: Literal['purchased', 'declined', 'cancelled', 'reopen']


class SellerEvidence(Action):
    message: str = Field(default='', max_length=20000)
    images: list[ImageInput] = Field(default_factory=list, max_length=2)
    request_id: str | None = None
    conversation_id: str = Field(default='', max_length=160)
    @model_validator(mode='after')
    def nonempty(self):
        if not self.message.strip() and not self.images:
            raise ValueError('provide seller text or photos')
        return self


class HumanResponse(Action):
    task_id: str
    choice: Literal['no_crack', 'crack', 'cannot_judge']


def register_agent_routes(app, store, process_images, *, background=False):
    repo = AgentRepository(store)
    worker = Worker(store, inspection_service=app.state.inspections)
    app.state.purchase_agent = worker
    app.state.agent_repository = repo

    previous = app.router.lifespan_context
    @asynccontextmanager
    async def lifespan(app):
        async with previous(app):
            thread = None
            if background:
                thread = threading.Thread(target=worker.serve, name='purchase-agent', daemon=True)
                thread.start()
            try:
                yield
            finally:
                worker.close()
                if thread:
                    thread.join(timeout=2)
    app.router.lifespan_context = lifespan

    @app.get('/agent/capabilities')
    def capabilities():
        from .tools import ToolRuntime
        from .skills import SKILLS
        return {'schema_version': 'purchase-agent-v2', 'model': ModelSettings.from_env().public(),
                'plan_schema': 'purchase-dag-v1', 'tools': ToolRuntime.catalog(),
                'executable_skills': [{'name': name, 'version': s['version'], 'content_hash': s['content_hash']} for name, s in SKILLS.items()],
                'storage_backend': store.dialect, 'artifact_backend': store.artifacts.objects.backend,
                'durable_attempts': True, 'per_case_locks': store.dialect == 'postgres',
                'durable_events': True, 'parallel_waits': True,
                'automatic_seller_updates': True, 'automatic_evidence_reuse': True,
                'embedded_worker': background,
                'seller_send': 'per_listing_ebay_api' if app.state.messaging.auth.status()['message_scope_verified'] else 'manual',
                'purchase': 'buyer_records_outcome'}

    @app.post('/agent/runs', status_code=202)
    def start(payload: Start):
        return repo.start(payload.tracker_id, payload.event_id)

    @app.get('/agent/trackers/{tracker_id}')
    def by_tracker(tracker_id: str):
        return repo.for_tracker(tracker_id)

    @app.get('/agent/trackers')
    def summaries():
        return repo.summaries()

    @app.get('/agent/budget')
    def budget():
        import os
        import sqlite3
        from pathlib import Path
        path = os.getenv('IBB_PROVIDER_BUDGET_DB')
        if not path:
            return {'enabled': False, 'remaining': None, 'exhausted': False}
        if not Path(path).exists():
            return {'enabled': True, 'limit': 6, 'used': 0, 'remaining': 6, 'exhausted': False}
        with sqlite3.connect('file:' + str(Path(path).resolve()) + '?mode=ro', uri=True) as db:
            total = db.execute('SELECT total_limit FROM provider_budget_policy WHERE id=1').fetchone()[0]
            used = db.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0]
        return {'enabled': True, 'limit': total, 'used': used, 'remaining': max(0, total - used), 'exhausted': used >= total}

    @app.get('/agent/runs/{run_id}')
    def get(run_id: str):
        return repo.get(run_id)

    @app.get('/agent/runs/{run_id}/trace')
    def trace(run_id: str):
        return repo.trace(run_id)

    @app.post('/agent/runs/{run_id}/decision')
    def decide(run_id: str, payload: Decision):
        return repo.lifecycle(run_id, payload.event_id, payload.expected_revision, payload.decision)

    @app.post('/agent/runs/{run_id}/evidence', status_code=202)
    def evidence(run_id: str, payload: SellerEvidence):
        run = repo.get(run_id)
        record = store.get(run['tracker_id'])
        body = {**payload.model_dump(), 'action': 'agent_seller_evidence'}
        replay = store.replay(record['tracker_id'], payload.event_id, body)
        if replay:
            return {'tracker': replay, 'run': repo.get(run_id)}
        from ..tracking_store import Conflict
        if record['revision'] != payload.expected_revision:
            raise Conflict('listing changed; refresh before recording evidence')
        images = process_images(payload.images, 'reply_' + payload.event_id, record['is_simulated'], record['images'])
        extraction = extract(payload.message, 'reply_' + payload.event_id, False)
        def apply(current):
            request = next((r for r in current['requests'] if r['request_id'] == payload.request_id), None) if payload.request_id else None
            if payload.request_id and request is None:
                raise ValueError('seller request is not on this listing')
            if request is None or request['status'] not in ('AWAITING_REPLY', 'NO_REPLY'):
                # Unsolicited new evidence is valid even after a recommendation.
                request = {'request_id': 'incoming_' + payload.event_id, 'text': '',
                           'fields': sorted({f['field'] for f in current['analysis']['findings']} & ASSESSMENT_FIELDS),
                           'gap_ids': [], 'status': 'AWAITING_REPLY', 'sent_at': None,
                           'mode': 'incoming_evidence', 'deadline': None}
                current['requests'].append(request)
            return add_reply(current, {'event_id': payload.event_id, 'request_id': request['request_id'],
                'message': payload.message, 'conversation_id': payload.conversation_id,
                'context': None, 'associated_image_ids': [], 'declined_fields': []}, images, extraction)
        updated = store.update(record['tracker_id'], payload.event_id, payload.expected_revision, body, apply)
        return {'tracker': updated, 'run': repo.get(run_id)}

    @app.post('/agent/runs/{run_id}/human-response', status_code=202)
    def human_response(run_id: str, payload: HumanResponse):
        run = repo.get(run_id)
        record = store.get(run['tracker_id'])
        body = {**payload.model_dump(), 'action': 'agent_human_response'}
        replay = store.replay(record['tracker_id'], payload.event_id, body)
        if replay:
            return {'tracker': replay, 'run': repo.get(run_id)}
        if run['lifecycle'] in TERMINAL:
            raise ValueError('purchase task is closed')
        task = next((t for t in run['pending_tasks'] if t['task_id'] == payload.task_id and t['kind'] == 'screen_review'), None)
        if task is None:
            raise ValueError('this review task is no longer pending')
        def apply(current):
            finding = next((f for f in current['analysis']['findings'] if f['field'] == 'visible_crack'), None)
            if finding is None or finding['requirement_status'] != 'UNKNOWN':
                raise ValueError('this visual check is no longer required')
            image = next((i for i in current['images'] if i['image_id'] == task['image_id']), None)
            if image is None or image['sha256'] != task['image_sha256'] or image['association'] != 'seller_asserted_unit' or image.get('coverage') == 'partial' or image.get('relevance') == 'unrelated':
                raise ValueError('image evidence changed; wait for a refreshed task')
            current.setdefault('agent_human_responses', {})[task['task_id']] = payload.choice
            if payload.choice != 'cannot_judge':
                image.update(relevance='phone_front', coverage='full', view_origin='human_front_review')
                current['observations'].append({'field': 'visible_crack', 'value': payload.choice == 'crack',
                    'evidence_id': 'review_' + payload.event_id, 'image_id': image['image_id'],
                    'association': image['association'], 'scope': 'image', 'method': 'buyer_image_review',
                    'front_screen_confirmed': True, 'sufficient_coverage': True})
            return refresh_analysis(current)
        updated = store.update(record['tracker_id'], payload.event_id, payload.expected_revision, body, apply)
        return {'tracker': updated, 'run': repo.get(run_id)}
