from contextlib import asynccontextmanager
import json
import os
import threading
import base64

import httpx

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from contracts.purchase_goals import AddGoalCandidate, ChangeGoal, CommitGoalInput, CreateGoal, GoalAction, GoalAllowanceChange, GoalEvidence, GoalInputRequest, GoalObservationInput, PreferenceChange

from .goal_auth import GoalAuth
from .goal_vision import GoalVision
from .agent.tools import digest
from .observability import RequestLogging, configure
from .observability import emit
from .purchase_goal_service import GoalService
from .purchase_goal_worker import GoalWorker
from .tracking_store import Conflict, Store


class SpeechInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    event_id: str = Field(min_length=1, max_length=160)
    audio_base64: str = Field(min_length=1, max_length=2800000)
    language: str = 'en-US'


class GoalPhoto(BaseModel):
    model_config = ConfigDict(extra='forbid')
    data_base64: str = Field(min_length=1, max_length=5600000)
    view_type: str = Field(default='front_screen', pattern=r'^(front_screen|back|other)$')


class GoalMessageApproval(BaseModel):
    model_config = ConfigDict(extra='forbid')
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    task_id: str = Field(min_length=1, max_length=160)
    text: str = Field(min_length=1, max_length=2000)
    confirmed: bool


class OwnerOAuthCallback(BaseModel):
    model_config = ConfigDict(extra='forbid')
    code: str = Field(min_length=1, max_length=4000)
    state: str = Field(min_length=1, max_length=300)


