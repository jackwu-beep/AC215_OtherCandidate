import json
import os
import time
from datetime import datetime
from uuid import uuid4

from contracts.investigation import Evidence
from .agent.tools import digest
from .ebay_oauth import BuyerOAuth, BuyerAuthError
from .messaging import EbayMessageClient, MessageError
from .tracking_store import Conflict, now
from .observability import bound, correlation, emit


class InvestigationMessages:
    def __init__(self, repo, *, client_factory=None, clock=time.time):
        self.repo, self.clock = repo, clock
        self.owner = 'research_messages_' + uuid4().hex
        self.auth = BuyerOAuth(repo.store.root)
        self.client_factory = client_factory or self.client
        with repo.store.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS research_message_sessions(id TEXT PRIMARY KEY,status TEXT NOT NULL,next_poll REAL NOT NULL,
                    lease_until REAL NOT NULL,owner TEXT,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS research_outbox(id TEXT PRIMARY KEY,case_id TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS research_inbox(id TEXT PRIMARY KEY,case_id TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
            ''')

    def client(self, record, session):
        if session.get('transport') == 'simulated':
            if os.getenv('IBB_INVESTIGATOR_SIMULATED_MESSAGES') != '1' or not record['is_simulated'] or record.get('ebay_source'):
                raise ValueError('simulation_transport_not_allowed')
            from .simulated_messages import SimulatedMessages
            return SimulatedMessages(self.repo, record, session)
        state = self.auth.status()
        if not state['message_scope_verified'] or state['buyer'] != session['buyer']:
            raise BuyerAuthError('buyer_authorization_changed')
        return EbayMessageClient(self.auth.token, origin=self.auth.settings.origin + '/commerce/message/v1')

    def status(self, identity):
        with self.repo.store.connect() as db:
            row = db.execute('SELECT status,payload FROM research_message_sessions WHERE id=?', (identity,)).fetchone()
            outbox = [{'id': r[0], 'status': r[1], 'receipt': json.loads(r[2]).get('receipt')} for r in db.execute('SELECT id,status,payload FROM research_outbox WHERE case_id=? ORDER BY rowid', (identity,))]
        return {'status': row[0] if row else 'NOT_ENABLED', **(json.loads(row[1]) if row else {}), 'outbox': outbox,
            'production_enabled': os.getenv('IBB_INVESTIGATOR_LIVE_MESSAGES') == '1',
            'simulation_enabled': os.getenv('IBB_INVESTIGATOR_SIMULATED_MESSAGES') == '1'}

    def enable(self, identity, revision, task_id, confirmation):
        if os.getenv('IBB_INVESTIGATOR_LIVE_MESSAGES') != '1':
            raise ValueError('investigator_production_messages_not_enabled')
        record = self.repo.get(identity)
        source = record.get('ebay_source')
        task = next((t for t in record['pending_tasks'] if t['task_id'] == task_id and t['kind'] == 'seller_contact' and t['status'] == 'PENDING'), None)
        if not confirmation or record['revision'] != revision or not record['result_fresh'] or record['lifecycle'] != 'OPEN' or not task:
            raise Conflict('review_current_investigation_question')
        if record['is_simulated'] or not source or source['environment'] != self.auth.settings.environment:
            raise ValueError('real_imported_listing_required')
        buyer = self.auth.verify(reference_id=source['legacy_item_id'], other_party_username=source['seller'])['buyer']
        if buyer.casefold() == source['seller'].casefold():
            raise ValueError('buyer_and_seller_must_differ')
        return self._approve(record, task_id, buyer, source, 'live')

    def enable_simulated(self, identity, revision, task_id, confirmation, scenario):
        if os.getenv('IBB_INVESTIGATOR_SIMULATED_MESSAGES') != '1':
            raise ValueError('simulated_messages_not_enabled')
        record = self.repo.get(identity)
        if not record['is_simulated'] or record.get('ebay_source'):
            raise ValueError('simulation_requires_simulated_product_without_ebay_binding')
        if scenario not in ('purchase', 'decline', 'conflict'):
            raise ValueError('unknown_simulation_scenario')
        requirements = record['intent']['requirements']
        if (len(requirements) != 1 or type(requirements[0]['target']) not in (int, float)
                or requirements[0]['operator'] not in ('gte', 'lte', 'eq')):
            raise ValueError('simulation_requires_one_numeric_requirement')
        if not confirmation or record['revision'] != revision or not record['result_fresh'] or record['lifecycle'] != 'OPEN' or record.get('paused'):
            raise Conflict('review_current_investigation_question')
        source = {'seller': 'simulated-seller', 'environment': 'simulated', 'legacy_item_id': identity}
        return self._approve(record, task_id, 'simulated-buyer', source, 'simulated', scenario)

    def _approve(self, record, task_id, buyer, source, transport, scenario=None):
        identity = record['case_id']
        task = next((t for t in record['pending_tasks'] if t['task_id'] == task_id and t['kind'] == 'seller_contact' and t['status'] == 'PENDING'), None)
        if not task:
            raise Conflict('review_current_investigation_question')
        from .goal_negotiation import closes_price, PRICE_REQUEST
        if closes_price(record) and PRICE_REQUEST.search(task['text']):
            raise Conflict('price_discussion_closed_no_further_offers')
        if record.get('purchase_goal_id') and PRICE_REQUEST.search(task['text']):
            raise Conflict('price_proposals_require_bounded_negotiation')
        with self.repo.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', identity)
            latest = self.repo.get(identity)
            current_task = next((t for t in latest['pending_tasks'] if t['task_id'] == task_id and t['status'] == 'PENDING'), None)
            if (latest['input_fingerprint'] != record['input_fingerprint'] or latest['revision'] != record['revision']
                    or latest['lifecycle'] != 'OPEN' or latest.get('paused') or not latest['result_fresh']
                    or not current_task or current_task['text'] != task['text']):
                raise Conflict('investigation_changed_during_approval')
            previous = db.execute('SELECT payload FROM research_message_sessions WHERE id=?', (identity,)).fetchone()
            session = json.loads(previous[0]) if previous else {'buyer': buyer, 'source': source, 'created_at': now(),
                'conversation_id': None, 'transport': transport, 'scenario': scenario}
            if (session['buyer'] != buyer or session['source'] != source or session.get('last_error')
                    or session.get('transport', 'live') != transport or session.get('scenario') != scenario):
                raise Conflict('existing_message_binding_or_error')
            if session.get('task_id') == task_id:
                return self.status(identity)
            sent = db.execute('SELECT COUNT(*) FROM research_outbox WHERE case_id=?', (identity,)).fetchone()[0]
            session.update(task_id=task_id, approved_text=task['text'], input_fingerprint=record['input_fingerprint'],
                send_limit=sent + 1, send_approval_required=False, last_error=None, transport=transport, scenario=scenario, correlation=correlation())
            db.execute('INSERT INTO research_message_sessions VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,payload=excluded.payload,next_poll=0,owner=NULL,lease_until=0',
                (identity, 'ACTIVE', 0, 0, None, json.dumps(session)))
        emit('message.approved', case_id=identity, task_id=task_id, transport=transport)
        return self.status(identity)

    def run_once(self):
        with self.repo.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT id,payload FROM research_message_sessions WHERE status='ACTIVE' AND next_poll<=? AND lease_until<=? ORDER BY rowid LIMIT 1", (self.clock(), self.clock())).fetchone()
            if not row:
                return False
            identity, raw = row
            if not db.lock('research-case', identity, wait=False):
                return False
            changed = db.execute('UPDATE research_message_sessions SET owner=?,lease_until=? WHERE id=? AND lease_until<=?',
                (self.owner, self.clock() + 90, identity, self.clock())).rowcount
            if not changed:
                return False
        session = json.loads(raw)
        with bound(**{**session.get('correlation', {}), 'case_id': identity, 'transport': session.get('transport', 'live')}):
            return self._process(identity, session)

    def _process(self, identity, session):
        status = 'ACTIVE'
        try:
            record = self.repo.get(identity)
            if record['lifecycle'] != 'OPEN':
                status = 'CLOSED'
            elif record.get('paused'):
                session['last_error'] = 'investigation_paused'
            else:
                client = self.client_factory(record, session)
                with self.repo.store.connect() as db:
                    saved = db.execute('SELECT case_id,status,payload FROM research_outbox WHERE id=?', (session['task_id'],)).fetchone()
                if saved and saved[0] != identity:
                    raise MessageError('message_case_mismatch')
                row = saved[1:] if saved else None
                if not row or row[0] != 'APPLIED':
                    self.send(record, session, client, row)
                elif session.get('conversation_id'):
                    for message in client.messages(session['conversation_id']):
                        self.receive(identity, session, client, message)
                current = self.repo.get(identity)
                session['send_approval_required'] = any(t['kind'] == 'seller_contact' and t['status'] == 'PENDING' and t['task_id'] != session['task_id'] for t in current['pending_tasks'])
                session['idle_polls'] = min(4, session.get('idle_polls', 0) + 1)
                session['last_error'] = None
        except (MessageError, BuyerAuthError, ValueError, KeyError) as error:
            session['last_error'] = str(error)
            emit('message.failed', severity='WARNING', exception_type=type(error).__name__, error_code='message_operation_failed')
            status = 'ACTIVE' if str(error) in ('conversation_binding_unresolved', 'message_read_failed', 'message_connection_failed') else 'BLOCKED'
        finally:
            with self.repo.store.connect() as db:
                db.execute('UPDATE research_message_sessions SET status=?,next_poll=?,lease_until=0,owner=NULL,payload=? WHERE id=? AND owner=?',
                    (status, self.clock() + (.25 if session.get('transport') == 'simulated' else min(300, 30 * 2 ** session.get('idle_polls', 0))), json.dumps(session), identity, self.owner))
        return True

    def send(self, record, session, client, row):
        key, identity = session['task_id'], record['case_id']
        if row and row[0] in ('DISPATCHING', 'UNKNOWN'):
            raise MessageError('message_outcome_unknown')
        saved = json.loads(row[1]) if row else {'text': session['approved_text'], 'source': session['source']}
        if not saved.get('receipt'):
            if record['input_fingerprint'] != session['input_fingerprint']:
                raise MessageError('approved_question_invalidated')
            with self.repo.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                db.lock('research-case', identity)
                latest = self.repo.get(identity)
                from .goal_negotiation import closes_price, PRICE_REQUEST
                if closes_price(latest) and PRICE_REQUEST.search(session['approved_text']):
                    raise MessageError('price_discussion_closed_no_further_offers')
                if latest.get('purchase_goal_id') and PRICE_REQUEST.search(session['approved_text']):
                    raise MessageError('price_proposals_require_bounded_negotiation')
                task = next((t for t in latest['pending_tasks'] if t['task_id'] == key
                    and t['kind'] == 'seller_contact' and t['status'] == 'PENDING'), None)
                if (not latest['result_fresh'] or latest['lifecycle'] != 'OPEN' or latest.get('paused')
                        or latest['input_fingerprint'] != session['input_fingerprint'] or not task
                        or task['text'] != session['approved_text']
                        or (session.get('transport') == 'simulated' and (not latest['is_simulated'] or latest.get('ebay_source')))
                        or (session.get('transport', 'live') == 'live' and latest.get('ebay_source') != session['source'])):
                    raise MessageError('approved_question_invalidated')
                if not row:
                    count = db.execute('SELECT COUNT(*) FROM research_outbox WHERE case_id=?', (identity,)).fetchone()[0]
                    if count >= session['send_limit']:
                        raise MessageError('seller_send_approval_required')
                    db.execute('INSERT INTO research_outbox VALUES(?,?,?,?)', (key, identity, 'PREPARED', json.dumps(saved)))
                changed = db.execute("UPDATE research_outbox SET status='DISPATCHING' WHERE id=? AND status='PREPARED'", (key,)).rowcount
                if not changed:
                    raise MessageError('message_outcome_unknown')
            try:
                adapted = {'seller': session['source']['seller'], 'listing_id': record['product']['subject'], 'ebay_source': session['source']}
                saved['receipt'] = client.send(adapted, {'text': saved['text']}, key, session.get('conversation_id'))
                with self.repo.store.connect() as db:
                    db.execute("UPDATE research_outbox SET status='SENT',payload=? WHERE id=?", (json.dumps(saved), key))
                emit('message.sent', task_id=key, message_id=saved['receipt']['messageId'], transport=session.get('transport', 'live'))
            except MessageError:
                with self.repo.store.connect() as db:
                    db.execute("UPDATE research_outbox SET status='UNKNOWN' WHERE id=?", (key,))
                raise
        if not saved.get('conversation_id'):
            adapted = {'seller': session['source']['seller'], 'listing_id': record['product']['subject'], 'ebay_source': session['source']}
            matches = [c for c in client.conversations(adapted) if c.get('referenceId') == session['source']['legacy_item_id']
                and c.get('conversationType') == 'FROM_MEMBERS'
                and any(m.get('messageId') == saved['receipt']['messageId'] for m in client.messages(c['conversationId']))]
            if len(matches) != 1:
                raise MessageError('conversation_binding_unresolved')
            saved['conversation_id'] = matches[0]['conversationId']
        session['conversation_id'] = saved['conversation_id']
        with self.repo.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', identity)
            current = self.repo.get(identity)
            for task in current['pending_tasks']:
                if task['task_id'] == key:
                    task.update(status='AWAITING_REPLY', provider_message_id=saved['receipt']['messageId'])
            self.repo._write(db, current)
            db.execute("UPDATE research_outbox SET status='APPLIED',payload=? WHERE id=?", (json.dumps(saved), key))

    def receive(self, identity, session, client, message):
        if message.get('senderUsername') == session['buyer']:
            return
        if message.get('senderUsername') != session['source']['seller'] or message.get('recipientUsername') != session['buyer']:
            raise MessageError('message_party_mismatch')
        try:
            if datetime.fromisoformat(message['createdDate'].replace('Z', '+00:00')) < datetime.fromisoformat(session['created_at']):
                return
        except (ValueError, KeyError, TypeError):
            raise MessageError('message_timestamp_invalid') from None
        key = message.get('messageId')
        if not isinstance(key, str) or not key:
            raise MessageError('message_identity_missing')
        immutable = {k: message.get(k) for k in ('messageId', 'messageBody', 'senderUsername', 'recipientUsername', 'createdDate', 'messageMedia')}
        if session.get('transport') == 'simulated':
            immutable['simulation_evidence'] = message.get('simulation_evidence')
        checksum = digest(immutable)
        with self.repo.store.connect() as db:
            row = db.execute('SELECT case_id,status,payload FROM research_inbox WHERE id=?', (key,)).fetchone()
            if row:
                if row[0] != identity or json.loads(row[2])['sha256'] != checksum:
                    raise MessageError('message_identity_changed')
                if row[1] == 'APPLIED':
                    return
            else:
                db.execute('INSERT INTO research_inbox VALUES(?,?,?,?)', (key, identity, 'RECEIVED', json.dumps({'sha256': checksum, 'message': message})))
        record = self.repo.get(identity)
        text = message.get('messageBody') or ''
        entries = [Evidence(evidence_id='ebay_' + key, attribute='seller_reply', value=None, text=text,
            kind='seller_statement', subject=record['product']['subject']).model_dump()] if text.strip() else []
        if session.get('transport') == 'simulated':
            entries.extend(Evidence.model_validate(e).model_dump() for e in message.get('simulation_evidence', []))
        media = client.images(message)
        if media:
            from .image_processing import process_images
            images = process_images(media, self.repo.store.root, '', 'research_' + key, False, auto_detect=True)
            for image in images:
                self.repo.store.persist_image(image)
                if image.get('ocr_text'):
                    entries.append(Evidence(evidence_id=image['image_id'], attribute='image_ocr', value=None,
                        text=image['ocr_text'], kind='observation', subject=record['product']['subject']).model_dump())
        if not entries:
            raise MessageError('message_requires_manual_evidence_review')
        self.repo.evidence(identity, record['revision'], 'ebay-reply:' + key, entries)
        emit('message.received', message_id=key, result_invalidated=True, transport=session.get('transport', 'live'))
        with self.repo.store.connect() as db:
            db.execute("UPDATE research_inbox SET status='APPLIED' WHERE id=?", (key,))
