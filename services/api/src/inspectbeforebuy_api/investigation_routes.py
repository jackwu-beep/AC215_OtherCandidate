import copy
from uuid import uuid4
from typing import Literal

from pydantic import Field

from contracts.investigation import Contract, Context, Evidence, InvestigationInput, Intent, Product
from .agent.tools import digest
from .investigator import Investigator
from .tracking_store import Conflict, now


class CreateInvestigation(InvestigationInput):
    event_id: str = Field(min_length=1, max_length=160)


class AddEvidence(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    evidence: list[Evidence] = Field(max_length=20)
    context: Context | None = None


class Outcome(Contract):
    expected_revision: int = Field(ge=1)
    decision: str


class ImportInvestigation(Contract):
    url: str = Field(min_length=8, max_length=2000)
    event_id: str = Field(min_length=1, max_length=160)
    intent: Intent


class HumanAnswer(Contract):
    event_id: str = Field(min_length=1, max_length=160)
    expected_revision: int = Field(ge=1)
    task_id: str
    choice: str


class ApproveMessage(Contract):
    expected_revision: int = Field(ge=1)
    task_id: str
    confirmation: bool


class SimulateMessage(ApproveMessage):
    scenario: Literal['purchase', 'decline', 'conflict']


class Resume(Contract):
    expected_revision: int = Field(ge=1)
    event_id: str = Field(min_length=1, max_length=160)


class Pause(Contract):
    expected_revision: int = Field(ge=1)
    paused: bool


class ExistingPurchase(Contract):
    tracker_id: str = Field(min_length=1, max_length=160)


def register_investigation_routes(app, store, ebay_client):
    engine = app.state.purchase_agent.investigator
    app.state.investigator = engine

    @app.get('/runtime/status')
    def runtime_status():
        import os
        if os.getenv('IBB_RUNTIME_MAINTENANCE') != '1':
            return {'enabled': False}
        from .runtime_maintenance import status
        return {'enabled': True, **status(store.root)}

    @app.post('/purchases/from-tracker', status_code=202)
    def unify(payload: ExistingPurchase):
        return app.state.purchase_agent.pipeline.from_tracker(payload.tracker_id)

    @app.get('/purchases/trackers/{tracker_id}')
    def unified_tracker(tracker_id: str):
        store.get(tracker_id)
        return app.state.purchase_agent.pipeline.linked(tracker_id)

    @app.get('/investigations/capabilities')
    def capabilities():
        import os
        return {'engine_version': 'investigator-v1', 'model': engine.model.settings.public(),
            'models': {'planner': engine.planner_model.settings.public(), 'reviewer': engine.reviewer_model.settings.public()},
            'response_contracts': {'planner': 'investigation-plan-v1', 'reviewer': 'investigation-review-v1'},
            'sources': engine.sources.capabilities(), 'platform_send': os.getenv('IBB_INVESTIGATOR_LIVE_MESSAGES') == '1',
            'purchase': 'buyer_records_outcome', 'legacy_tasks_unchanged': True,
            'deployment': {'code_ref': os.getenv('IBB_CODE_REF', 'unknown'), 'revision': os.getenv('K_REVISION', 'local'),
                'staging_id': os.getenv('IBB_STAGING_ID'), 'fixture_mode': os.getenv('IBB_STAGING_FIXTURES') == '1'}}

    @app.post('/investigations', status_code=201)
    def create(payload: CreateInvestigation):
        from .observability import emit
        from .staging import enabled
        fixture = enabled()
        if fixture and not payload.is_simulated:
            raise ValueError('staging_requires_simulated_product')
        record = engine.repo.create({**payload.model_dump(exclude={'event_id'}), 'initial_retrieval': True}, payload.event_id,
            metadata={'execution_origin': 'fixture'} if fixture else None)
        emit('case.created', case_id=record['case_id'], revision=record['revision'], case_status=record['status'])
        return record

    @app.post('/investigations/ebay', status_code=201)
    def import_ebay(payload: ImportInvestigation):
        from .staging import enabled
        if enabled():
            raise ValueError('staging_ebay_import_disabled')
        preview = ebay_client.fetch(payload.url)
        if preview['requires_variant_selection']:
            raise ValueError('select_one_ebay_variant_before_investigation')
        item = preview['items'][0]
        raw = preview['raw'][0]['payload']
        attrs = {a['name']: a['value'] for a in raw.get('localizedAspects', [])[:80]
            if isinstance(a, dict) and isinstance(a.get('name'), str) and isinstance(a.get('value'), str)}
        product = Product(title=item['title'], description=item['description'][:10000],
            category=raw.get('categoryPath', 'unknown')[:100], model=str((item.get('listing_facts') or {}).get('model')
                or next((v for k, v in attrs.items() if k.casefold() == 'model'), ''))[:160],
            subject=item['item_id'], attributes=attrs, listing_url=preview['canonical_url'])
        record = engine.repo.create({'product': product.model_dump(), 'intent': payload.intent.model_dump(),
            'is_simulated': preview['environment'] == 'sandbox', 'initial_retrieval': True}, payload.event_id)
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', record['case_id'])
            current = engine.repo.get(record['case_id'])
            current.setdefault('ebay_source', {**{k: preview[k] for k in ('legacy_item_id', 'environment', 'canonical_url', 'sha256')},
                'item_id': item['item_id'], 'seller': item['seller']})
            engine.repo._write(db, current)
        return current

    @app.get('/investigations')
    def listing():
        return engine.repo.list()

    @app.get('/investigations/{case_id}')
    def get(case_id: str):
        return engine.repo.get(case_id)

    @app.get('/investigations/{case_id}/trace')
    def trace(case_id: str):
        return engine.repo.trace(case_id)

    @app.get('/investigations/{case_id}/snapshots')
    def snapshots(case_id: str):
        return engine.repo.snapshots(case_id)

    @app.get('/investigations/{case_id}/snapshots/{sequence}')
    def snapshot(case_id: str, sequence: int):
        return engine.repo.snapshots(case_id, sequence)

    @app.post('/investigations/{case_id}/resume', status_code=202)
    def resume(case_id: str, payload: Resume):
        return engine.repo.resume(case_id, payload.expected_revision, payload.event_id)

    @app.post('/investigations/{case_id}/pause')
    def pause(case_id: str, payload: Pause):
        return engine.repo.pause(case_id, payload.expected_revision, payload.paused)

    @app.get('/investigations/{case_id}/messages')
    def messages(case_id: str):
        engine.repo.get(case_id)
        return app.state.purchase_agent.investigation_messages.status(case_id)

    @app.post('/investigations/{case_id}/messages/enable')
    def enable_messages(case_id: str, payload: ApproveMessage):
        return app.state.purchase_agent.investigation_messages.enable(case_id, payload.expected_revision, payload.task_id, payload.confirmation)

    @app.post('/investigations/{case_id}/messages/simulate')
    def simulate_messages(case_id: str, payload: SimulateMessage):
        return app.state.purchase_agent.investigation_messages.enable_simulated(case_id, payload.expected_revision,
            payload.task_id, payload.confirmation, payload.scenario)

    @app.post('/investigations/{case_id}/evidence', status_code=202)
    def evidence(case_id: str, payload: AddEvidence):
        from .observability import emit
        record = engine.repo.evidence(case_id, payload.expected_revision, payload.event_id,
            [e.model_dump() for e in payload.evidence], payload.context.model_dump() if payload.context else None)
        emit('case.evidence_received', case_id=case_id, revision=record['revision'], result_invalidated=not record['result_fresh'])
        return record

    @app.post('/investigations/{case_id}/human-response', status_code=202)
    def human(case_id: str, payload: HumanAnswer):
        record = engine.repo.get(case_id)
        task = next((t for t in record['pending_tasks'] if t['task_id'] == payload.task_id and t['kind'] == 'human_check'), None)
        if not task or payload.choice not in task['choices'] or task['input_fingerprint'] != record['input_fingerprint']:
            raise ValueError('invalid_or_stale_human_task')
        if payload.choice == 'cannot_judge':
            context = copy.deepcopy(record['context'])
            context['declined_human_attributes'] = sorted(set(context.get('declined_human_attributes', [])) | {record['checks'][c]['attribute'] for c in task['check_ids']})
            entries = []
        else:
            context = None
            entries = [Evidence(evidence_id='human_' + digest([payload.event_id, c])[:24],
                attribute=record['checks'][c]['attribute'], value={'yes': True, 'no': False}.get(payload.choice, payload.choice),
                kind='buyer_confirmation', text=task['text'] + '\nAnswer: ' + payload.choice,
                subject=record['product']['subject'], time='current', certainty='asserted').model_dump() for c in task['check_ids']]
        return engine.repo.evidence(case_id, payload.expected_revision, payload.event_id, entries, context)

    @app.post('/investigations/{case_id}/decision')
    def decision(case_id: str, payload: Outcome):
        if payload.decision not in ('purchased', 'declined', 'cancelled'):
            raise ValueError('invalid_investigation_outcome')
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', case_id)
            record = engine.repo.get(case_id)
            if record['revision'] != payload.expected_revision or record['lifecycle'] != 'OPEN':
                raise Conflict('investigation_changed_or_closed')
            if payload.decision == 'purchased' and (not record['result_fresh'] or not record.get('result')
                    or record['result']['suitability'] != 'SUITABLE' or not record['result'].get('coverage_reviewed')):
                raise ValueError('purchase_requires_current_reviewed_result')
            record.update(lifecycle=payload.decision.upper(), status='CLOSED', closed_at=now())
            engine.repo._write(db, record)
            db.execute("UPDATE research_jobs SET status='CANCELLED',lease_until=0 WHERE case_id=? AND status IN ('QUEUED','RUNNING')", (case_id,))
        from .observability import emit
        emit('case.closed', case_id=case_id, revision=record['revision'], lifecycle=record['lifecycle'])
        return record