def create_goal_app(store=None, *, authenticate=None, worker_factory=None, background_workers=0):
    configure()
    if store is None:
        store = Store(os.getenv('TRACKING_ROOT', '/tmp/ibb-goals'))
    auth = authenticate or GoalAuth()
    factory = worker_factory or (lambda: GoalWorker(store))
    worker = factory()
    service = GoalService(worker)
    from .goal_input import GoalInputService
    inputs = GoalInputService(service)
    from .goal_speech import GoalSpeech
    speech = GoalSpeech(store)
    from .goal_messages import GoalMessages
    messaging = GoalMessages(service)
    from .goal_handoff import GoalHandoffs
    handoffs = GoalHandoffs(service)
    stop = threading.Event()
    threads = []
    @asynccontextmanager
    async def lifespan(app):
        def serve(instance):
            while not stop.is_set():
                try:
                    if not instance.run_once():
                        stop.wait(.5)
                except Exception as error:
                    emit('goal.worker_loop_failed', severity='ERROR', exception_type=type(error).__name__)
                    stop.wait(2)
        for _ in range(min(4, background_workers)):
            thread = threading.Thread(target=serve, args=(factory(),), daemon=True)
            thread.start()
            threads.append(thread)
        def monitor():
            while not stop.wait(5):
                try:
                    service.tick()
                    messaging.poll_due()
                except Exception as error:
                    emit('goal.watchdog_failed', severity='ERROR', exception_type=type(error).__name__)
        if background_workers:
            thread = threading.Thread(target=monitor, daemon=True)
            thread.start()
            threads.append(thread)
        yield
        stop.set()
        for thread in threads:
            thread.join(timeout=2)
    app = FastAPI(title='InspectBeforeBuy purchase goals', version='1.0.0', lifespan=lifespan)
    app.add_middleware(RequestLogging)
    app.state.goal_worker, app.state.goal_service = worker, service
    def owner(request: Request):
        return auth(request)
    @app.exception_handler(KeyError)
    async def missing(request, error):
        return JSONResponse(status_code=404, content={'detail': 'Goal or candidate not found'})
    @app.exception_handler(Conflict)
    async def changed(request, error):
        return JSONResponse(status_code=409, content={'detail': str(error)})
    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return JSONResponse(status_code=422, content={'detail': str(error) if type(error) is ValueError else 'Invalid goal operation'})
    @app.get('/health')
    def health():
        return {'service': 'purchase-goals', 'status': 'ok'}
    @app.api_route('/outbound', methods=['GET', 'HEAD'])
    def outbound(token: str, request: Request):
        prefetch = 'prefetch' in (request.headers.get('purpose', '') + request.headers.get('sec-purpose', '')).lower()
        navigation = request.headers.get('sec-fetch-mode') == 'navigate' and request.headers.get('sec-fetch-user') == '?1'
        status, target = handoffs.open(token, method=request.method, prefetch=prefetch, browser_navigation=navigation)
        headers = {'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer', 'X-Robots-Tag': 'noindex, nofollow'}
        if status == 204:
            return Response(status_code=204, headers=headers)
        return RedirectResponse(target, status_code=status, headers=headers) if target else Response('This listing link is unavailable or expired. Return to your purchase board and try again.', status_code=status, headers=headers)
    from .goal_redirect_app import HandoffToken
    @app.post('/outbound')
    def outbound_post(payload: HandoffToken, request: Request):
        return outbound(payload.token, request)
    from contracts.purchase_goals import GoalHandoffInput
    @app.post('/v1/goals/{identity}/candidates/{candidate_id}/handoff')
    def prepare_handoff(identity: str, candidate_id: str, payload: GoalHandoffInput | None = None, user=Depends(owner)):
        return handoffs.prepare(user, identity, candidate_id, payload.model_dump() if payload else None)
    @app.get('/v1/goals/{identity}/navigation')
    def navigation(identity: str, before: str | None = None, user=Depends(owner)):
        return handoffs.history(user, identity, before=before)
    @app.get('/v1/goals/{identity}/handoffs/{handoff_id}')
    def handoff_receipt(identity: str, handoff_id: str, user=Depends(owner)):
        return handoffs.receipt(user, identity, handoff_id)
    @app.get('/ready')
    def ready():
        with store.connect() as db:
            db.execute('SELECT 1').fetchone()
        return {'ready': True, 'database': store.dialect, 'artifacts': store.artifacts.objects.backend}
    @app.get('/v1/me')
    def me(user=Depends(owner)):
        from .ebay import EbayClient
        from .goal_conditions import schema
        allowance=worker.planner_model.budget.status() if hasattr(worker.planner_model,'budget') else None
        return {'owner_id': user, 'local_demo': os.getenv('IBB_LOCAL_DEMO') == '1', 'goal_model': worker.goal_model.settings.public(),
            'model_roles': {role: model.settings.public() for role, model in [('goal',worker.goal_model),('planner',worker.planner_model),('reviewer',worker.reviewer_model)]},
            'vision': GoalVision().public(),
            'analysis_allowance':allowance,
            'structured_conditions':True,'condition_schema':schema(),
            'investigation_enabled':worker.planner_model.settings.configured and worker.reviewer_model.settings.configured and (allowance is None or allowance['remaining']>0),
            'discovery_first': isinstance(worker.market,EbayClient),
            'marketplace_configured': getattr(getattr(worker.market,'settings',None),'configured',False),
            'transcription_enabled': os.getenv('IBB_GOAL_SPEECH_ENABLED') == '1',
            'seller_send_enabled': messaging.enabled(), 'experience_memory_enabled': True,
            'marketplace_source_mode': getattr(worker.market, 'source_mode', None), 'purchase': 'user_records_external_outcome'}
    @app.get('/v1/account')
    def account(user=Depends(owner)):
        return messaging.accounts.status(user)
    @app.post('/v1/account/connect')
    def connect_account(user=Depends(owner)):
        return messaging.accounts.begin(user)
    @app.post('/v1/account/callback')
    def complete_account(payload: OwnerOAuthCallback, user=Depends(owner)):
        return messaging.accounts.complete(user, payload.code, payload.state)
    @app.post('/v1/goals/{identity}/candidates/{candidate_id}/verify-account')
    def verify_account(identity: str, candidate_id: str, user=Depends(owner)):
        return messaging.accounts.verify(user, messaging.source(user, identity, candidate_id))
    @app.get('/v1/goals/{identity}/candidates/{candidate_id}/messages')
    def goal_messages(identity: str, candidate_id: str, user=Depends(owner)):
        return messaging.list(user, identity, candidate_id)
    @app.post('/v1/goals/{identity}/candidates/{candidate_id}/messages')
    def send_message(identity: str, candidate_id: str, payload: GoalMessageApproval, user=Depends(owner)):
        return messaging.send(user, identity, candidate_id, payload.model_dump())
    @app.post('/v1/goals/{identity}/candidates/{candidate_id}/messages/poll')
    def poll_messages(identity: str, candidate_id: str, user=Depends(owner)):
        return messaging.poll(user, identity, candidate_id)
    from contracts.purchase_goals import GoalNegotiationInput
    from .goal_negotiation import GoalNegotiations
    negotiations = GoalNegotiations(service)
    @app.post('/v1/goals/{identity}/candidates/{candidate_id}/negotiation')
    def negotiate(identity: str, candidate_id: str, payload: GoalNegotiationInput, user=Depends(owner)):
        negotiations.change(user, identity, candidate_id, payload.model_dump())
        return service.view(user, identity)
    @app.post('/v1/goals', status_code=201)
    def create(payload: CreateGoal, user=Depends(owner)):
        from .purchase_goal_store import active_goal_limit
        if sum(g['lifecycle'] in ('OPEN', 'PAUSED') for g in worker.repo.list(user)) >= active_goal_limit():
            replay_id = 'pg_' + digest([user, payload.event_id])[:32]
            try:
                worker.repo.get(user, replay_id)
            except KeyError:
                raise HTTPException(429, 'Active purchase goal limit reached (' + str(active_goal_limit()) + ')')
        goal = worker.repo.create(user, payload.model_dump())
        return service.view(user, goal['goal_id'])
    @app.post('/v1/input/preview')
    def preview(payload: GoalInputRequest, user=Depends(owner)):
        return inputs.preview(user, payload.model_dump())
    @app.post('/v1/input/analyze')
    def analyze_input(payload: GoalInputRequest,user=Depends(owner)):
        from .goal_input import analyze
        return analyze(payload.model_dump())
    @app.post('/v1/input/commit')
    def commit(payload: CommitGoalInput, user=Depends(owner)):
        return inputs.commit(user, payload.draft_id, payload.event_id)
    from contracts.purchase_goals import ImportGoalProfile
    @app.post('/v1/preferences/import-profile')
    def import_profile(payload: ImportGoalProfile, user=Depends(owner)):
        return inputs.import_profile(user, payload.model_dump())
    from contracts.goal_memory import ForgetGoalExperience, GoalExperienceInput
    from .goal_memory import GoalMemory
    memory = GoalMemory(worker.repo)
    @app.get('/v1/experiences')
    def experiences(user=Depends(owner)):
        return memory.list(user)
    @app.post('/v1/goals/{identity}/experience')
    def record_experience(identity: str, payload: GoalExperienceInput, user=Depends(owner)):
        return memory.record(user, identity, payload.model_dump())
    @app.post('/v1/experiences/{experience_id}/forget')
    def forget_experience(experience_id: str, payload: ForgetGoalExperience, user=Depends(owner)):
        memory.forget(user, experience_id, payload.model_dump())
        return {'forgotten': True}
    @app.get('/v1/goals')
    def goals(include_archived: bool=False, summary_only: bool=False, user=Depends(owner)):
        rows = [g for g in worker.repo.list(user) if include_archived or not g.get('archived')]
        if summary_only:
            keys = ('goal_id', 'request', 'title', 'created_at', 'lifecycle', 'beneficiary', 'beneficiary_id',
                    'is_simulated', 'archived', 'revision', 'requirements_revision', 'category', 'budget_scope',
                    'requirements', 'intent', 'search_query', 'purchase_notes', 'deadline_at')
            return [{k: row[k] for k in keys if k in row} for row in rows]
        return [service.view(user, g['goal_id']) for g in rows]
    from contracts.purchase_goals import GoalSpecification,GoalComparison
    from .goal_specification import GoalSpecificationService
    specifications=GoalSpecificationService(service)
    @app.get('/v1/condition-schema')
    def condition_schema(user=Depends(owner)):
        from .goal_conditions import schema
        return schema()
    @app.put('/v1/goals/{identity}/specification')
    def specification(identity: str,payload: GoalSpecification,user=Depends(owner)):
        return specifications.update(user,identity,payload.model_dump())
    @app.post('/v1/goals/{identity}/comparison')
    def comparison(identity: str,payload: GoalComparison,user=Depends(owner)):
        from .goal_comparison import compare
        return compare(service,user,identity,payload.candidate_ids)
    @app.get('/v1/goals/{identity}')
    def goal(identity: str, user=Depends(owner)):
        return service.view(user, identity)
    from .goal_working_memory import GoalWorkspace
    workspace = GoalWorkspace(worker.repo)
    @app.get('/v1/goals/{identity}/working-memory')
    def working_memory(identity: str, user=Depends(owner)):
        return workspace.read(user, identity)
    @app.get('/v1/goals/{identity}/working-memory/{context_id}')
    def working_memory_snapshot(identity: str, context_id: str, user=Depends(owner)):
        return workspace.snapshot(user, identity, context_id)
    from contracts.purchase_goals import GoalValueChange
    @app.put('/v1/goals/{identity}/value-priorities')
    def value_priorities(identity: str, payload: GoalValueChange, user=Depends(owner)):
        service.value_priorities(user, identity, payload.model_dump())
        return service.view(user, identity)
    @app.put('/v1/goals/{identity}/allowances')
    def allowances(identity: str, payload: GoalAllowanceChange, user=Depends(owner)):
        worker.repo.expand(user, identity, payload.event_id, payload.expected_revision, payload.limits.model_dump())
        return service.view(user, identity)
    @app.put('/v1/goals/{identity}')
    def edit(identity: str, payload: ChangeGoal, user=Depends(owner)):
        worker.repo.change(user, identity, payload.event_id, payload.expected_revision, payload.request,
            [r.model_dump() for r in payload.requirements])
        return service.view(user, identity)
    @app.post('/v1/goals/{identity}/actions')
    def action(identity: str, payload: GoalAction, user=Depends(owner)):
        service.action(user, identity, payload.model_dump())
        return service.view(user, identity)
    @app.post('/v1/goals/{identity}/candidates', status_code=201)
    def listing(identity: str, payload: AddGoalCandidate, user=Depends(owner)):
        return service.add_listing(user, identity, payload.model_dump(), worker.market)
    @app.get('/v1/goals/{identity}/candidates/{candidate_id}')
    def candidate(identity: str, candidate_id: str, user=Depends(owner)):
        return service.detail(user, identity, candidate_id)
    from contracts.purchase_goals import GoalCandidateFeedback
    @app.post('/v1/goals/{identity}/candidates/{candidate_id}/feedback')
    def candidate_feedback(identity: str, candidate_id: str, payload: GoalCandidateFeedback, user=Depends(owner)):
        return service.feedback(user, identity, candidate_id, payload.model_dump())
    from contracts.purchase_goals import GoalCandidateException
    @app.post('/v1/goals/{identity}/candidates/{candidate_id}/exceptions')
    def candidate_exception(identity: str,candidate_id: str,payload: GoalCandidateException,user=Depends(owner)):
        service.exception(user,identity,candidate_id,payload.model_dump())
        return service.view(user,identity)
    @app.post('/v1/goals/{identity}/candidates/{candidate_id}/evidence')
    def evidence(identity: str, candidate_id: str, payload: GoalEvidence, user=Depends(owner)):
        service.evidence(user, identity, candidate_id, payload.model_dump())
        return service.view(user, identity)
    from contracts.purchase_goals import GoalEvidencePreview
    @app.post('/v1/goals/{identity}/candidates/{candidate_id}/evidence/preview')
    def preview_evidence(identity: str, candidate_id: str, payload: GoalEvidencePreview, user=Depends(owner)):
        from .goal_evidence_intake import preview
        return preview(service,user,identity,candidate_id,payload.model_dump())
    @app.post('/v1/goals/{identity}/candidates/{candidate_id}/observations')
    def quick_evidence(identity: str, candidate_id: str, payload: GoalObservationInput, user=Depends(owner)):
        from .goal_input import observations
        detail = service.detail(user, identity, candidate_id)
        allowed = {r['attribute'] for r in (detail['investigation'] or {}).get('checks', {}).values()}
        current = worker.repo.get(user, identity)
        allowed.update(r['attribute'] for r in current.get('value_priorities', []))
        entries = observations(payload.text, payload.kind, detail['candidate']['item_id'], payload.event_id, allowed)
        service.evidence(user, identity, candidate_id, {'event_id': payload.event_id, 'expected_revision': payload.expected_revision, 'evidence': entries})
        return service.view(user, identity)
    from contracts.purchase_goals import GoalCheckoutInput
    @app.post('/v1/goals/{identity}/candidates/{candidate_id}/checkout-total')
    def checkout_total(identity: str, candidate_id: str, payload: GoalCheckoutInput, user=Depends(owner)):
        service.checkout(user, identity, candidate_id, payload.model_dump())
        return service.view(user, identity)
    @app.post('/v1/goals/{identity}/candidates/{candidate_id}/inspect-photo')
    def inspect_photo(identity: str, candidate_id: str, payload: GoalPhoto, user=Depends(owner)):
        worker.repo.candidate(user, identity, candidate_id)
        raw = base64.b64decode(payload.data_base64, validate=True)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError('photo_exceeds_four_megabytes')
        from io import BytesIO
        from PIL import Image
        try:
            with Image.open(BytesIO(raw)) as image:
                if image.format not in ('PNG', 'JPEG') or image.width * image.height > 20000000:
                    raise ValueError('unsupported_photo')
                image.verify()
        except Exception:
            raise ValueError('invalid_photo') from None
        reference = store.artifacts.put(raw)
        with store.connect() as db:
            store.artifacts.bind(db, 'goal_photo', identity + ':' + candidate_id, reference['sha256'])
        try:
            result = GoalVision().predict(payload.model_dump(), 'goal_' + digest([identity, candidate_id, payload.data_base64])[:24], reference['sha256'])
            return {**result, 'artifact_sha256': reference['sha256'], 'evidence_scope': 'provisional_image_signal'}
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, 'Photo model is unavailable. No purchase evidence was changed.') from None
    @app.get('/v1/goals/{identity}/candidates/{candidate_id}/photos/{sha}')
    def photo(identity: str, candidate_id: str, sha: str, user=Depends(owner)):
        worker.repo.candidate(user, identity, candidate_id)
        with store.connect() as db:
            row = db.execute('SELECT 1 FROM artifact_references WHERE owner_kind=? AND owner_id=? AND artifact_id=?',
                ('goal_photo', identity + ':' + candidate_id, sha)).fetchone()
        if not row:
            raise KeyError('goal_photo_not_found')
        raw = store.artifacts.read(sha)
        return Response(raw, media_type='image/png' if raw.startswith(b'\x89PNG') else 'image/jpeg', headers={'Cache-Control': 'private, no-store'})
    @app.get('/v1/goals/{identity}/trace')
    def trace(identity: str, user=Depends(owner)):
        worker.repo.get(user, identity)
        cases = {}
        for c in worker.repo.candidates(user, identity):
            if c.get('case_id'):
                cases[c['candidate_id']] = service.cases.trace(c['case_id'])
        with store.connect() as db:
            jobs = [{'job_id': i, 'kind': k, 'status': s, 'generation': g, 'payload': json.loads(p)}
                for i, k, s, g, p in db.execute('SELECT id,kind,status,generation,payload FROM purchase_goal_jobs WHERE goal_id=? ORDER BY rowid', (identity,))]
        return {'goal_id': identity, 'requests': worker.repo.requests(user, identity), 'jobs': jobs, 'investigations': cases,
            'marketplace_navigation': handoffs.history(user, identity)}
    @app.get('/v1/preferences')
    def preferences(user=Depends(owner)):
        return worker.repo.preferences(user)
    @app.put('/v1/preferences')
    def preference(payload: PreferenceChange, user=Depends(owner)):
        return worker.repo.preference(user, payload.category, payload.expected_revision, payload.text, payload.event_id,
            beneficiary_id=payload.beneficiary_id, source_quote=payload.source_quote)
    @app.get('/v1/notifications')
    def notices(user=Depends(owner)):
        return worker.repo.notices(user)
    @app.post('/v1/transcribe')
    def transcribe(payload: SpeechInput, user=Depends(owner)):
        if os.getenv('IBB_GOAL_SPEECH_ENABLED') != '1':
            raise HTTPException(503, 'Voice transcription is not connected')
        return speech.transcribe(user, payload.event_id, payload.audio_base64, payload.language)
    return app
