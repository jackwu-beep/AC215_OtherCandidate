from datetime import datetime, timezone
import json
import os
import re
import time

from .agent.tools import digest
from .goal_accounts import GoalAccounts
from .tracking_store import Conflict, now


def initialize(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS purchase_goal_outbox(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,goal_id TEXT NOT NULL,candidate_id TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS purchase_goal_inbox(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,goal_id TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
    ''')


class GoalMessages:
    def __init__(self, service, *, accounts=None, client_factory=None, image_processor=None):
        self.service, self.repo = service, service.repo
        self.accounts = accounts or GoalAccounts(self.repo.store)
        self.client_factory = client_factory or self.accounts.client
        self.injected = client_factory is not None
        with self.repo.store.connect() as db:
            initialize(db)
        from .goal_media import GoalMedia
        self.media = GoalMedia(self.repo.store, inspector=image_processor)

    def source(self, owner, goal_id, candidate_id):
        detail = self.service.detail(owner, goal_id, candidate_id)
        candidate = detail['candidate']
        item = candidate.get('snapshot', {}).get('item', {})
        match = re.fullmatch(r'v1\|(\d{9,15})\|\d+', candidate['item_id'])
        if not match or not item.get('seller'):
            raise ValueError('verified_listing_identity_and_seller_required')
        return {'listing_id': match[1], 'seller': item['seller']}

    def enabled(self):
        return self.injected or os.getenv('IBB_GOAL_SELLER_CONNECTOR') == 'ebay'

    def list(self, owner, goal_id, candidate_id):
        self.repo.candidate(owner, goal_id, candidate_id)
        with self.repo.store.connect() as db:
            outgoing = [dict(id=r[0], status=r[1], **json.loads(r[2])) for r in db.execute('SELECT id,status,payload FROM purchase_goal_outbox WHERE owner_id=? AND goal_id=? AND candidate_id=?', (owner, goal_id, candidate_id))]
            incoming = [dict(id=r[0], status=r[1], **json.loads(r[2])) for r in db.execute('SELECT id,status,payload FROM purchase_goal_inbox WHERE owner_id=? AND goal_id=?', (owner, goal_id)) if json.loads(r[2]).get('candidate_id') == candidate_id]
        return {'outgoing': outgoing, 'incoming': incoming, 'enabled': self.enabled()}

    def send(self, owner, goal_id, candidate_id, payload):
        if not self.enabled():
            raise ValueError('seller_connector_disabled_use_manual_transfer')
        if not payload['confirmed']:
            raise ValueError('exact_message_confirmation_required')
        detail = self.service.detail(owner, goal_id, candidate_id)
        goal = self.repo.get(owner, goal_id)
        if detail['candidate'].get('status')=='UNAVAILABLE' or (detail['candidate'].get('snapshot') or {}).get('item',{}).get('unavailable_reason'):
            raise Conflict('listing_unavailable_no_further_messages')
        from .goal_review import policy_block
        if policy_block(goal, detail['candidate']):
            raise Conflict('restore_rejected_option_before_sending')
        from .seller_message import validate_seller_message
        validate_seller_message(payload['text'], limit=300)
        from .goal_negotiation import blocks_message, current as current_negotiation, draft, scope
        negotiating = payload['task_id'].startswith('neg_')
        record = detail['investigation'] or {}
        if not record and not negotiating:
            raise ValueError('current_investigation_required')
        source = self.source(owner, goal_id, candidate_id)
        account = self.accounts.status(owner)
        if not account['connected']:
            raise ValueError('verified_owner_buyer_account_required')
        if not self.injected and (goal['is_simulated'] or record.get('is_simulated')):
            raise ValueError('real_listing_and_investigation_required')
        fingerprint = digest([(detail['candidate'].get('negotiation') or {}).get('scope'), payload['task_id']]) if negotiating else record['input_fingerprint']
        identity = 'gmo_' + digest([goal_id, candidate_id, payload['task_id'], fingerprint])[:32]
        with self.repo.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); db.lock('purchase-goal', goal_id)
            current = self.repo.get(owner, goal_id, db)
            old = db.execute('SELECT status,payload FROM purchase_goal_outbox WHERE id=? AND owner_id=?', (identity, owner)).fetchone()
            if old:
                saved = json.loads(old[1])
                if saved['text'] != payload['text'] or saved['source'] != source:
                    raise Conflict('approved_message_content_changed')
                if old[0] != 'SENT':
                    raise Conflict('prior_send_outcome_unknown_do_not_resend')
                return self.list(owner, goal_id, candidate_id)
            if (current['lifecycle'] != 'OPEN' or current['revision'] != payload['expected_revision']
                    or not negotiating and current['requirements_revision'] != record.get('purchase_goal_requirements_revision')):
                raise Conflict('review_current_goal_before_sending')
            if current.get('deadline_at') and datetime.fromisoformat(current['deadline_at'].replace('Z', '+00:00')).timestamp() <= time.time():
                raise Conflict('purchase_goal_deadline_reached')
            row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=? AND goal_id=?', (candidate_id, goal_id)).fetchone()
            candidate = json.loads(row[0])
            if candidate.get('status')=='UNAVAILABLE' or (candidate.get('snapshot') or {}).get('item',{}).get('unavailable_reason'):
                raise Conflict('listing_unavailable_no_further_messages')
            if policy_block(current, candidate):
                raise Conflict('restore_rejected_option_before_sending')
            if blocks_message(current, candidate, payload['text']):
                raise Conflict('price_discussion_closed_no_further_offers')
            from .goal_negotiation import PRICE_REQUEST
            if not negotiating and PRICE_REQUEST.search(payload['text']):
                raise Conflict('price_proposals_require_bounded_negotiation')
            if negotiating:
                latest = record
                task = draft(candidate.get('negotiation') or {}) if current_negotiation(current, candidate) else None
                if not task or task['task_id'] != payload['task_id'] or task['text'] != payload['text']:
                    raise Conflict('review_current_exact_message')
            else:
                db.lock('research-case', candidate['case_id'])
                latest = self.service.cases.get(candidate['case_id'])
                task = next((t for t in latest['pending_tasks'] if t['task_id'] == payload['task_id'] and t['kind'] == 'seller_contact' and t['status'] == 'PENDING'), None)
                if candidate.get('result_invalidated') or candidate.get('evidence_pending') or latest['input_fingerprint'] != record['input_fingerprint'] or not task or task['text'] != payload['text']:
                    raise Conflict('review_current_exact_message')
                from .investigation_questions import deliveries, pending_check_ids
                waiting = set().union(*(pending_check_ids(d) for d in deliveries(db, latest)))
                if task['check_ids'] and set(task['check_ids']) <= waiting:
                    raise Conflict('already_awaiting_same_evidence')
            if db.execute("SELECT 1 FROM purchase_goal_outbox WHERE owner_id=? AND goal_id=? AND candidate_id=? AND status IN ('DISPATCHING','UNKNOWN')", (owner, goal_id, candidate_id)).fetchone():
                raise Conflict('prior_send_outcome_unknown_do_not_resend')
            saved = {'candidate_id': candidate_id, 'source': source, 'buyer': account['buyer'], 'account_version': account['version'],
                'text': payload['text'], 'task_id': payload['task_id'], 'kind': task['kind'], 'case_id': candidate.get('case_id'),
                'case_revision': latest.get('revision'), 'input_fingerprint': fingerprint, 'listing_scope': scope(current, candidate),
                'requirements_revision': current['requirements_revision'], 'authorized_at': now(), 'event_id': payload['event_id']}
            from .investigation_questions import question_signature, evidence_wait_signature
            saved['memory_signature'] = None if negotiating else question_signature(latest, 'seller_contact', task['check_ids'])
            saved['evidence_wait_signature'] = None if negotiating else evidence_wait_signature(latest, task['check_ids'])
            saved['check_ids'] = task['check_ids']
            db.execute('INSERT INTO purchase_goal_outbox VALUES(?,?,?,?,?,?)', (identity, owner, goal_id, candidate_id, 'DISPATCHING', json.dumps(saved)))
        try:
            if self.accounts.status(owner)['version'] != account['version']:
                raise Conflict('owner_account_changed_before_send')
            receipt = self.client_factory(owner).send(source, {'text': saved['text']}, identity)
            if not isinstance(receipt.get('messageId'), str) or receipt.get('messageBody') != saved['text']:
                raise ValueError('send_receipt_mismatch')
        except Exception as error:
            with self.repo.store.connect() as db:
                db.execute("UPDATE purchase_goal_outbox SET status='UNKNOWN',payload=? WHERE id=?", (json.dumps({**saved, 'error_type': type(error).__name__}), identity))
            raise Conflict('send_outcome_unknown_do_not_resend') from None
        with self.repo.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); db.lock('purchase-goal', goal_id)
            db.execute("UPDATE purchase_goal_outbox SET status='SENT',payload=? WHERE id=?", (json.dumps({**saved, 'receipt': receipt}), identity))
            if negotiating:
                row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=? AND goal_id=?', (candidate_id, goal_id)).fetchone()
                candidate = json.loads(row[0])
                value = candidate.get('negotiation') or {}
                if value.get('status') == 'DRAFT_READY' and value.get('task_id') == payload['task_id']:
                    value.update(status='AWAITING_REPLY', sent_count=value['sent_count'] + 1, last_sent_at=now())
                    candidate['version'] += 1
                    db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate_id))
        return self.list(owner, goal_id, candidate_id)

    def poll(self, owner, goal_id, candidate_id):
        if not self.enabled():
            raise ValueError('seller_connector_disabled')
        candidate=self.repo.candidate(owner,goal_id,candidate_id)
        if candidate.get('status')=='UNAVAILABLE' or (candidate.get('snapshot') or {}).get('item',{}).get('unavailable_reason'):
            raise Conflict('listing_unavailable_no_further_messages')
        messages = self.list(owner, goal_id, candidate_id)
        client = self.client_factory(owner)
        if hasattr(client, 'request'):
            request = client.request
            reads = 0
            def bounded_request(*args, **kwargs):
                nonlocal reads
                if reads >= 4:
                    raise ValueError('reply_read_step_limit')
                reads += 1
                return request(*args, **kwargs)
            client.request = bounded_request
        for sent in messages['outgoing']:
            if sent['status'] != 'SENT':
                continue
            source = sent['source']
            for conversation in client.conversations(source):
                if conversation.get('referenceId') != source['listing_id'] or conversation.get('conversationType') != 'FROM_MEMBERS':
                    continue
                conversation_id = conversation['conversationId']
                replies = client.messages(conversation_id)
                if not any(r.get('messageId') == sent['receipt']['messageId'] and r.get('messageBody') == sent['text'] and r.get('senderUsername') == sent['buyer'] for r in replies):
                    continue
                for reply in replies:
                    if reply.get('senderUsername') == sent['buyer']:
                        continue
                    self.receive(owner, goal_id, candidate_id, sent, conversation_id, reply)
        return self.list(owner, goal_id, candidate_id)

    def poll_due(self):
        if not self.enabled():
            return {'conversations_polled': 0}
        with self.repo.store.connect() as db:
            rows = db.execute("SELECT o.id,o.owner_id,o.goal_id,o.candidate_id,o.payload FROM purchase_goal_outbox o JOIN purchase_goals g ON g.id=o.goal_id WHERE o.status='SENT' AND g.status='OPEN' ORDER BY o.rowid").fetchall()
        count, selected = 0, set()
        for identity, owner, goal_id, candidate_id, raw in rows:
            candidate=self.repo.candidate(owner,goal_id,candidate_id)
            if candidate.get('status')=='UNAVAILABLE' or (candidate.get('snapshot') or {}).get('item',{}).get('unavailable_reason'):
                continue
            value = json.loads(raw)
            key = (owner, goal_id, candidate_id)
            if key in selected or value.get('next_poll', 0) > time.time() or count >= 3:
                continue
            selected.add(key)
            with self.repo.store.connect() as db:
                db.execute('BEGIN IMMEDIATE'); db.lock('goal-message-poll', identity)
                current = json.loads(db.execute('SELECT payload FROM purchase_goal_outbox WHERE id=?', (identity,)).fetchone()[0])
                if current.get('next_poll', 0) > time.time():
                    continue
                current['next_poll'] = time.time() + 300
                db.execute('UPDATE purchase_goal_outbox SET payload=? WHERE id=?', (json.dumps(current), identity))
            try:
                self.poll(owner, goal_id, candidate_id)
            except Exception as error:
                from .observability import emit
                emit('goal.reply_poll_failed', goal_id=goal_id, exception_type=type(error).__name__)
            count += 1
        return {'conversations_polled': count}

    def receive(self, owner, goal_id, candidate_id, sent, conversation_id, reply):
        source = sent['source']
        if reply.get('senderUsername') != source['seller'] or reply.get('recipientUsername') != sent['buyer']:
            raise ValueError('reply_party_mismatch')
        text = reply.get('messageBody') or ''
        media = reply.get('messageMedia') or []
        if (not isinstance(reply.get('messageId'), str) or not reply['messageId'] or not isinstance(text, str)
                or len(text) > 10000 or not isinstance(media, list) or len(media) > 5 or not text.strip() and not media):
            raise ValueError('reply_identity_or_text_invalid')
        identity = 'gmi_' + digest([owner, reply['messageId']])[:32]
        checksum = digest(reply)
        with self.repo.store.connect() as db:
            old = db.execute('SELECT goal_id,status,payload FROM purchase_goal_inbox WHERE id=? AND owner_id=?', (identity, owner)).fetchone()
            if old and old[1] == 'APPLIED':
                saved = json.loads(old[2])
                if old[0] != goal_id or saved['candidate_id'] != candidate_id or saved['sha256'] != checksum:
                    raise Conflict('reply_identity_changed')
                return
        try:
            created = datetime.fromisoformat(reply['createdDate'].replace('Z', '+00:00'))
            authorized = datetime.fromisoformat(sent['authorized_at'])
            if created.utcoffset() is None or created < authorized or created.timestamp() > datetime.now(timezone.utc).timestamp() + 300:
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            raise ValueError('reply_timestamp_invalid') from None
        with self.repo.store.connect() as db:
            row = db.execute('SELECT goal_id,status,payload FROM purchase_goal_inbox WHERE id=? AND owner_id=?', (identity, owner)).fetchone()
            if row:
                saved = json.loads(row[2])
                if row[0] != goal_id or saved['candidate_id'] != candidate_id or saved['sha256'] != checksum:
                    raise Conflict('reply_identity_changed')
                if row[1] == 'APPLIED':
                    return
            else:
                saved = {'candidate_id': candidate_id, 'sha256': checksum, 'conversation_id': conversation_id, 'reply': reply, 'outbox_id': sent['id']}
                db.execute('INSERT INTO purchase_goal_inbox VALUES(?,?,?,?,?)', (identity, owner, goal_id, 'RECEIVED', json.dumps(saved)))
        goal = self.repo.get(owner, goal_id)
        with self.repo.store.connect() as db:
            if db.execute('SELECT 1 FROM purchase_goal_events WHERE goal_id=? AND event_id=?', (goal_id, identity)).fetchone():
                db.execute("UPDATE purchase_goal_inbox SET status='APPLIED' WHERE id=?", (identity,))
                return
        detail = self.service.detail(owner, goal_id, candidate_id)
        record = detail['investigation']
        from .goal_review import policy_block
        from .goal_negotiation import scope
        scope_changed = sent.get('listing_scope') != scope(goal, detail['candidate']) if sent.get('listing_scope') else not record or record['input_fingerprint'] != sent['input_fingerprint']
        if (goal['lifecycle'] != 'OPEN' or policy_block(goal, detail['candidate']) or goal['requirements_revision'] != sent['requirements_revision']
                or scope_changed or sent.get('case_id') and sent['case_id'] != detail['candidate'].get('case_id')):
            with self.repo.store.connect() as db:
                db.execute("UPDATE purchase_goal_inbox SET status='REVIEW_REQUIRED' WHERE id=?", (identity,))
            return
        evidence = [{'evidence_id': identity, 'attribute': 'seller_reply', 'value': None, 'text': text,
            'kind': 'seller_statement', 'subject': detail['candidate']['item_id'], 'time': 'current', 'certainty': 'asserted'}] if text.strip() else []
        processed = {'images': [], 'evidence': []}
        if media:
            client = self.client_factory(owner)
            try:
                entries = client.images(reply) if hasattr(client, 'images') else []
                processed = self.media.process(owner, goal_id, candidate_id, detail['candidate']['item_id'], reply['messageId'], entries, text=text)
                if processed.get('errors'):
                    processed['error'] = ';'.join(processed['errors'])[:200]
                incomplete = bool(getattr(client, 'media_warnings', [])) or len(entries) < len(media)
            except ValueError as error:
                entries = []
                incomplete = True
                processed['error'] = type(error).__name__ + ':' + str(error).split(':')[0][:160]
            evidence.extend(processed['evidence'])
            if not entries or incomplete:
                evidence.append({'evidence_id': identity + '_media', 'attribute': 'image_review_required', 'value': None,
                    'text': 'Seller attachments require image review; no current-unit observation established.',
                    'kind': 'observation', 'subject': detail['candidate']['item_id'], 'time': 'unknown', 'certainty': 'uncertain'})
        payload = {'event_id': identity, 'expected_revision': goal['revision'], 'evidence': evidence}
        self.service.evidence(owner, goal_id, candidate_id, payload, signature={**payload, 'seller_message_time': created.isoformat()})
        with self.repo.store.connect() as db:
            saved['images'] = processed['images']
            saved['media_error'] = processed.get('error')
            saved['image_review_required'] = any(e['attribute'] == 'image_review_required' for e in evidence)
            db.execute("UPDATE purchase_goal_inbox SET status='APPLIED',payload=? WHERE id=?", (json.dumps(saved), identity))
