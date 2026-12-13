"""Run with python -m inspectbeforebuy_api.agent.worker; --once drains one job."""
import argparse
import faulthandler
import os
from pathlib import Path
import signal
import threading
import time
from uuid import uuid4

from ..tracking_store import Store
from ..observability import emit
from ..traceroot_monitor import monitor_run
from .repository import AgentRepository
from .service import PurchaseExecutor


class Worker:
    def __init__(self, store, *, model=None, planner_model=None, reviewer_model=None, inspection_service=None):
        from ..observability import configure
        configure()
        self.repo = AgentRepository(store)
        self.executor = PurchaseExecutor(store, self.repo, model=model, inspection_service=inspection_service)
        self.owner = 'worker_' + uuid4().hex
        self.stop_event = threading.Event()
        self._run_lock = threading.Lock()
        from ..messaging import MessagingLoop
        self.messaging = MessagingLoop(store)
        from ..investigator import Investigator
        self.investigator = Investigator(store, model=model, planner_model=planner_model,
            reviewer_model=reviewer_model, heartbeat=self.heartbeat_file)
        from ..investigation_messaging import InvestigationMessages
        self.investigation_messages = InvestigationMessages(self.investigator.repo)
        from ..purchase_pipeline import PurchasePipeline
        self.pipeline = PurchasePipeline(store)

    def run_once(self):
        with self._run_lock:
            try:
                return self._run_claimed()
            except Exception as error:
                emit('worker.failed', severity='ERROR', exception_type=type(error).__name__)
                raise

    def heartbeat_file(self):
        path = os.getenv('IBB_WORKER_HEARTBEAT')
        if path:
            from ..runtime_maintenance import atomic
            atomic(Path(path), {'instance': self.owner, 'epoch': time.time(),
                'status': 'recovery_hold' if (self.repo.store.root / 'RECOVERY_HOLD').exists() else 'running'})

    def _run_claimed(self):
        if (self.repo.store.root / 'RECOVERY_HOLD').exists():
            return False
        self.pipeline.sync_existing()
        job = self.repo.claim(self.owner)
        if job is None:
            return self.messaging.run_once() or self.investigation_messages.run_once() or self.investigator.run_once()
        done = threading.Event()
        def keep_lease():
            while not done.wait(20):
                if not self.repo.heartbeat(job):
                    break
                self.heartbeat_file()
        heartbeat = threading.Thread(target=keep_lease, daemon=True)
        heartbeat.start()
        try:
            with monitor_run('tracker'):
                self.executor.execute(job)
        except Exception as exc:
            self.repo.audit(job, 'execution_error', {}, {'reason_code': type(exc).__name__}, 'FAILED')
            self.repo.fail(job, type(exc).__name__)
        finally:
            done.set()
            heartbeat.join(timeout=1)
        return True

    def serve(self):
        while not self.stop_event.is_set():
            self.heartbeat_file()
            if not self.run_once():
                self.stop_event.wait(.5)

    def close(self):
        self.stop_event.set()


def main():
    faulthandler.enable(all_threads=True)
    if hasattr(signal, 'SIGUSR1'):
        faulthandler.register(signal.SIGUSR1, all_threads=True)
    parser = argparse.ArgumentParser()
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    root = Path(os.getenv('TRACKING_ROOT') or Path(__file__).resolve().parents[5] / 'data/runtime')
    from ..ebay import EbayClient
    from ..inspections import InspectionService
    store = Store(root)
    inspections = InspectionService(store, EbayClient(), root, os.getenv('VISION_URL', 'http://vision:8002'))
    worker = Worker(store, inspection_service=inspections)
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: worker.close())
    try:
        if args.once:
            worker.run_once()
        else:
            worker.serve()
    except KeyboardInterrupt:
        pass
    finally:
        worker.close()
        inspections.close()
        if os.getenv('IBB_WORKER_HEARTBEAT'):
            from ..runtime_maintenance import atomic
            atomic(Path(os.environ['IBB_WORKER_HEARTBEAT']), {'instance': worker.owner, 'epoch': time.time(), 'status': 'stopped'})


if __name__ == '__main__':
    from ..observability import configure, emit
    configure()
    try:
        main()
    except Exception as error:
        emit('worker.fatal', severity='ERROR', exception_type=type(error).__name__)
        raise SystemExit(1) from None
