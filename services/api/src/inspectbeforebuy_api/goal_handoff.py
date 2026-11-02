import hashlib
import json
import re
import secrets
import time
from uuid import uuid4

from .agent.tools import digest
from .ebay import parse_listing_url
from .observability import emit, correlation
from .tracking_store import now
from .tracking_store import Conflict


def listing_target(goal, candidate):
    mode = candidate.get('source_mode', 'synthetic' if goal.get('is_simulated') else 'live_marketplace')
    if mode == 'demo_replay':
        if not goal.get('is_simulated') or not goal.get('demo_scenario'):
            return None
    elif mode not in ('live_marketplace', 'captured_marketplace'):
        return None
    identity = re.fullmatch(r'v1\|(\d{9,15})\|(0|\d{9,15})', candidate.get('item_id', ''))
    if not identity:
        return None
    snapshot = candidate.get('snapshot') or {}
    choices = [snapshot.get('raw', {}).get('itemWebUrl'), candidate.get('url'), candidate.get('summary', {}).get('itemWebUrl')]
    for value in choices:
        if not isinstance(value, str):
            continue
        try:
            item, variant, canonical = parse_listing_url(value)
        except ValueError:
            continue
        expected = None if identity[2] == '0' else identity[2]
        if item != identity[1] or variant and variant != expected:
            continue
        return 'https://www.ebay.com/itm/' + item + ('?var=' + expected if expected else '')
    return None


