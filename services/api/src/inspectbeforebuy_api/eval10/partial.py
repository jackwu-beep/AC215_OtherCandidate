import copy
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import time
from types import SimpleNamespace
from unittest.mock import patch

from .dataset import digest
from .workspace import image_records


OWNER = 'eval10-screening'


def requests_battery_photo(text):
    return any(re.search(r'battery|maximum\s+capacity|电池', sentence, re.I)
        and re.search(r'photo|screen\s*shot|image|picture|照片|截图|图片', sentence, re.I)
        for sentence in re.split(r'[.!?。！？;；\n]', text))


class FrozenMarket:
    def __init__(self, task):
        from ..ebay import normalize_item
        from ..tracking_store import now
        self.mapping, self.snapshots = {}, {}
        for index, listing in enumerate(task['public']['listings']):
            number = str(100000000000 + int(hashlib.sha256(task['task_id'].encode()).hexdigest()[:8], 16) * 3 + index)
            item_id = 'v1|' + number + '|0'
            self.mapping[listing['listing_id']] = item_id
            description = 'Battery health is ' + str(listing['declared_battery_health_pct']) + '%. '
            if listing.get('screen_no_visible_cracks') is True:
                description += 'The current offered phone has no visible screen cracks.'
            raw = {'itemId': item_id, 'legacyItemId': number, 'title': listing['title'] + ' ' + str(listing['storage_gb']) + 'GB',
                'seller': {'username': listing['seller_id']}, 'price': {'currency': 'USD', 'value': str(listing['item_minor'] / 100)},
                'buyingOptions': ['FIXED_PRICE'], 'shippingOptions': [{'shippingCostType': 'FIXED',
                    'shippingCost': {'currency': 'USD', 'value': str(listing['shipping_minor'] / 100)}}],
                'description': description, 'localizedAspects': [{'name': 'Storage Capacity', 'value': str(listing['storage_gb']) + ' GB'}]}
            self.snapshots[item_id] = {'raw': raw, 'item': normalize_item(raw), 'sha256': digest(raw), 'fetched_at': now()}

    def search(self, query, **kwargs):
        from ..tracking_store import now
        return {'query': query, 'items': [{'itemId': key, 'title': value['item']['title']} for key, value in self.snapshots.items()],
            'fetched_at': now(), 'sha256': digest(query), 'raw': {'controlled_market': True}}

    def detail(self, item_id):
        from ..tracking_store import now
        result = copy.deepcopy(self.snapshots[item_id])
        result['fetched_at'] = now()
        return result


class LocalSeller:
    def __init__(self, budget):
        self.budget = budget

    def send(self, source, request, key):
        return {'messageId': 'local-' + key, 'messageBody': request['text']}

    def images(self, reply):
        import base64
        result = []
        for media in reply.get('messageMedia', []):
            path = Path(media['local_fixture_path'])
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != media['sha256']:
                raise ValueError('delivered_fixture_changed')
            result.append({'data_base64': base64.b64encode(raw).decode(), 'view': 'other',
                'association': 'offered', 'relevance': 'relevant', 'coverage': 'unknown'})
        return result


