import os
import secrets

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .goal_dispatch import GoalDispatcher
from .purchase_goal_service import GoalService
from .purchase_goal_worker import GoalWorker
from .tracking_store import Store


class StepInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    job_id: str = Field(pattern=r'^gj_[0-9a-f]{32}$')


def create_worker_app(worker):
    app = FastAPI(title='InspectBeforeBuy private goal worker')
    service = GoalService(worker)
    from .goal_messages import GoalMessages
    messaging = GoalMessages(service)
    def authorized(request: Request):
        mode = os.getenv('IBB_GOAL_INTERNAL_AUTH', 'secret')
        if mode == 'iam' and os.getenv('K_SERVICE'):
            return
        secret = os.getenv('IBB_GOAL_INTERNAL_SECRET', '')
        if mode != 'secret' or len(secret) < 32 or not secrets.compare_digest(request.headers.get('x-ibb-internal-secret', ''), secret):
            raise HTTPException(401, 'Private worker authentication required')
    @app.get('/health')
    def health():
        return {'service': 'goal-worker', 'status': 'ok'}
    @app.post('/internal/step', dependencies=[Depends(authorized)])
    def step(payload: StepInput):
        done = worker.run_once(payload.job_id)
        if not done:
            with worker.repo.store.connect() as db:
                row = db.execute('SELECT status,lease_until FROM purchase_goal_jobs WHERE id=?', (payload.job_id,)).fetchone()
            if row and row[0] in ('QUEUED', 'RUNNING'):
                raise HTTPException(429, 'Execution slot unavailable; retry later')
        return {'processed': done, **GoalDispatcher(worker.repo).dispatch()}
    @app.post('/internal/tick', dependencies=[Depends(authorized)])
    def tick():
        return {**service.tick(), **messaging.poll_due(), **GoalDispatcher(worker.repo).dispatch()}
    return app


def build_app():
    store = Store(os.getenv('TRACKING_ROOT', '/tmp/ibb-goals'))
    return create_worker_app(GoalWorker(store))