class GoalHandoffs:
    def __init__(self, service, *, clock=None):
        self.service, self.repo = service, service.repo
        self.clock = clock or time.time

    def snapshot(self, db, goal, candidate):
        record = {}
        if candidate.get('case_id'):
            db.lock('research-case', candidate['case_id'])
            record = self.service.cases.get(candidate['case_id'])
            if record.get('purchase_goal_owner') != goal['owner_id'] or record.get('purchase_goal_id') != goal['goal_id'] or record['product']['subject'] != candidate['item_id']:
                raise KeyError('goal_candidate_not_found')
        item = (candidate.get('snapshot') or {}).get('item') or {}
        return {'requirements_revision': goal['requirements_revision'], 'budget_scope': goal['budget_scope'],
            'is_simulated': goal.get('is_simulated', False), 'demo_scenario': goal.get('demo_scenario'),
            'requirements': (goal.get('intent') or {}).get('requirements', goal['requirements']),
            'item_id': candidate['item_id'], 'title': candidate['title'], 'seller': item.get('seller'),
            'source_mode': candidate.get('source_mode', 'live_marketplace'),
            'source_origin': (candidate.get('snapshot') or {}).get('origin'),
            'listing_snapshot_sha256': (candidate.get('snapshot') or {}).get('sha256'),
            'listing_fetched_at': (candidate.get('snapshot') or {}).get('fetched_at'),
            'listing_facts': item.get('listing_facts', {}), 'candidate_version': candidate['version'],
            'case_id': candidate.get('case_id'), 'case_revision': record.get('revision'), 'input_fingerprint': record.get('input_fingerprint'),
            'review_snapshot_id': (record.get('result') or {}).get('review_snapshot_id'),
            'recommended_at_preparation': self.service.worker.eligible(goal, candidate) and candidate['candidate_id'] in goal['recommendations'],
            'findings': (record.get('result') or {}).get('findings', []), 'evidence': record.get('evidence', []),
            'result_fresh': record.get('result_fresh', False), 'user_feedback': candidate.get('user_feedback'),
            'purchase_outcome': 'UNKNOWN'}

    def event(self, db, handoff, kind, **details):
        identity = 'gn_' + uuid4().hex
        value = {'handoff_id': handoff['id'], 'at': now(), 'request': correlation(), **details}
        db.execute('INSERT INTO purchase_goal_navigation_events VALUES(?,?,?,?,?,?)',
            (identity, handoff['owner_id'], handoff['goal_id'], handoff['candidate_id'], kind, json.dumps(value)))
        emit('goal.marketplace_navigation', goal_id=handoff['goal_id'], candidate_id=handoff['candidate_id'],
            handoff_id=handoff['id'], status=kind)

    def prepare(self, owner, identity, candidate_id, expected=None):
        token = secrets.token_urlsafe(32)
        key = hashlib.sha256(token.encode()).hexdigest()
        with self.repo.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); db.lock('purchase-goal', identity)
            goal = self.repo.get(owner, identity, db)
            row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=? AND goal_id=?', (candidate_id, identity)).fetchone()
            if not row:
                raise KeyError('goal_candidate_not_found')
            candidate = json.loads(row[0])
            target = listing_target(goal, candidate)
            if not target:
                raise ValueError('verified_marketplace_listing_link_required')
            context = self.snapshot(db, goal, candidate)
            if expected and any(expected[k] != context[k] for k in ('requirements_revision', 'candidate_version', 'case_revision', 'listing_snapshot_sha256')):
                raise Conflict('listing_evidence_changed_refresh_the_board')
            context['display_binding_verified'] = bool(expected)
            handoff = {'id': key, 'owner_id': owner, 'goal_id': identity, 'candidate_id': candidate_id,
                'target': target, 'prepared_at': now(), 'expires_at': self.clock() + 900,
                'context': context, 'context_sha256': digest(context), 'redirect_requests': 0}
            db.execute('INSERT INTO purchase_goal_handoffs VALUES(?,?,?,?,?,?)',
                (key, owner, identity, candidate_id, 'PREPARED', json.dumps(handoff)))
            self.event(db, handoff, 'LINK_PREPARED', context_sha256=handoff['context_sha256'])
        return {'redirect_path': '/outbound?token=' + token, 'expires_at': handoff['expires_at'], 'target': target,
            'handoff_id': key, 'context_sha256': handoff['context_sha256'], 'purchase_outcome': 'UNKNOWN'}

    def open(self, token, *, method='GET', prefetch=False, browser_navigation=False):
        if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
            return 404, None
        key = hashlib.sha256(token.encode()).hexdigest()
        with self.repo.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); db.lock('marketplace-handoff', key)
            row = db.execute('SELECT status,payload FROM purchase_goal_handoffs WHERE id=?', (key,)).fetchone()
            if not row:
                return 404, None
            handoff = json.loads(row[1])
            if handoff['expires_at'] <= self.clock():
                if method != 'HEAD':
                    self.event(db, handoff, 'LINK_EXPIRED')
                return 410, None
            if prefetch:
                return 204, None
            db.lock('purchase-goal', handoff['goal_id'])
            goal = self.repo.get(handoff['owner_id'], handoff['goal_id'], db)
            found = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=? AND goal_id=?', (handoff['candidate_id'], handoff['goal_id'])).fetchone()
            if not found:
                return 404, None
            candidate = json.loads(found[0])
            if listing_target(goal, candidate) != handoff['target']:
                if method != 'HEAD':
                    self.event(db, handoff, 'LINK_TARGET_CHANGED')
                return 409, None
            if method == 'HEAD':
                return 302, handoff['target']
            handoff['redirect_requests'] += 1
            stale = (goal['requirements_revision'] != handoff['context']['requirements_revision']
                or candidate['version'] != handoff['context']['candidate_version']
                or (candidate.get('snapshot') or {}).get('sha256') != handoff['context']['listing_snapshot_sha256']
                or candidate.get('case_revision') != handoff['context'].get('case_revision'))
            self.event(db, handoff, 'OUTBOUND_CLICK' if row[0] != 'OPENED' else 'OUTBOUND_REPEAT',
                browser_navigation=browser_navigation, decision_changed_since_preparation=stale,
                current_requirements_revision=goal['requirements_revision'], current_candidate_status=candidate['status'],
                context_sha256=handoff['context_sha256'], purchase_outcome='UNKNOWN')
            db.execute('UPDATE purchase_goal_handoffs SET status=?,payload=? WHERE id=?', ('OPENED', json.dumps(handoff), key))
        return 302, handoff['target']

    def history(self, owner, identity, *, before=None, limit=50):
        self.repo.get(owner, identity)
        limit = max(1, min(100, limit))
        with self.repo.store.connect() as db:
            params, clause = [owner, identity], ''
            if before:
                anchor = db.execute('SELECT rowid FROM purchase_goal_navigation_events WHERE id=? AND owner_id=? AND goal_id=?', (before, owner, identity)).fetchone()
                if not anchor:
                    raise KeyError('navigation_cursor_not_found')
                clause = ' AND rowid<?'; params.append(anchor[0])
            rows = db.execute('SELECT id,candidate_id,kind,payload FROM purchase_goal_navigation_events WHERE owner_id=? AND goal_id=?' + clause + ' ORDER BY rowid DESC LIMIT ?', (*params, limit + 1)).fetchall()
            events = [{'event_id': r[0], 'candidate_id': r[1], 'kind': r[2], **json.loads(r[3])} for r in rows[:limit]]
            handoffs = db.execute('SELECT id,status,payload FROM purchase_goal_handoffs WHERE owner_id=? AND goal_id=? ORDER BY rowid DESC', (owner, identity)).fetchall()
        return {'events': events, 'next_cursor': events[-1]['event_id'] if len(rows) > limit else None,
            'prepared_links': len(handoffs), 'opened_links': sum(r[1] == 'OPENED' for r in handoffs),
            'redirect_requests': sum(json.loads(r[2])['redirect_requests'] for r in handoffs), 'purchase_outcome': 'UNKNOWN'}

    def receipt(self, owner, identity, handoff_id):
        self.repo.get(owner, identity)
        with self.repo.store.connect() as db:
            row = db.execute('SELECT payload FROM purchase_goal_handoffs WHERE id=? AND owner_id=? AND goal_id=?', (handoff_id, owner, identity)).fetchone()
        if not row:
            raise KeyError('handoff_not_found')
        return json.loads(row[0])