class PartialRunner:
    def __init__(self, budget, data, *, worker_factory=None, attempt=''):
        if attempt and not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,39}', attempt):
            raise ValueError('partial_attempt_name_invalid')
        self.budget, self.data = budget, data
        self.worker_factory, self.attempt = worker_factory, attempt
        self.root = budget.path.parent / 'partial'
        self.root.mkdir(parents=True, exist_ok=True)
        with budget.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS partial_runs(identity TEXT PRIMARY KEY,task_id TEXT NOT NULL,
                    goal_id TEXT,state TEXT NOT NULL,payload TEXT NOT NULL,updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS partial_events(id INTEGER PRIMARY KEY,run_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,virtual_minute INTEGER NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL);
            ''')
            if 'event_key' not in {r[1] for r in db.execute('PRAGMA table_info(partial_events)')}:
                db.execute('ALTER TABLE partial_events ADD COLUMN event_key TEXT')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS partial_event_once ON partial_events(run_id,event_key)')

    def log(self, run, kind, value, *, key=None):
        with self.budget.connect() as db:
            db.execute('INSERT OR IGNORE INTO partial_events(run_id,task_id,virtual_minute,kind,payload,created,event_key) VALUES(?,?,?,?,?,?,?)',
                (run['identity'], run['task_id'], run['payload']['virtual_minute'], kind,
                    json.dumps(value, ensure_ascii=False), time.time(), key))
        self.export(run['identity'])

    def export(self, identity):
        with self.budget.connect() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM partial_events WHERE run_id=? ORDER BY id', (identity,))]
        path = self.root / (identity + '.jsonl')
        path.write_text(''.join(json.dumps({**r, 'payload': json.loads(r['payload'])}, ensure_ascii=False) + '\n' for r in rows))

    def get(self, identity):
        with self.budget.connect() as db:
            row = db.execute('SELECT * FROM partial_runs WHERE identity=?', (identity,)).fetchone()
        if not row:
            return None
        result = dict(row)
        result['payload'] = json.loads(result['payload'])
        return result

    def save(self, run, state):
        run['state'] = state
        with self.budget.connect() as db:
            db.execute('UPDATE partial_runs SET state=?,payload=?,updated=? WHERE identity=?',
                (state, json.dumps(run['payload'], ensure_ascii=False), time.time(), run['identity']))

    def open_worker(self, task, folder, models):
        from ..tracking_store import Store
        from ..research_sources import FixtureSources
        from ..purchase_goal_worker import GoalWorker
        from ..purchase_goal_service import GoalService
        from ..goal_messages import GoalMessages
        store = Store(folder, database_url='')
        market = FrozenMarket(task)
        worker = self.worker_factory(store, market, models) if self.worker_factory else GoalWorker(store,
            goal_model=models[0], planner_model=models[1], reviewer_model=models[2], market=market, sources=FixtureSources([]))
        service = GoalService(worker)
        messages = GoalMessages(service, accounts=SimpleNamespace(status=lambda owner:
            {'connected': owner == OWNER, 'buyer': 'local-eval-buyer', 'version': 1}),
            client_factory=lambda owner: LocalSeller(self.budget))
        return worker, service, messages, market

    def start(self, task_id, models):
        task = next(t for t in self.data['tasks'] if t['task_id'] == task_id)
        if task['split'] != 'development':
            raise ValueError('partial_run_is_development_only')
        identity = self.identity(task)
        existing = self.get(identity)
        if existing:
            return existing
        folder = self.root / identity
        worker, _, _, market = self.open_worker(task, folder, models)
        public = task['public']
        photo = any(r['battery_evidence'] == 'image_required' for r in public['listings'])
        requirements = [{'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte',
            'target': public['requirements']['total_minor'] / 100, 'evidence_kind': 'seller_statement'},
            {'requirement_id': 'storage', 'attribute': 'storage_gb', 'operator': 'gte',
                'target': public['requirements']['storage_gb'], 'evidence_kind': 'seller_statement'},
            {'requirement_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte',
                'target': public['requirements']['battery_health_pct'], 'evidence_kind': 'observation' if photo else 'seller_statement'},
            {'requirement_id': 'screen', 'attribute': 'screen_no_visible_cracks', 'operator': 'eq',
                'target': True, 'evidence_kind': 'seller_statement'}]
        goal = worker.repo.create(OWNER, {'event_id': identity, 'request': public['request'],
            'category': 'phone', 'conditions_confirmed': True, 'search_query': 'used smartphone',
            'budget_scope': 'before_tax', 'requirements': requirements, 'is_simulated': True,
            'deadline_at': (datetime.now(timezone.utc) + timedelta(hours=72)).isoformat(),
            'limits': {'model_requests': 16, 'investigations': 3, 'parallel_investigations': 2}})
        run = {'identity': identity, 'task_id': task_id, 'goal_id': goal['goal_id'], 'state': 'CREATED',
            'payload': {'dataset_sha256': digest(self.data), 'task_sha256': digest(task), 'store': str(folder),
                'mapping': market.mapping, 'virtual_minute': 0, 'delivered': {}, 'waiting_assets': [],
                'model_requests': 0, 'mode': 'confirmed_criteria_screening', 'formal_evaluation': False,
                'attempt': self.attempt or 'initial'}}
        with self.budget.connect() as db:
            db.execute('INSERT INTO partial_runs VALUES(?,?,?,?,?,?)', (identity, task_id, goal['goal_id'],
                run['state'], json.dumps(run['payload'], ensure_ascii=False), time.time()))
        self.log(run, 'run_created', {'mode': 'production_workflow_with_frozen_market',
            'criteria_confirmed': True, 'scope': '筛选、询证、等待及图片恢复；不计完整采购成功率'})
        return run

    def identity(self, task):
        return 'partial-' + task['task_id'].lower() + '-' + digest(task)[:12] + ('-' + self.attempt if self.attempt else '')

    def advance(self, task_id, models, *, hold_images=False, max_steps=30):
        with (self.root / 'runner.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return self._advance(task_id, models, hold_images=hold_images, max_steps=max_steps)

    def _advance(self, task_id, models, *, hold_images, max_steps):
        from ..tracking_store import now
        run = self.start(task_id, models)
        task = next(t for t in self.data['tasks'] if t['task_id'] == task_id)
        if run['payload']['dataset_sha256'] != digest(self.data):
            raise ValueError('partial_dataset_changed')
        worker, service, messages, _ = self.open_worker(task, run['payload']['store'], models)
        reverse = {value: key for key, value in run['payload']['mapping'].items()}
        with patch.dict(os.environ, {'IBB_EVAL10_BUDGET_DB': str(self.budget.path), 'IBB_EVAL10_PHASE': 'screening',
                'IBB_EVAL10_LABEL': task_id + ':production_screening' + (':' + self.attempt if self.attempt else ''),
                'IBB_GCS_BUCKET': '', 'IBB_DATABASE_URL': ''}):
            self.save(run, 'SCREENING')
            for step in range(max_steps):
                if not worker.run_once():
                    break
                current = worker.repo.get(OWNER, run['goal_id'])
                calls = worker.repo.requests(OWNER, run['goal_id'])
                run['payload']['model_requests'] = len(calls)
                self.log(run, 'worker_step', {'phase': current['phase'], 'model_requests': len(calls),
                    'last_error': current.get('last_error')})
                self.save(run, 'SCREENING')
                if current.get('last_error'):
                    self.save(run, 'NEEDS_REVIEW')
                    return run
            else:
                self.save(run, 'STEP_LIMIT')
                return run
            pending = []
            for candidate in worker.repo.candidates(OWNER, run['goal_id']):
                detail = service.detail(OWNER, run['goal_id'], candidate['candidate_id'])
                record = detail.get('investigation') or {}
                tasks = [t for t in record.get('pending_tasks', []) if t['kind'] == 'seller_contact' and t['status'] == 'PENDING']
                listing_id = reverse[candidate['item_id']]
                outgoing = messages.list(OWNER, run['goal_id'], candidate['candidate_id'])['outgoing']
                if any(s['status'] in ('UNKNOWN', 'DISPATCHING') for s in outgoing):
                    self.save(run, 'NEEDS_REVIEW')
                    self.log(run, 'send_outcome_unknown', {'listing_id': listing_id})
                    return run
                for task_to_send in tasks:
                    if any(s['task_id'] == task_to_send['task_id'] for s in outgoing):
                        continue
                    current = worker.repo.get(OWNER, run['goal_id'])
                    messages.send(OWNER, run['goal_id'], candidate['candidate_id'], {'event_id': 'approve-' + task_to_send['task_id'],
                        'expected_revision': current['revision'], 'task_id': task_to_send['task_id'],
                        'text': task_to_send['text'], 'confirmed': True})
                outgoing = messages.list(OWNER, run['goal_id'], candidate['candidate_id'])['outgoing']
                for outgoing_message in outgoing:
                    sent_at = run['payload'].setdefault('seller_requests', {}).setdefault(outgoing_message['id'],
                        {'virtual_minute': run['payload']['virtual_minute']})
                    self.log(run, 'seller_request_sent', {'listing_id': listing_id, 'text': outgoing_message['text'],
                        'outbox_id': outgoing_message['id'], 'request_virtual_minute': sent_at['virtual_minute']},
                        key='sent:' + outgoing_message['id'])
                check_ids = {identity for identity, check in record.get('checks', {}).items() if check['attribute'] == 'battery_health_pct'}
                sent = [s for s in outgoing
                    if s['status'] == 'SENT' and check_ids.intersection(s.get('check_ids', []))
                    and requests_battery_photo(s['text'])]
                if not sent:
                    continue
                parent = min(sent, key=lambda s: (s['authorized_at'], s['id']))
                for index, event in enumerate(task['world']['events']):
                    if event['listing_id'] != listing_id or event['after'] != 'request_battery_photo':
                        continue
                    key = 'event-' + str(index)
                    if key in run['payload']['delivered'] and run['payload']['delivered'][key].get('applied'):
                        continue
                    if event['kind'] == 'no_reply_before_deadline':
                        withheld = run['payload'].setdefault('withheld_events', [])
                        if key not in withheld:
                            self.log(run, 'seller_withholds_image', {'listing_id': listing_id, 'scenario_event': key}, key=key + ':withheld')
                            withheld.append(key)
                        continue
                    requested = run['payload']['seller_requests'][parent['id']]['virtual_minute']
                    pending.append((requested + event['delay_minutes'], index, event, candidate, parent))
            pending.sort(key=lambda r: (r[0], r[1]))
            records = image_records(self.budget)
            waiting = []
            delivered = False
            for due, index, event, candidate, sent in pending:
                key = 'event-' + str(index)
                record = records.get(event['asset_id'])
                if hold_images or not record or record['verdict'] != 'approved':
                    waiting.append(event['asset_id'])
                    self.log(run, 'waiting_for_fixture', {'asset_id': event['asset_id'], 'due_virtual_minute': due,
                        'listing_id': event['listing_id'], 'clock_paused': True}, key=key + ':waiting')
                    break
                raw = Path(record['path']).read_bytes()
                if hashlib.sha256(raw).hexdigest() != record['sha256']:
                    raise ValueError('approved_image_changed')
                run['payload']['virtual_minute'] = max(run['payload']['virtual_minute'], due)
                saved = run['payload']['delivered'].get(key)
                if not saved:
                    reply = {'messageId': run['identity'] + '-' + key, 'messageBody': event.get('text', ''),
                        'senderUsername': sent['source']['seller'], 'recipientUsername': sent['buyer'], 'createdDate': now(),
                        'messageMedia': [{'local_fixture_path': record['path'], 'sha256': record['sha256']}]}
                    saved = {'reply': reply, 'sent': sent, 'candidate_id': candidate['candidate_id'], 'applied': False}
                    run['payload']['delivered'][key] = saved
                    self.save(run, 'DELIVERING_IMAGE')
                messages.receive(OWNER, run['goal_id'], saved['candidate_id'], saved['sent'], 'local-conversation', saved['reply'])
                received = next(m for m in messages.list(OWNER, run['goal_id'], saved['candidate_id'])['incoming']
                    if m['reply']['messageId'] == saved['reply']['messageId'])
                saved['inbox_status'] = received['status']
                saved['images'] = received.get('images', [])
                if received['status'] != 'APPLIED':
                    self.save(run, 'NEEDS_REVIEW')
                    self.log(run, 'image_delivery_needs_review', {'asset_id': event['asset_id'], 'inbox_status': received['status']})
                    return run
                saved['applied'] = True
                self.log(run, 'image_delivered', {'asset_id': event['asset_id'], 'sha256': record['sha256'],
                    'listing_id': event['listing_id'], 'source': 'actual_image_bytes',
                    'transport_time': saved['reply']['createdDate'], 'inbox_status': received['status'],
                    'image_review_required': received.get('image_review_required'),
                    'readings': [image.get('reading') for image in received.get('images', [])]}, key=key + ':delivered')
                delivered = True
                self.save(run, 'IMAGE_RECEIVED')
            run['payload']['waiting_assets'] = sorted(set(waiting))
            current, decision = self.capture(run, worker, service)
            if waiting:
                state = 'WAITING_ASSET'
            elif delivered:
                state = 'IMAGE_RECEIVED'
            elif decision:
                state = decision['outcome']
            else:
                state = 'WAITING_SELLER'
            self.save(run, state)
            self.log(run, 'checkpoint', {'state': state, 'waiting_assets': run['payload']['waiting_assets'],
                'recommendations': current.get('recommendations', []), 'decision': decision, 'formal_success_scored': False})
            if delivered and not waiting:
                return self._advance(task_id, models, hold_images=hold_images, max_steps=max_steps)
            return run

    def capture(self, run, worker, service):
        reverse = {value: key for key, value in run['payload']['mapping'].items()}
        current = service.view(OWNER, run['goal_id'])
        run['payload']['recommendations'] = current.get('recommendations', [])
        run['payload']['production_phase'] = current['phase']
        run['payload']['candidates'] = []
        for candidate in worker.repo.candidates(OWNER, run['goal_id']):
            detail = service.detail(OWNER, run['goal_id'], candidate['candidate_id'])
            record = detail.get('investigation') or {}
            run['payload']['candidates'].append({'listing_id': reverse[candidate['item_id']], 'status': candidate['status'],
                'checks': [{'attribute': c['attribute'], 'status': c.get('requirement_status', 'UNKNOWN'),
                    'evidence_ids': c.get('evidence_ids', [])} for c in record.get('checks', {}).values()],
                'questions': [t['text'] for t in record.get('pending_tasks', []) if t['kind'] == 'seller_contact'],
                'result_fresh': candidate.get('result_fresh'), 'last_error': record.get('last_error'),
                'coverage_reviewed': (candidate.get('result') or {}).get('coverage_reviewed', False)})
        recommendations = []
        from ..goal_candidates import snapshot_total
        for candidate in current['candidates']:
            if candidate['candidate_id'] not in current['recommendations']:
                continue
            detail = service.detail(OWNER, run['goal_id'], candidate['candidate_id'])
            record = detail['investigation']
            recommendations.append({'listing_id': reverse[candidate['item_id']], 'candidate_id': candidate['candidate_id'],
                'item_plus_shipping_minor': snapshot_total(candidate['snapshot']), 'currency': 'USD',
                'budget_scope': current['budget_scope'], 'coverage_reviewed': candidate['result']['coverage_reviewed'],
                'findings': candidate['result']['findings'], 'evidence': record['evidence']})
        decision = None
        if recommendations:
            decision = {'outcome': 'BUY_READY', 'reason': '已复核的候选满足全部购买条件，可向买家提出购买建议。',
                'recommendations': recommendations, 'order_submitted': False, 'origin': 'production_goal_eligibility'}
        elif current['phase'] == 'NO_MATCH_IN_SEARCHED_SCOPE':
            decision = {'outcome': 'NO_SUITABLE_OPTION', 'reason': '本次搜索的候选均已排除，停止采购建议。',
                'recommendations': [], 'order_submitted': False, 'origin': 'production_goal_eligibility'}
        run['payload']['decision'] = decision
        return current, decision
