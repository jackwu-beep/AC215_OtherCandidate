import base64
import hashlib
import io
import json
import time
from urllib.parse import quote
from uuid import uuid4
from datetime import datetime

import httpx

from .tracking import add_reply, mark_sent
from .tracking_store import Conflict, now
from .ebay_oauth import BuyerAuthError

SCENARIOS = ('purchase', 'decline', 'conflict')
ORIGIN = 'https://api.ebay.com/commerce/message/v1'


def initialize(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS messaging_sessions(id TEXT PRIMARY KEY,status TEXT NOT NULL,
            next_poll REAL NOT NULL,lease_until REAL NOT NULL,owner TEXT,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS messaging_outbox(id TEXT PRIMARY KEY,tracker_id TEXT NOT NULL,
            status TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS messaging_inbox(id TEXT PRIMARY KEY,tracker_id TEXT NOT NULL,
            status TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS messaging_events(id TEXT PRIMARY KEY,tracker_id TEXT NOT NULL,
            kind TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS messaging_mock_provider(id TEXT PRIMARY KEY,tracker_id TEXT NOT NULL,
            payload TEXT NOT NULL);
    ''')


def stamp(db, tracker_id, kind, **payload):
    db.execute('INSERT INTO messaging_events VALUES(?,?,?,?)',
        ('msg_' + uuid4().hex, tracker_id, kind, json.dumps({'at': now(), **payload})))


def binding(record):
    return {k: record[k] for k in ('listing_id', 'seller', 'variant', 'snapshot_sha256')}


class MessageError(ValueError):
    pass


class EbayMessageClient:
    def __init__(self, token_provider, *, transport=None, origin=ORIGIN):
        self.token_provider, self.transport = token_provider, transport
        self.origin = origin
        self.media_warnings = []

    def request(self, method, path, **kwargs):
        token = self.token_provider()
        if not token:
            raise MessageError('buyer_oauth_required')
        try:
            with httpx.Client(timeout=20, trust_env=False, transport=self.transport) as client:
                response = client.request(method, self.origin + path,
                    headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}, **kwargs)
                if response.status_code in (401, 403):
                    raise MessageError('buyer_oauth_or_message_scope_denied')
                if response.status_code == 429:
                    raise MessageError('message_rate_limited')
                if response.status_code >= 500 and method == 'POST':
                    raise MessageError('message_outcome_unknown')
                if response.status_code >= 300:
                    raise MessageError('message_provider_rejected')
                if len(response.content) > 4 * 1024 * 1024:
                    raise MessageError('message_response_too_large')
                data = response.json()
                if not isinstance(data, dict):
                    raise MessageError('message_response_invalid')
                return data
        except (httpx.TimeoutException, httpx.NetworkError):
            raise MessageError('message_outcome_unknown' if method == 'POST' else 'message_read_unavailable') from None
        except (ValueError, httpx.HTTPError) as error:
            if isinstance(error, MessageError):
                raise
            raise MessageError('message_response_invalid') from None

    def send(self, record, request, key, conversation_id=None):
        if not 0 < len(request['text']) <= 2000:
            raise MessageError('message_text_limit')
        from .seller_message import validate_seller_message
        try:
            validate_seller_message(request['text'])
        except ValueError as error:
            raise MessageError(str(error)) from None
        body = {'messageText': request['text'], 'reference': {'referenceType': 'LISTING',
            'referenceId': record.get('ebay_source', {}).get('legacy_item_id') or record['listing_id']}}
        body.update({'conversationId': conversation_id} if conversation_id else {'otherPartyUsername': record['seller']})
        result = self.request('POST', '/send_message', json=body)
        if not isinstance(result.get('messageId'), str) or result.get('messageBody') != request['text']:
            raise MessageError('message_receipt_mismatch')
        return result

    def conversations(self, record):
        result, offset = [], 0
        for _ in range(20):
            page = self.request('GET', '/conversation', params={'conversation_type': 'FROM_MEMBERS',
                'reference_id': record.get('ebay_source', {}).get('legacy_item_id') or record['listing_id'],
                'reference_type': 'LISTING', 'other_party_username': record['seller'], 'limit': 10, 'offset': offset})
            rows = page.get('conversations', [])
            if not isinstance(rows, list):
                raise MessageError('message_response_invalid')
            result.extend(rows)
            if not page.get('next'):
                return result
            offset += 10
        raise MessageError('conversation_pagination_limit')

    def messages(self, conversation_id):
        result, offset = [], 0
        for _ in range(20):
            page = self.request('GET', '/conversation/' + quote(conversation_id, safe=''),
                params={'conversation_type': 'FROM_MEMBERS', 'limit': 50, 'offset': offset})
            rows = page.get('messages', [])
            if not isinstance(rows, list):
                raise MessageError('message_response_invalid')
            result.extend(rows)
            if not page.get('next'):
                return result
            offset += 50
        raise MessageError('message_pagination_limit')

    def images(self, message):
        from .ebay import safe_image_url
        self.media_warnings = []
        result = []
        media = message.get('messageMedia') or []
        if not isinstance(media, list) or len(media) > 5:
            raise MessageError('message_media_invalid')
        for entry in media:
            url = entry.get('mediaUrl', '')
            if entry.get('mediaType') != 'IMAGE' or not safe_image_url(url):
                self.media_warnings.append('attachment_requires_manual_review')
                continue
            try:
                with httpx.Client(timeout=20, trust_env=False, transport=self.transport) as client:
                    with client.stream('GET', url) as response:
                        if response.status_code != 200:
                            raise MessageError('message_image_download_failed')
                        data = bytearray()
                        for chunk in response.iter_bytes():
                            data.extend(chunk)
                            if len(data) > 5 * 1024 * 1024:
                                raise MessageError('message_image_too_large')
                from PIL import Image
                with Image.open(io.BytesIO(data)) as image:
                    if image.format not in ('PNG', 'JPEG') or image.width * image.height > 20000000:
                        raise MessageError('message_image_requires_manual_review')
                result.append({'data_base64': base64.b64encode(data).decode(), 'view': 'other', 'association': 'unknown'})
            except (httpx.HTTPError, OSError):
                raise MessageError('message_image_download_failed') from None
        return result


def demo_image(text=None):
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new('RGB', (1000, 600 if text is None else 280), 'white')
    draw = ImageDraw.Draw(image)
    if text:
        draw.text((35, 50), text, fill='black', font=ImageFont.load_default(size=42))
    else:
        draw.rounded_rectangle((340, 15, 660, 585), radius=35, fill='#303840')
        draw.rounded_rectangle((352, 30, 648, 570), radius=27, fill='#d0dce6')
        draw.rounded_rectangle((445, 30, 555, 48), radius=8, fill='#303840')
    buf = io.BytesIO()
    image.save(buf, format='PNG')
    return {'data_base64': base64.b64encode(buf.getvalue()).decode(),
        'view': 'battery_settings' if text else 'front_screen', 'association': 'seller_asserted_unit',
        **({} if text else {'relevance': 'phone_front', 'coverage': 'full'})}


class MockMessageClient(EbayMessageClient):
    def __init__(self, store, tracker_id, scenario):
        self.store, self.tracker_id, self.scenario = store, tracker_id, scenario
        self.key = None
        super().__init__(lambda: 'mock-buyer-token', transport=httpx.MockTransport(self.handle))

    @property
    def conversation_id(self):
        return 'mock-conversation-' + self.tracker_id

    def send(self, record, request, key, conversation_id=None):
        self.key = key
        return super().send(record, request, key, conversation_id)

    def rows(self):
        with self.store.connect() as db:
            return [json.loads(r[0]) for r in db.execute(
                'SELECT payload FROM messaging_mock_provider WHERE tracker_id=? ORDER BY rowid', (self.tracker_id,))]

    def handle(self, request):
        record = self.store.get(self.tracker_id)
        if request.method == 'POST' and request.url.path.endswith('/send_message'):
            body = json.loads(request.content)
            with self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                db.lock('mock-message', self.key)
                prior = db.execute('SELECT payload FROM messaging_mock_provider WHERE id=?', (self.key,)).fetchone()
                if prior:
                    return httpx.Response(200, json=json.loads(prior[0])['receipt'])
                count = db.execute('SELECT COUNT(*) FROM messaging_mock_provider WHERE tracker_id=?', (self.tracker_id,)).fetchone()[0]
                value = 87 if self.scenario == 'decline' else 88 if self.scenario == 'conflict' and count == 0 else 92
                image_value = 92 if self.scenario == 'conflict' else value
                receipt = {'messageId': 'mock-sent-' + self.key, 'messageBody': body['messageText'],
                    'createdDate': now(), 'senderUserName': 'mock-buyer', 'recipientUserName': record['seller']}
                message = {'messageId': 'mock-reply-' + self.key, 'messageBody': f'Battery health {value}%.',
                    'createdDate': now(), 'senderUsername': record['seller'], 'recipientUsername': 'mock-buyer',
                    'messageMedia': [{'mediaType': 'IMAGE', 'mediaName': 'battery.png',
                        'mediaUrl': 'https://i.ebayimg.com/mock/' + self.key + '.png'}]}
                payload = {'request': body, 'receipt': receipt, 'reply': message,
                    'image': demo_image('Maximum Capacity ' + str(image_value) + '%'),
                    'conversation_id': self.conversation_id, 'origin': 'mocked_message_api'}
                db.execute('INSERT INTO messaging_mock_provider VALUES(?,?,?)', (self.key, self.tracker_id, json.dumps(payload)))
            return httpx.Response(200, json=receipt)
        rows = self.rows()
        if request.url.path.endswith('/conversation'):
            return httpx.Response(200, json={'total': 1 if rows else 0, 'conversations': [{
                'conversationId': self.conversation_id, 'referenceType': 'LISTING',
                'referenceId': record.get('ebay_source', {}).get('legacy_item_id') or record['listing_id'],
                'conversationType': 'FROM_MEMBERS', 'latestMessage': rows[-1]['reply']}] if rows else []})
        if request.url.path.endswith('/' + self.conversation_id):
            return httpx.Response(200, json={'conversationType': 'FROM_MEMBERS',
                'messages': [m for r in rows for m in ({'messageId': r['receipt']['messageId'],
                    'messageBody': r['receipt']['messageBody'], 'senderUsername': 'mock-buyer',
                    'recipientUsername': record['seller']}, r['reply'])], 'total': len(rows) * 2})
        return httpx.Response(404, json={})

    def images(self, message):
        return [r['image'] for r in self.rows() if r['reply']['messageId'] == message['messageId']]


class MessagingLoop:
    def __init__(self, store, *, process_images=None, clock=time.time, poll_seconds=5, client_factory=None):
        self.store, self.clock, self.poll_seconds = store, clock, poll_seconds
        self.owner = 'messenger_' + uuid4().hex
        from .ebay_oauth import BuyerOAuth
        self.auth = BuyerOAuth(store.root)
        self.client_factory = client_factory or self._client
        if process_images is None:
            from .image_processing import process_images as process
            import os
            def process_images(entries, source, simulated, existing):
                images = process(entries, store.root, os.getenv('VISION_URL', 'http://127.0.0.1:9'), source, simulated, existing)
                for image in images:
                    store.persist_image(image)
                return images
        self.process_images = process_images

    def _client(self, record, session):
        if session['mode'] == 'mock':
            return MockMessageClient(self.store, record['tracker_id'], session['scenario'])
        status = self.auth.status()
        if not status['message_scope_verified'] or status['buyer'] != session['buyer']:
            raise MessageError('buyer_authorization_changed')
        return EbayMessageClient(self.auth.token, origin=self.auth.settings.origin + '/commerce/message/v1')

    def _sent_count(self, db, tracker_id):
        return db.execute("SELECT COUNT(*) FROM messaging_outbox WHERE tracker_id=? AND status IN ('SENT','APPLIED','UNKNOWN','DISPATCHING')", (tracker_id,)).fetchone()[0]

    def enable_live(self, tracker_id, expected_revision, confirmation, additional_messages=3):
        record = self.store.get(tracker_id)
        if not confirmation or record['revision'] != expected_revision:
            raise Conflict('confirm the current listing before enabling real messages')
        if record['is_simulated'] or not record.get('ebay_source'):
            raise ValueError('real messaging requires an imported eBay listing')
        if record['ebay_source'].get('environment') != self.auth.settings.environment:
            raise ValueError('buyer OAuth and listing environments must match')
        if type(additional_messages) is not int or not 1 <= additional_messages <= 3:
            raise ValueError('approve between one and three seller messages')
        request_id = record.get('current_request_id')
        if not any(r['request_id'] == request_id and r['status'] == 'DRAFT' for r in record['requests']):
            raise ValueError('review a current seller question before enabling sends')
        auth = self.auth.verify(reference_id=record['ebay_source'].get('legacy_item_id'), other_party_username=record['seller'])
        if record['seller'].casefold() == auth['buyer'].casefold():
            raise ValueError('buyer and seller must be different accounts')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock_case(tracker_id)
            if self.store.get(tracker_id)['revision'] != expected_revision:
                raise Conflict('listing changed during authorization')
            previous = db.execute('SELECT payload FROM messaging_sessions WHERE id=?', (tracker_id,)).fetchone()
            sent = self._sent_count(db, tracker_id)
            payload = {'mode': 'live', 'binding': binding(record), 'buyer': auth['buyer'],
                'conversation_id': None, 'created_at': now(), 'last_error': None,
                'send_limit': sent + additional_messages, 'approved_request_id': request_id,
                'approval_batch_size': additional_messages, 'send_approval_required': False}
            if previous:
                previous = json.loads(previous[0])
                if any(previous.get(k) != payload[k] for k in ('mode', 'binding', 'buyer')):
                    raise Conflict('messaging session is already bound')
                if previous.get('last_error'):
                    raise Conflict('resolve the existing messaging error before approving more sends')
                if previous.get('approved_request_id') != request_id and previous.get('send_approval_required'):
                    previous.update(send_limit=sent + additional_messages, approved_request_id=request_id,
                        approval_batch_size=additional_messages, send_approval_required=False)
                    db.execute('UPDATE messaging_sessions SET payload=?,next_poll=0,owner=NULL,lease_until=0 WHERE id=?', (json.dumps(previous), tracker_id))
                    stamp(db, tracker_id, 'live_send_allowance_approved', request_id=request_id, additional_messages=additional_messages)
            else:
                db.execute('INSERT INTO messaging_sessions VALUES(?,?,?,?,?,?)',
                    (tracker_id, 'ACTIVE', 0, 0, None, json.dumps(payload)))
                stamp(db, tracker_id, 'live_automation_enabled', buyer=auth['buyer'], binding=payload['binding'],
                    additional_messages=additional_messages, request_id=request_id)
        return self.status(tracker_id)

    def enable_mock(self, tracker_id, scenario):
        if scenario not in SCENARIOS:
            raise ValueError('unknown mock seller scenario')
        record = self.store.get(tracker_id)
        if not record['is_simulated']:
            raise ValueError('mock messaging is only available for simulated listings')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock_case(tracker_id)
            previous = db.execute('SELECT payload FROM messaging_sessions WHERE id=?', (tracker_id,)).fetchone()
            if previous:
                if json.loads(previous[0])['scenario'] != scenario:
                    raise Conflict('mock scenario is already bound')
                return self.status(tracker_id)
            payload = {'mode': 'mock', 'scenario': scenario, 'binding': binding(record),
                'buyer': 'mock-buyer', 'conversation_id': None, 'created_at': now(), 'last_error': None}
            db.execute('INSERT INTO messaging_sessions VALUES(?,?,?,?,?,?)',
                (tracker_id, 'ACTIVE', 0, 0, None, json.dumps(payload)))
            stamp(db, tracker_id, 'mock_automation_enabled', scenario=scenario)
        return self.status(tracker_id)

    def status(self, tracker_id):
        with self.store.connect() as db:
            row = db.execute('SELECT status,payload FROM messaging_sessions WHERE id=?', (tracker_id,)).fetchone()
            if not row:
                connected = self.auth.status()['message_scope_verified']
                return {'mode': 'not_connected', 'status': 'NOT_CONNECTED', 'real_platform_send': False,
                    'buyer_connected': connected,
                    'reason': 'seller messages are not enabled for this listing' if connected else
                        'buyer OAuth and commerce.message scope are not connected', 'events': []}
            events = [{'kind': r[0], **json.loads(r[1])} for r in db.execute(
                'SELECT kind,payload FROM messaging_events WHERE tracker_id=? ORDER BY rowid', (tracker_id,))]
            session = json.loads(row[1])
            if session['mode'] == 'live':
                saved = db.execute('SELECT payload FROM trackers WHERE id=?', (tracker_id,)).fetchone()
                record = json.loads(saved[0]) if saved else {}
                request = next((r for r in record.get('requests', []) if r['request_id'] == record.get('current_request_id') and r['status'] == 'DRAFT'), None)
                existing = request and db.execute("SELECT 1 FROM messaging_outbox WHERE id=? AND tracker_id=? AND status IN ('SENT','APPLIED','UNKNOWN','DISPATCHING')",
                    (request['request_id'], tracker_id)).fetchone()
                session['send_approval_required'] = bool(request and not existing and (self._sent_count(db, tracker_id) >= session.get('send_limit', 1)
                    or session.get('approval_batch_size', 1) == 1 and request['request_id'] != session.get('approved_request_id')))
            return {**session, 'status': row[0], 'events': events,
                'real_platform_send': any(e['kind'] == 'ebay_api_send' for e in events)}

    def _claim(self):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for tracker_id, payload in db.execute('SELECT id,payload FROM messaging_sessions WHERE status=? AND next_poll<=? AND lease_until<=? ORDER BY rowid',
                    ('ACTIVE', self.clock(), self.clock())).fetchall():
                if not db.lock('message-session', tracker_id, wait=False):
                    continue
                changed = db.execute('UPDATE messaging_sessions SET owner=?,lease_until=? WHERE id=? AND lease_until<=?',
                    (self.owner, self.clock() + 90, tracker_id, self.clock())).rowcount
                if changed:
                    return tracker_id, json.loads(payload)
        return None

    def run_once(self):
        claim = self._claim()
        if claim is None:
            return False
        tracker_id, session = claim
        status = 'ACTIVE'
        try:
            record = self.store.get(tracker_id)
            from .agent.repository import AgentRepository
            run = AgentRepository(self.store).for_tracker(tracker_id)
            if not run or run['lifecycle'] != 'OPEN':
                status = 'CLOSED'
            elif binding(record) != session['binding']:
                status = 'STALE'
            elif not ((session['mode'] == 'mock' and record['is_simulated']) or
                    (session['mode'] == 'live' and not record['is_simulated'] and record.get('ebay_source'))):
                status = 'BLOCKED'
            else:
                client = self.client_factory(record, session)
                if not session.get('conversation_id'):
                    with self.store.connect() as db:
                        rows = db.execute("SELECT payload FROM messaging_outbox WHERE tracker_id=? AND status IN ('SENT','APPLIED') ORDER BY rowid DESC", (tracker_id,)).fetchall()
                    session['conversation_id'] = next((p.get('conversation_id') for (raw,) in rows
                        if (p := json.loads(raw)).get('binding') == binding(record) and p.get('conversation_id')), None)
                request = next((r for r in record['requests'] if r['request_id'] == record.get('current_request_id') and r['status'] == 'DRAFT'), None)
                task = next((t for t in run['pending_tasks'] if t['kind'] == 'manual_send' and request and t['request_id'] == request['request_id']), None)
                with self.store.connect() as db:
                    sent = self._sent_count(db, tracker_id)
                    existing_intent = request and db.execute("SELECT status FROM messaging_outbox WHERE id=? AND tracker_id=? AND status IN ('SENT','APPLIED','UNKNOWN','DISPATCHING')",
                        (request['request_id'], tracker_id)).fetchone()
                changed_single = request and session.get('approval_batch_size', 1) == 1 and request['request_id'] != session.get('approved_request_id')
                session['send_approval_required'] = bool(session['mode'] == 'live' and task and not existing_intent and (sent >= session.get('send_limit', 1) or changed_single))
                if task and run['result_fresh'] and not session['send_approval_required']:
                    self._send(record, session, client, request)
                    session['idle_polls'] = 0
                elif session.get('conversation_id') and run['result_fresh']:
                    before = record['revision']
                    for message in sorted(client.messages(session['conversation_id']), key=lambda m: m.get('createdDate', '')):
                        self._receive(self.store.get(tracker_id), session, client, message)
                    session['idle_polls'] = min(4, session.get('idle_polls', 0) + 1) if self.store.get(tracker_id)['revision'] == before else 0
                session['last_error'] = None
        except MessageError as error:
            session['last_error'] = None if str(error) == 'seller_send_approval_required' else str(error)
            if session['mode'] == 'live' and str(error) == 'buyer_oauth_or_message_scope_denied':
                self.auth.invalidate()
            status = 'BLOCKED' if str(error) in ('message_outcome_unknown', 'buyer_oauth_or_message_scope_denied',
                'buyer_authorization_changed', 'message_provider_rejected', 'message_text_limit') else 'ACTIVE'
        except BuyerAuthError as error:
            status, session['last_error'] = 'BLOCKED', str(error)
            self.auth.invalidate()
        except (ValueError, Conflict) as error:
            session['last_error'] = str(error)
        except KeyError:
            try:
                self.store.get(tracker_id)
                status, session['last_error'] = 'BLOCKED', 'message_response_field_missing'
            except KeyError:
                status = 'CLOSED'
        finally:
            delay = min(300, max(30, self.poll_seconds) * 2 ** session.get('idle_polls', 0)) if session['mode'] == 'live' and self.poll_seconds else self.poll_seconds
            with self.store.connect() as db:
                changed = db.execute('UPDATE messaging_sessions SET status=?,payload=?,next_poll=?,lease_until=0,owner=NULL WHERE id=? AND owner=?',
                    (status, json.dumps(session), self.clock() + delay, tracker_id, self.owner)).rowcount
                if changed and session.get('last_error'):
                    stamp(db, tracker_id, 'messaging_error', reason=session['last_error'])
        return True

    def _send(self, record, session, client, request):
        tracker_id, key = record['tracker_id'], request['request_id']
        live = session['mode'] == 'live'
        origin = 'ebay_message_api' if live else 'mocked_message_api'
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute('SELECT status,payload FROM messaging_outbox WHERE id=?', (key,)).fetchone()
            if prior and prior[0] == 'APPLIED':
                return
            if prior and prior[0] in ('UNKNOWN', 'DISPATCHING'):
                raise MessageError('message_outcome_unknown')
            payload = json.loads(prior[1]) if prior else {'request': request, 'binding': binding(record), 'origin': origin}
            changed_single = session.get('approval_batch_size', 1) == 1 and key != session.get('approved_request_id')
            if live and not payload.get('receipt') and (self._sent_count(db, tracker_id) >= session.get('send_limit', 1) or changed_single):
                session['send_approval_required'] = True
                raise MessageError('seller_send_approval_required')
            if not prior:
                db.execute('INSERT INTO messaging_outbox VALUES(?,?,?,?)', (key, tracker_id, 'PREPARED', json.dumps(payload)))
        if not payload.get('receipt'):
            latest = self.store.get(tracker_id)
            if binding(latest) != payload['binding'] or latest.get('current_request_id') != key:
                raise MessageError('message_draft_invalidated')
            if live:
                client.token_provider()
            with self.store.connect() as db:
                changed = db.execute('UPDATE messaging_outbox SET status=? WHERE id=? AND status=?', ('DISPATCHING', key, 'PREPARED')).rowcount
                if not changed:
                    raise MessageError('message_outcome_unknown')
            try:
                payload['receipt'] = client.send(record, request, key, session.get('conversation_id'))
                with self.store.connect() as db:
                    db.execute('UPDATE messaging_outbox SET status=?,payload=? WHERE id=?', ('SENT', json.dumps(payload), key))
                    stamp(db, tracker_id, 'ebay_api_send' if live else 'simulated_api_send', request_id=key,
                        provider_message_id=payload['receipt']['messageId'], text=request['text'])
            except MessageError:
                with self.store.connect() as db:
                    db.execute('UPDATE messaging_outbox SET status=? WHERE id=?', ('UNKNOWN', key))
                raise
        if not payload.get('conversation_id'):
            conversations = client.conversations(record)
            reference_id = record.get('ebay_source', {}).get('legacy_item_id') or record['listing_id']
            selected = [c for c in conversations if c.get('referenceId') == reference_id
                and c.get('conversationType') == 'FROM_MEMBERS' and any(m.get('messageId') == payload['receipt']['messageId']
                    for m in client.messages(c['conversationId']))]
            if len(selected) != 1:
                raise MessageError('conversation_binding_unresolved')
            payload['conversation_id'] = selected[0]['conversationId']
            with self.store.connect() as db:
                db.execute('UPDATE messaging_outbox SET payload=? WHERE id=?', (json.dumps(payload), key))
        session['conversation_id'] = payload['conversation_id']
        current = self.store.get(tracker_id)
        body = {'action': 'messaging_sent', 'request_id': key, 'provider_message_id': payload['receipt']['messageId']}
        event_id = 'message-send:' + key
        def apply(row):
            result = mark_sent(row, {'request_id': key, 'confirmation': True, 'mode': 'ebay_api' if live else 'simulation', 'deadline_hours': 48})
            active = next(r for r in result['requests'] if r['request_id'] == key)
            active.update(transport=origin, provider_message_id=payload['receipt']['messageId'], conversation_id=session['conversation_id'])
            return result
        self.store.update(tracker_id, event_id, current['revision'], body, apply)
        with self.store.connect() as db:
            db.execute('UPDATE messaging_outbox SET status=? WHERE id=?', ('APPLIED', key))

    def _receive(self, record, session, client, message):
        tracker_id, message_id = record['tracker_id'], message.get('messageId')
        live = session['mode'] == 'live'
        origin = 'ebay_message_api' if live else 'mocked_message_api'
        text = message.get('messageBody') or ''
        if not isinstance(text, str) or len(text) > 20000:
            raise MessageError('message_text_invalid')
        if message.get('senderUsername') == session['buyer'] and message.get('recipientUsername') == record['seller']:
            return
        if not isinstance(message_id, str) or not message_id:
            raise MessageError('message_identity_missing')
        if message.get('senderUsername') != record['seller'] or message.get('recipientUsername') != session['buyer']:
            raise MessageError('message_party_mismatch')
        if live:
            try:
                created = datetime.fromisoformat(message['createdDate'].replace('Z', '+00:00'))
                if created < datetime.fromisoformat(session['created_at']):
                    return
            except (ValueError, TypeError, KeyError):
                raise MessageError('message_timestamp_invalid') from None
        immutable = {k: message.get(k) for k in ('messageId', 'messageBody', 'senderUsername', 'recipientUsername', 'createdDate', 'messageMedia')}
        message_hash = hashlib.sha256(json.dumps(immutable, sort_keys=True).encode()).hexdigest()
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            known = db.execute('SELECT status,payload,tracker_id FROM messaging_inbox WHERE id=?', (message_id,)).fetchone()
            if known:
                if known[2] != tracker_id:
                    raise MessageError('message_belongs_to_another_listing')
                saved = json.loads(known[1])
                old = {k: saved['message'].get(k) for k in immutable}
                if old != immutable:
                    raise MessageError('message_id_content_changed')
                message_hash = saved['sha256']
                if known[0] == 'APPLIED':
                    return
            else:
                db.execute('INSERT INTO messaging_inbox VALUES(?,?,?,?)', (message_id, tracker_id, 'RECEIVED',
                    json.dumps({'message': message, 'sha256': message_hash, 'conversation_id': session['conversation_id'], 'origin': origin})))
        event_id = 'message-receive:' + message_id
        body = {'action': 'messaging_received', 'message_id': message_id, 'sha256': message_hash}
        if not self.store.replay(tracker_id, event_id, body):
            entries = client.images(message)
            session['media_warnings'] = getattr(client, 'media_warnings', [])
            if live:
                from .image_processing import process_images
                images = process_images(entries, self.store.root, '', 'reply_' + event_id, False, record['images'], auto_detect=True)
                for image in images:
                    self.store.persist_image(image)
            else:
                images = self.process_images(entries, 'reply_' + event_id, True, record['images'])
            from .planner import extract
            extraction = extract(text, 'reply_' + event_id, False)
            def apply(current):
                active = next((r for r in reversed(current['requests']) if r['status'] in ('AWAITING_REPLY', 'NO_REPLY')
                    and r.get('conversation_id') == session['conversation_id']), None)
                if active is None:
                    active = {'request_id': 'incoming_' + event_id, 'text': '', 'gap_ids': [],
                        'fields': [f['field'] for f in current['analysis']['findings']], 'status': 'AWAITING_REPLY',
                        'sent_at': None, 'deadline': None, 'mode': 'incoming_evidence'}
                    current['requests'].append(active)
                result = add_reply(current, {'event_id': event_id, 'request_id': active['request_id'], 'message': text,
                    'conversation_id': session['conversation_id'], 'context': None, 'associated_image_ids': [], 'declined_fields': []}, images, extraction)
                result['replies'][-1].update(transport=origin, provider_message_id=message_id,
                    provider_created_at=message.get('createdDate'), media_warnings=session.get('media_warnings', []))
                return result
            self.store.update(tracker_id, event_id, record['revision'], body, apply)
        with self.store.connect() as db:
            db.execute('UPDATE messaging_inbox SET status=? WHERE id=?', ('APPLIED', message_id))
            stamp(db, tracker_id, 'ebay_api_reply' if live else 'simulated_api_reply', provider_message_id=message_id, text=text)
