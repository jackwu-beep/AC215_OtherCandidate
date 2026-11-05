from datetime import datetime, timezone
import json
import re
import time

from contracts.goal_memory import ForgetGoalExperience, GoalExperienceInput

from .agent.tools import digest
from .tracking_store import Conflict


TOPICS = {'price': r'price|budget|usd|shipping|tax|价格|预算|运费|税',
    'storage': r'storage|\bgb\b|容量|存储', 'battery': r'battery|电池',
    'condition': r'condition|used|screen|damage|成色|二手|屏幕|损坏',
    'portability': r'portable|lightweight|weight|travel|轻便|重量|旅行',
    'compatibility': r'compatib|mount|lens|兼容|卡口|镜头', 'seller': r'seller|reply|卖家|回复'}


def person(goal):
    return 'self' if goal['beneficiary'] == 'self' else 'other:' + (goal.get('beneficiary_id') or '')


def goal_topics(goal):
    text = goal['request'] + ' ' + ' '.join(r['attribute'] for r in (goal.get('intent') or {}).get('requirements', goal.get('requirements', [])))
    return {name for name, pattern in TOPICS.items() if re.search(pattern, text, re.I)}


class GoalMemory:
    def __init__(self, repo, *, clock=None):
        self.repo, self.store = repo, repo.store
        self.clock = clock or time.time

    def list(self, owner):
        with self.store.connect() as db:
            return [{'experience_id': identity, 'revision': version, 'status': status, **json.loads(payload)}
                for identity, version, status, payload in db.execute('SELECT id,version,status,payload FROM purchase_goal_experiences WHERE owner_id=? ORDER BY rowid DESC', (owner,))]

    def reusable(self, row, goal):
        return (goal['category'] != 'unknown' and row['status'] == 'ACTIVE' and row['expires_at'] > self.clock() and row['category'] == goal['category']
            and row['person'] == person(goal) and row['source_goal_id'] != goal['goal_id']
            and bool(goal['beneficiary'] == 'self' or goal.get('beneficiary_id'))
            and bool('general' in row['topics'] or goal_topics(goal) & set(row['topics'])))

    def context(self, owner, goal, *, db=None):
        if db is None:
            with self.store.connect() as connection:
                return self.context(owner, goal, db=connection)
        rows = [{'experience_id': i, 'revision': v, 'status': s, **json.loads(p)} for i, v, s, p in
            db.execute('SELECT id,version,status,payload FROM purchase_goal_experiences WHERE owner_id=?', (owner,))]
        selected = [r for r in rows if self.reusable(r, goal)]
        topics = goal_topics(goal)
        selected.sort(key=lambda r: (-len(topics & set(r['topics'])), -r['updated_at'], r['experience_id']))
        return [self.reference(r) for r in selected[:3]]

    def reference(self, row):
        return {'experience_id': row['experience_id'], 'revision': row['revision'], 'source_goal_id': row['source_goal_id'],
            'outcome': row['outcome'], 'topics': row['topics'], 'lesson_excerpt': row['lesson'][:240],
            'excerpt_truncated': len(row['lesson']) > 240, 'source_kind': 'user_reported_experience',
            'source_id': 'experience:' + row['experience_id'] + ':' + str(row['revision']), 'device_evidence': False}

    def validate_context(self, owner, goal, references, *, db=None):
        if db is None:
            with self.store.connect() as connection:
                return self.validate_context(owner, goal, references, db=connection)
        valid = []
        for reference in references[:3]:
            row = db.execute('SELECT version,status,payload FROM purchase_goal_experiences WHERE id=? AND owner_id=?', (reference['experience_id'], owner)).fetchone()
            if not row or row[0] != reference['revision']:
                continue
            current = {'experience_id': reference['experience_id'], 'revision': row[0], 'status': row[1], **json.loads(row[2])}
            if self.reusable(current, goal):
                valid.append(self.reference(current))
        return valid

    def record(self, owner, goal_id, payload):
        data = GoalExperienceInput.model_validate(payload).model_dump()
        identity = 'ge_' + digest([owner, goal_id])[:32]
        def apply(db, goal):
            db.lock('goal-experience', identity)
            if goal['lifecycle'] not in ('PURCHASED', 'CANCELLED', 'EXPIRED'):
                raise ValueError('experience_requires_closed_goal_and_user_feedback')
            if (data['outcome'] in ('satisfied', 'problem', 'returned')) != (goal['lifecycle'] == 'PURCHASED'):
                raise ValueError('experience_outcome_does_not_match_recorded_purchase')
            if data['reuse_for_future'] and goal['category'] == 'unknown':
                raise ValueError('confirm_purchase_category_before_reusing_experience')
            if data['reuse_for_future'] and goal['beneficiary'] == 'other' and not goal.get('beneficiary_id'):
                raise ValueError('name_purchase_beneficiary_before_reusing_experience')
            row = db.execute('SELECT version FROM purchase_goal_experiences WHERE id=? AND owner_id=?', (identity, owner)).fetchone()
            version = row[0] if row else 0
            if version != data['expected_memory_revision']:
                raise Conflict('purchase_experience_changed')
            timestamp = self.clock()
            value = {'source_goal_id': goal_id, 'category': goal['category'], 'person': person(goal), 'outcome': data['outcome'],
                'lesson': data['lesson'].strip(), 'topics': sorted(set(data['topics'])), 'source_kind': 'user_reported_experience',
                'source_event_id': data['event_id'], 'confirmed_at': datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
                'updated_at': timestamp, 'expires_at': timestamp + data['expires_in_days'] * 86400}
            if len(value['lesson']) < 3:
                raise ValueError('experience_lesson_required')
            status = 'ACTIVE' if data['reuse_for_future'] else 'HISTORY_ONLY'
            db.execute('INSERT INTO purchase_goal_experiences VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET version=excluded.version,status=excluded.status,payload=excluded.payload',
                (identity, owner, goal_id, version + 1, status, json.dumps(value)))
            goal['experience_id'] = identity
        self.repo.mutate(owner, goal_id, data['event_id'], data['expected_revision'], data, apply)
        return next(r for r in self.list(owner) if r['experience_id'] == identity)

    def forget(self, owner, identity, payload):
        data = ForgetGoalExperience.model_validate(payload).model_dump()
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); db.lock('goal-experience', identity)
            row = db.execute('SELECT version FROM purchase_goal_experiences WHERE id=? AND owner_id=?', (identity, owner)).fetchone()
            if not row:
                raise KeyError('purchase_experience_not_found')
            signature = digest([identity, data])
            previous = db.execute('SELECT digest FROM purchase_goal_experience_events WHERE owner_id=? AND event_id=?', (owner, data['event_id'])).fetchone()
            if previous:
                if previous[0] != signature:
                    raise Conflict('experience_event_content_changed')
                return
            if row[0] != data['expected_revision']:
                raise Conflict('purchase_experience_changed')
            db.execute("UPDATE purchase_goal_experiences SET status='FORGOTTEN',version=version+1 WHERE id=? AND owner_id=?", (identity, owner))
            db.execute('INSERT INTO purchase_goal_experience_events VALUES(?,?,?,?)', (owner, data['event_id'], signature, json.dumps({'experience_id': identity})))
