"""Independent leased goal worker; no public task-delivery HTTP endpoints."""
from contextlib import asynccontextmanager
import os
import threading
import time

from fastapi import FastAPI, HTTPException

from .goal_messages import GoalMessages
from .observability import configure, emit
from .purchase_goal_service import GoalService
from .purchase_goal_worker import GoalWorker
from .tracking_store import Store


class WorkerLoop:
    def __init__(self, worker, *, service=None, messaging=None, idle=.5, maintenance_interval=5, paused=False):
        self.worker = worker
        self.service = service or GoalService(worker)
        self.messaging = messaging or GoalMessages(self.service)
        self.idle, self.maintenance_interval = idle, maintenance_interval
        self.paused = paused
        self.stop = threading.Event()
        self.threads = []

    def execute(self):
        while not self.stop.is_set():
            try:
                if self.paused:
                    self.worker.pulse()
                    self.stop.wait(max(1, self.idle))
                    continue
                if not self.worker.run_once():
                    self.stop.wait(self.idle)
            except Exception as error:
                emit('goal.worker_loop_failed', severity='ERROR', exception_type=type(error).__name__)
                self.stop.wait(2)

    def maintain(self):
        while not self.stop.wait(self.maintenance_interval):
            if self.paused:
                continue
            try:
                self.service.tick()
                self.messaging.poll_due()
            except Exception as error:
                emit('goal.watchdog_failed', severity='ERROR', exception_type=type(error).__name__)

    def start(self):
        if self.threads:
            raise ValueError('worker_loop_already_started')
        self.threads = [threading.Thread(target=target, daemon=True, name=name)
                        for target, name in ((self.execute, 'goal-worker'), (self.maintain, 'goal-maintenance'))]
        for thread in self.threads:
            thread.start()

    def healthy(self):
        return bool(self.threads) and not self.stop.is_set() and all(t.is_alive() for t in self.threads)

    def shutdown(self, timeout=210):
        self.stop.set()
        deadline = time.monotonic() + timeout
        # The running step keeps its existing lease renewal until it checkpoints.
        for thread in self.threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))


def create_app(worker, *, service=None, messaging=None, paused=False):
    loop = WorkerLoop(worker, service=service, messaging=messaging, paused=paused)
    @asynccontextmanager
    async def lifespan(app):
        loop.start()
        try:
            yield
        finally:
            loop.shutdown()
    app = FastAPI(title='InspectBeforeBuy leased worker', docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)
    app.state.worker_loop = loop
    @app.get('/health')
    def health():
        if not loop.healthy():
            raise HTTPException(503, 'worker_threads_unavailable')
        return {'service': 'goal-worker', 'status': 'ok'}
    @app.get('/ready')
    def ready():
        health()
        try:
            with worker.repo.store.connect() as db:
                row = db.execute('SELECT seen FROM purchase_goal_workers WHERE id=?', (worker.owner,)).fetchone()
                if not row or not 0 <= db.clock() - row[0] < 90:
                    raise ValueError('worker_heartbeat_stale')
        except Exception:
            raise HTTPException(503, 'worker_database_or_heartbeat_unavailable') from None
        return {'ready': True, 'service': 'goal-worker', 'paused': loop.paused}
    return app


def build_app():
    configure()
    store = Store(os.getenv('TRACKING_ROOT', '/app/runtime'))
    return create_app(GoalWorker(store), paused=os.getenv('IBB_GOAL_WORKER_PAUSED', '1') == '1')
