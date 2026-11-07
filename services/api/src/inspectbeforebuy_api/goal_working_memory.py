from collections import Counter
from datetime import datetime
import json

from contracts.goal_working_memory import GoalWorkingMemory

from .agent.tools import digest
from .tracking_store import now


def timestamp(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError):
        return None


class GoalWorkspace:
    def __init__(self, repo):
        self.repo, self.store = repo, repo.store

    def read(self, owner, identity, *, role='user', candidate_id=None, persist=False, clock=None):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('purchase-goal', identity)
            goal = self.repo.get(owner, identity, db)
            clock = db.clock() if clock is None else clock
            candidates = [json.loads(r[0]) for r in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=? ORDER BY rowid', (identity,))]
            for case_id in sorted({c['case_id'] for c in candidates if c.get('case_id')}):
                db.lock('research-case', case_id)
            if candidate_id and candidate_id not in {c['candidate_id'] for c in candidates}:
                raise KeyError('goal_candidate_not_found')
            rows = [self.candidate(db, goal, c, clock) for c in candidates]
            counts = dict(Counter(r['state'] for r in rows))
            if candidate_id:
                rows.sort(key=lambda r: r['candidate_id'] != candidate_id)
            changes = []
            for event_id, raw in db.execute('SELECT event_id,payload FROM purchase_goal_events WHERE goal_id=? ORDER BY rowid DESC', (identity,)):
                event = json.loads(raw)
                body = event.get('body', {})
                if any(k in body for k in ('request', 'changes', 'priorities', 'action', 'limits')):
                    changes.append({'event_id': event_id, 'at': event.get('at'),
                        'request_excerpt': str(body.get('request', ''))[:400],
                        'action': body.get('action'), 'changed_fields': sorted(body)})
                if len(changes) == 8:
                    break
            requests = db.execute('SELECT COUNT(*) FROM purchase_goal_requests WHERE goal_id=?', (identity,)).fetchone()[0]
            deadline = timestamp(goal.get('deadline_at'))
            visits = [{'candidate_id': r[0], 'kind': r[1], 'at': json.loads(r[2])['at']} for r in db.execute(
                "SELECT candidate_id,kind,payload FROM purchase_goal_navigation_events WHERE owner_id=? AND goal_id=? AND kind IN ('OUTBOUND_CLICK','OUTBOUND_REPEAT') ORDER BY rowid DESC LIMIT 5", (owner, identity))]
            steps = []
            if goal['lifecycle'] == 'OPEN' and (deadline is None or deadline > clock):
                for row in rows:
                    action = ('compare_reviewed_option' if row['state'] == 'RECOMMENDABLE' else 'reconcile_unknown_send' if row['unknown_send'] else 'refresh_listing' if row['state'] == 'NEEDS_REFRESH' else 'reassess_current_requirements' if row['state'] == 'REQUIRES_REASSESSMENT'
                        else 'wait_for_reply' if row['awaiting_reply']
                        else 'investigate_missing_evidence' if row['state'] == 'NEEDS_EVIDENCE' else None)
                    if action:
                        steps.append({'candidate_id': row['candidate_id'], 'action': action})
            data = {'context_id': '', 'goal_id': identity, 'goal_revision': goal['revision'],
                'requirements_revision': goal['requirements_revision'], 'strategy_revision': goal.get('strategy_revision', 1),
                'role': role, 'focus_candidate_id': candidate_id, 'lifecycle': goal['lifecycle'], 'request': goal['request'],
                'requirements': (goal.get('intent') or {}).get('requirements', goal['requirements']),
                'deadline_at': goal.get('deadline_at'), 'deadline_reached': deadline is not None and deadline <= clock,
                'value_priorities': goal.get('value_priorities', []),
                'strategy': {'current_queries': (goal.get('plan') or {}).get('queries', []),
                    'previous_queries': (goal.get('previous_plan') or {}).get('queries', []),
                    'reason': goal.get('strategy_reason'), 'history': goal.get('strategy_history', [])[-2:],
                    'searches': [{'query': str(r.get('query', ''))[:300], 'source_sha256': r.get('sha256'),
                        'fetched_at': r.get('fetched_at'), 'result_count': len(r.get('items', []))} for r in goal.get('search_receipts', [])[-12:]]},
                'candidates': rows, 'candidate_counts': counts, 'next_steps': steps, 'recent_user_changes': changes,
                'review_rules': goal.get('review_rules', []), 'review_notes': goal.get('review_notes', []),
                'marketplace_activity': {'recent_redirects': visits, 'purchase_outcome': 'UNKNOWN', 'is_device_evidence': False},
                'candidate_feedback': [{'candidate_id': c['candidate_id'], **c['user_feedback']} for c in candidates if c.get('user_feedback')],
                'allowances': {'limits': goal['limits'], 'model_requests_used': requests,
                    'search_requests_used': goal['search_count'], 'detail_requests_used': goal['detail_count'],
                    'investigations_used': sum(bool(c.get('admitted') or c.get('case_id')) for c in candidates)},
                'retention': {'candidates_total': len(candidates), 'candidates_included': len(rows),
                    'question_excerpts_per_candidate': 3, 'blockers_per_candidate': 6,
                    'raw_records_retained': True, 'summary_is_not_evidence': True}}
            data['context_id'] = 'gwm_' + digest(data)
            memory = GoalWorkingMemory.model_validate(data).model_dump()
            if persist:
                db.execute('INSERT INTO purchase_goal_contexts VALUES(?,?,?,?,?) ON CONFLICT(id) DO NOTHING',
                    (memory['context_id'], owner, identity, now(), json.dumps(memory)))
            return memory

    def candidate(self, db, goal, candidate, clock):
        record = {}
        if candidate.get('case_id'):
            found = db.execute('SELECT payload FROM research_cases WHERE id=?', (candidate['case_id'],)).fetchone()
            if not found:
                raise ValueError('goal_working_memory_case_missing')
            if found:
                record = self.store.artifacts.unpack(json.loads(found[0]))
                if (record.get('purchase_goal_owner') != goal['owner_id'] or record.get('purchase_goal_id') != goal['goal_id']
                        or record['product']['subject'] != candidate['item_id']):
                    raise ValueError('goal_working_memory_case_scope_mismatch')
        result = candidate.get('result') or {}
        current = (candidate['requirements_revision'] == goal['requirements_revision'] and not candidate.get('result_invalidated')
            and not candidate.get('evidence_pending') and candidate.get('result_fresh')
            and (not record or record['revision'] == candidate.get('case_revision')
                and record.get('purchase_goal_snapshot') == digest(candidate['snapshot']['item'])))
        fetched = timestamp((candidate.get('snapshot') or {}).get('fetched_at'))
        listing_current = fetched is not None and 0 <= clock - fetched <= 3600
        reviewed = bool(current and result.get('coverage_reviewed'))
        stale = candidate['requirements_revision'] != goal['requirements_revision'] or candidate.get('evidence_pending') or bool(record and (
            record.get('purchase_goal_requirements_revision') != goal['requirements_revision'] or record['revision'] != candidate.get('case_revision')))
        state = ('CLOSED' if goal['lifecycle'] != 'OPEN' else 'UNAVAILABLE' if candidate['status'] in ('UNAVAILABLE', 'OUT_OF_SCOPE') or (candidate.get('snapshot') or {}).get('item',{}).get('unavailable_reason') else 'REQUIRES_REASSESSMENT' if stale
            else 'REJECTED' if candidate['status'] == 'REJECTED' or reviewed and result.get('suitability') == 'UNSUITABLE'
            else 'NEEDS_REFRESH' if reviewed and result.get('suitability') == 'SUITABLE' and not listing_current
            else 'RECOMMENDABLE' if reviewed and result.get('suitability') == 'SUITABLE' and goal['budget_scope'] == 'before_tax'
            else 'REVIEW_CHECKOUT' if reviewed and result.get('suitability') == 'SUITABLE'
            else 'NEEDS_EVIDENCE' if record else 'UNINVESTIGATED')
        if state == 'REVIEW_CHECKOUT':
            from .purchase_goal_worker import GoalWorker
            state = 'RECOMMENDABLE' if GoalWorker.eligible(goal, candidate) else 'NEEDS_EVIDENCE'
        from .goal_review import exclusion, policy_block, signals
        if goal['lifecycle'] == 'OPEN' and (policy_block(goal, candidate) or candidate['status'] == 'REJECTED'
                and candidate['requirements_revision'] == goal['requirements_revision'] and exclusion(goal, candidate)):
            state = 'REJECTED'
        tasks = [*record.get('task_history', []), *record.get('pending_tasks', [])]
        from .investigation_questions import deliveries
        outgoing = deliveries(db, record)
        questions = [{'task_id': t['task_id'], 'kind': t['kind'], 'status': t.get('prior_status', t['status']),
            'historical': t not in record.get('pending_tasks', []), 'text_excerpt': t.get('text', '')[:180],
            'source_case_id': candidate.get('case_id')} for t in tasks[-3:]]
        findings = (record.get('result') or {}).get('findings', [])
        blockers = [{'attribute': c['attribute'], 'status': c.get('requirement_status', 'UNKNOWN'),
            'requirement_id': c.get('requirement_id'), 'evidence_ids': c.get('evidence_ids', [])[:3]}
            for c in findings if c.get('requirement_status') != 'MET']
        from .goal_exceptions import active
        return {'candidate_id': candidate['candidate_id'], 'subject': candidate['item_id'], 'case_id': candidate.get('case_id'),
            'accepted_listing_exceptions':active(goal,candidate),
            'title_excerpt': candidate['title'][:120], 'state': state, 'record_status': candidate['status'],
            'requirements_revision': candidate['requirements_revision'], 'case_revision': record.get('revision'),
            'snapshot_sha256': (candidate.get('snapshot') or {}).get('sha256'), 'listing_fetched_at': (candidate.get('snapshot') or {}).get('fetched_at'),
            'listing_current': listing_current, 'current_review': reviewed, 'historical_outcome': result.get('suitability'),
            'reason_excerpt': str(candidate.get('exclusion_reason') or result.get('reason') or '')[:200],
            'blockers': blockers[:6], 'blockers_total': len(blockers), 'questions': questions, 'questions_total': len(tasks),
            'awaiting_reply': self.awaiting(record, tasks) or any(r['status'] == 'SENT' and not r['replied'] and r['awaiting_current'] for r in outgoing),
            'communications': outgoing[-3:], 'communications_total': len(outgoing),
            'unknown_send': any(r['status'] in ('DISPATCHING', 'UNKNOWN') for r in outgoing),
            'disclosed_limitations': signals(candidate),
            'device_evidence': False}

    def awaiting(self, record, tasks):
        from .investigation_questions import unchanged_wait
        return any(t in record.get('pending_tasks', []) and t['status'] == 'AWAITING_REPLY' or unchanged_wait(record, t) for t in tasks)

    def snapshot(self, owner, identity, context_id):
        self.repo.get(owner, identity)
        with self.store.connect() as db:
            row = db.execute('SELECT payload FROM purchase_goal_contexts WHERE id=? AND owner_id=? AND goal_id=?', (context_id, owner, identity)).fetchone()
        if not row:
            raise KeyError('goal_working_memory_snapshot_not_found')
        return {'historical_snapshot': True, 'memory': json.loads(row[0])}
