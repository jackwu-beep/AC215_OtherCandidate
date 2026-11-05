import base64
import json
import os
import re
import time

import httpx

from .object_storage import GoogleToken


class GoalDispatcher:
    def __init__(self, repo, *, queue=None, target=None, account=None, token_provider=None, transport=None):
        self.repo = repo
        self.queue = queue or os.getenv('IBB_GOAL_TASK_QUEUE', '')
        self.target = (target or os.getenv('IBB_GOAL_WORKER_URL', '')).rstrip('/')
        self.account = account or os.getenv('IBB_GOAL_TASK_ACCOUNT', '')
        self.token_provider = token_provider or GoogleToken('metadata')
        self.transport = transport

    def dispatch(self):
        if not self.queue:
            return {'dispatched': 0, 'mode': 'local_polling'}
        if not re.fullmatch(r'projects/[a-z0-9-]+/locations/[a-z0-9-]+/queues/[a-zA-Z0-9_-]+', self.queue) or not self.target.startswith('https://') or not self.account:
            raise ValueError('invalid_goal_dispatch_configuration')
        with self.repo.store.connect() as db:
            rows = db.execute("SELECT j.id,j.generation FROM purchase_goal_jobs j JOIN purchase_goals g ON g.id=j.goal_id WHERE g.status='OPEN' AND j.requirements_revision=g.requirements_revision AND (j.status='QUEUED' OR (j.status='RUNNING' AND j.lease_until<=?)) ORDER BY j.rowid LIMIT 40", (db.clock(),)).fetchall()
        count = 0
        started = time.monotonic()
        with httpx.Client(timeout=5, transport=self.transport, trust_env=False) as client:
            for identity, generation in rows:
                if time.monotonic() - started >= 40:
                    break
                task = {'name': self.queue + '/tasks/' + identity + '-' + str(generation), 'dispatchDeadline': '600s',
                    'httpRequest': {'httpMethod': 'POST', 'url': self.target + '/internal/step',
                        'headers': {'Content-Type': 'application/json'},
                        'body': base64.b64encode(json.dumps({'job_id': identity}).encode()).decode(),
                        'oidcToken': {'serviceAccountEmail': self.account, 'audience': self.target}}}
                response = client.post('https://cloudtasks.googleapis.com/v2/' + self.queue + '/tasks',
                    headers={'Authorization': 'Bearer ' + self.token_provider()}, json={'task': task})
                if response.status_code != 409:
                    response.raise_for_status()
                count += 1
        return {'dispatched': count, 'mode': 'cloud_tasks'}
