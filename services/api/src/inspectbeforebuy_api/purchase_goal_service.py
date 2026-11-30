from datetime import datetime, timezone
import json
import time

from contracts.investigation import Evidence, validate_corrections

from .agent.tools import digest
from .purchase_goal_store import GoalRepository
from .purchase_goal_worker import GoalWorker
from .tracking_store import Conflict, now
from .observability import emit


class GoalService:
    def __init__(self, worker):
        self.worker, self.repo = worker, worker.repo
        from .investigation_store import InvestigationRepository
        self.cases = InvestigationRepository(self.repo.store)

    def view(self, owner, identity):
        goal = self.repo.get(owner, identity)
        from .goal_conditions import condition_labels,product_conditions,review_conditions
        goal['search_conditions']=product_conditions(goal.get('search_query'))
        goal['condition_warnings']=review_conditions(goal)
        goal['condition_labels']=condition_labels((goal.get('intent') or {}).get('requirements',goal['requirements']))
        from .goal_memory import GoalMemory
        goal['experience_context'] = GoalMemory(self.repo).validate_context(owner, goal, goal.get('experience_context', []))
        candidates = self.repo.candidates(owner, identity)
        case_ids = [c['case_id'] for c in candidates if c.get('case_id')]
        records = {}
        if case_ids:
            with self.repo.store.connect() as db:
                records = {r['case_id']: r for (payload,) in db.execute(
                    'SELECT payload FROM research_cases WHERE id IN (' + ','.join('?' for _ in case_ids) + ')', case_ids)
                    for r in [json.loads(payload)]}
        available=all(m.settings.configured for m in (self.worker.planner_model,self.worker.reviewer_model))
        if available:
            if goal.get('last_error')=='investigation_model_not_enabled':
                goal['last_error']=None
            for candidate in candidates:
                if candidate['status']=='ANALYSIS_PAUSED' and candidate.get('analysis_reason')=='model_not_enabled':
                    candidate['status']='DETAIL_READY'
                    candidate.pop('analysis_reason',None)
        from .goal_progress import progress
        goal['progress'] = progress(self.repo, goal, candidates)
        for candidate in candidates:
            record = records.get(candidate.get('case_id'))
            if record:
                if record.get('purchase_goal_id') != identity or record.get('purchase_goal_owner') != owner:
                    raise KeyError('goal_candidate_not_found')
                candidate['investigation_summary'] = {'revision': record['revision'], 'product': {'subject': record['product']['subject']},
                    'evidence': [{k: e[k] for k in ('evidence_id','attribute','value','subject','time','certainty','kind','supersedes') if k in e}
                        for e in record['evidence']],
                    'pending_tasks': [{k: t[k] for k in ('kind','status','check_ids') if k in t} for t in record['pending_tasks']],
                    'last_error': record.get('last_error'), 'result': candidate.get('result')}
            from .goal_scope import scope
            candidate['scope_match'] = scope(goal,candidate)
            match=candidate['scope_match'] or {}
            candidate['display_group']='hidden' if match.get('status')=='MISMATCH' else 'configuration' if match.get('status')=='UNCERTAIN' else 'candidate'
            from .goal_candidates import display_item
            candidate['display_item'] = display_item(candidate)
            from .goal_listing_assessment import assess_listing
            candidate['listing_assessment'] = assess_listing(goal, candidate)
            from .goal_handoff import listing_target
            candidate['marketplace_url'] = listing_target(goal, candidate)
            from .goal_review import exclusion, signals, feedback_options
            candidate['decision_summary'] = {'risks': signals(candidate), 'exclusion': exclusion(goal, candidate),
                'feedback_options': feedback_options(goal, candidate)}
            from .goal_exceptions import proposals,active
            candidate['near_match_options']=proposals(goal,candidate)
            candidate['accepted_exceptions']=active(goal,candidate)
            from .goal_checkout import checked_quote
            candidate['checkout_current'] = bool(candidate.get('checkout_total')) and checked_quote(goal, candidate)
            from .goal_negotiation import summary
            candidate['negotiation_summary'] = summary(self, goal, candidate)
            from .goal_candidates import priority
            key, reasons, comparison = priority(goal, candidate)
            candidate.update(priority=list(key), priority_reasons=reasons, comparison=comparison)
            if candidate['requirements_revision'] != goal['requirements_revision'] or goal['lifecycle'] != 'OPEN':
                candidate.update(result_fresh=False, result_invalidated=True)
            if not self.worker.eligible(goal, candidate):
                candidate.pop('value_comparison', None)
        goal['candidates'] = candidates
        goal['progress']['retrieved_count']=len(candidates)
        goal['progress']['discovered']=sum(c['display_group']!='hidden' for c in candidates)
        goal['progress']['listings_checked']=sum(c['display_group']!='hidden' and bool(c.get('snapshot')) for c in candidates)
        indexed = {c['candidate_id']: c for c in candidates}
        goal['recommendations'] = [identity for identity in goal['recommendations'] if identity in indexed and self.worker.eligible(goal, indexed[identity])]
        if goal['phase'] == 'DECISION_READY' and not goal['recommendations']:
            goal['phase'] = 'NEEDS_ATTENTION'
        requests = self.repo.requests(owner, identity)
        goal['model_requests_used'] = len(requests)
        goal['model_requests_remaining'] = max(0, goal['limits']['model_requests'] - len(requests))
        goal['allowances'] = {'investigations_used': sum(bool(c.get('admitted') or c.get('case_id')) for c in candidates),
            'investigations_limit': goal['limits']['investigations'],
            'active_investigations': sum(c['status'] in ('INVESTIGATING', 'QUEUED', 'RESEARCHING', 'NEEDS_CONTINUATION') for c in candidates),
            'parallel_limit': goal['limits'].get('parallel_investigations', 2),
            'search_remaining': max(0, goal['limits']['search_requests'] - goal['search_count']),
            'detail_remaining': max(0, goal['limits']['candidate_details'] - goal['detail_count']),
            'detail_freshness_reserved': min(max(0, goal['limits']['candidate_details'] - goal['detail_count']), (goal.get('freshness_policy') or {}).get('reserved_reads', 0))}
        goal['usage'] = {k: sum((r.get('output', {}).get('usage') or {}).get(k, 0) or 0 for r in requests)
            for k in ('prompt_tokens', 'completion_tokens', 'total_tokens')}
        goal['usage_complete'] = all(bool(r.get('output', {}).get('usage')) for r in requests) if requests else None
        goal.pop('creation_digest', None)
        return goal

    def detail(self, owner, goal_id, candidate_id):
        goal = self.repo.get(owner, goal_id)
        candidate = self.repo.candidate(owner, goal_id, candidate_id)
        if not candidate.get('case_id'):
            return {'candidate': candidate, 'investigation': None}
        record = self.cases.get(candidate['case_id'])
        if record.get('purchase_goal_id') != goal_id or record.get('purchase_goal_owner') != owner:
            raise KeyError('goal_candidate_not_found')
        if (candidate.get('result_invalidated') or record.get('purchase_goal_requirements_revision') != goal['requirements_revision']
                or goal['lifecycle'] != 'OPEN'):
            record['result_fresh'] = False
        from .investigation_questions import invalid_seller_drafts
        invalid = {task['task_id'] for task in invalid_seller_drafts(record)}
        for task in record['pending_tasks']:
            task['message_ready'] = task['task_id'] not in invalid
        from .goal_negotiation import blocks_message
        record['pending_tasks'] = [t for t in record['pending_tasks'] if not blocks_message(goal, candidate, t.get('text', ''))]
        return {'candidate': candidate, 'investigation': record}

    def exception(self,owner,identity,candidate_id,payload):
        from contracts.purchase_goals import GoalCandidateException
        from .goal_exceptions import proposals,fresh
        data=GoalCandidateException.model_validate(payload).model_dump()
        def apply(db,goal):
            if goal['lifecycle']!='OPEN':raise Conflict('purchase_goal_closed')
            row=db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=? AND goal_id=?',(candidate_id,identity)).fetchone()
            if not row:raise KeyError('goal_candidate_not_found')
            candidate=json.loads(row[0])
            if candidate['version']!=data['candidate_version']:raise Conflict('candidate_changed_before_exception_confirmation')
            saved=candidate.setdefault('requirement_exceptions',{})
            if data['action']=='accept':
                if not fresh(candidate):raise ValueError('refresh_listing_before_accepting_exception')
                proposal=next((p for p in proposals(goal,candidate) if p['proposal_id']==data['proposal_id'] and p['requirement_id']==data['requirement_id']),None)
                if not proposal:raise ValueError('near_match_proposal_changed_or_unavailable')
                count=len(self.repo.admitted(db,goal))
                if not candidate.get('admitted') and not candidate.get('case_id') and count>=goal['limits']['investigations']:
                    used=db.execute('SELECT COUNT(*) FROM purchase_goal_requests WHERE goal_id=?',(identity,)).fetchone()[0]
                    if count>=8 or used+2>goal['limits']['model_requests']:raise ValueError('goal_investigation_budget_exhausted')
                    goal['limits']['investigations']=count+1
                saved[data['requirement_id']]={**proposal,'requirements_revision':goal['requirements_revision'],
                    'at':now(),'event_id':data['event_id'],'listing_snapshot_sha256':candidate['snapshot'].get('sha256')}
                candidate['user_feedback']={'decision':'deeper','scope':'listing','at':now(),'event_id':data['event_id']}
            else:
                if data['requirement_id'] not in saved:raise ValueError('listing_exception_not_found')
                candidate.setdefault('exception_history',[]).append({**saved.pop(data['requirement_id']),'revoked_at':now()})
            candidate.update(version=candidate['version']+1,result_invalidated=True,result_fresh=False,
                status='UNAVAILABLE' if candidate.get('status')=='UNAVAILABLE' or candidate.get('snapshot',{}).get('item',{}).get('unavailable_reason') else 'DETAIL_READY')
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),candidate_id))
            db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED',lease_until=0 WHERE candidate_id=? AND kind='INVESTIGATE' AND status IN ('QUEUED','RUNNING')",(candidate_id,))
            if candidate.get('case_id'):
                db.execute("UPDATE research_jobs SET status='CANCELLED',lease_until=0 WHERE case_id=? AND status IN ('QUEUED','RUNNING')",(candidate['case_id'],))
            goal['recommendations']=[c for c in goal['recommendations'] if c!=candidate_id]
            self.repo.enqueue(db,goal,'RANK',['listing-exception',data['event_id']])
            self.repo.notice(db,goal,'listing-exception:'+data['event_id'],'A condition exception was '+('accepted' if data['action']=='accept' else 'revoked')+' for one listing. The purchase goal and other listings are unchanged.')
        return self.repo.mutate(owner,identity,data['event_id'],data['expected_revision'],{**data,'candidate_id':candidate_id},apply)

    def feedback(self, owner, identity, candidate_id, payload):
        from contracts.purchase_goals import GoalCandidateFeedback
        from .goal_review import REASONS, clean_reason, policy_block, feedback_options
        data = GoalCandidateFeedback.model_validate(payload).model_dump()
        def apply(db, goal):
            if goal['lifecycle'] != 'OPEN':
                raise Conflict('purchase_goal_closed')
            candidate = self.repo.candidate(owner, identity, candidate_id)
            if data['action']=='deeper' and (candidate.get('status')=='UNAVAILABLE' or (candidate.get('snapshot') or {}).get('item',{}).get('unavailable_reason')):
                raise ValueError('listing_unavailable_refresh_before_investigating')
            note = clean_reason(data['note'])
            rules = goal.setdefault('review_rules', [])
            codes = data['reason_codes'] or [data['reason_code']]
            options = {row['code']: row for row in feedback_options(goal, candidate)}
            if data['action'] == 'reject' and any(code not in options and code not in REASONS for code in codes):
                raise ValueError('feedback_reason_not_available_for_this_candidate')
            if data['action'] == 'forget_rule':
                goal['review_rules'] = [r for r in rules if r['reason_code'] not in codes]
                if 'custom' in codes:
                    goal['review_notes'] = [r for r in goal.get('review_notes', []) if r['source_candidate_id'] != candidate_id]
            elif data['action'] == 'restore':
                candidate.pop('user_feedback', None)
            else:
                useful = [code for code in codes if code not in ('custom', 'not_for_me')]
                if data['scope'] == 'goal' and 'custom' in codes and not useful and not note:
                    raise ValueError('meaningful_reason_required_for_goal_memory')
                if data['scope'] == 'goal' and not useful and not note:
                    raise ValueError('choose_a_reason_before_applying_to_other_items')
                candidate['user_feedback'] = {'decision': data['action'], 'reason_code': codes[0], 'reason_codes': codes,
                    'reasons': [options.get(code, {'code': code, 'label': REASONS.get(code, code)}) for code in codes],
                    'goal_reason_codes': (useful + (['custom'] if note or any(code not in REASONS for code in useful) else [])) if data['scope'] == 'goal' else [],
                    'note': note, 'scope': data['scope'], 'at': now(), 'event_id': data['event_id'],
                    'reason_filtered': bool(data['note'].strip() and not note)}
                if data['action'] == 'reject' and data['scope'] == 'goal':
                    shared = {'source_candidate_id': candidate_id, 'event_id': data['event_id'], 'at': now()}
                    for code in useful:
                        if code in REASONS:
                            goal['review_rules'] = [r for r in goal['review_rules'] if r['reason_code'] != code] + [
                                {**shared, 'reason_code': code, 'text': REASONS[code]}]
                    descriptions = [options[code]['label'] for code in useful if code not in REASONS]
                    if note:
                        descriptions.append(note)
                    if descriptions:
                        goal['review_notes'] = [*goal.get('review_notes', []), {**shared, 'reason_code': 'custom',
                            'reason_codes': [code for code in useful if code not in REASONS], 'text': '; '.join(descriptions)[:1500]}][-20:]
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate_id))
            for row in db.execute('SELECT id,payload FROM purchase_goal_candidates WHERE goal_id=?', (identity,)).fetchall():
                item = json.loads(row[1])
                saved_feedback = item.get('user_feedback') or {}
                if data['action'] == 'forget_rule' and saved_feedback:
                    removed = [code for code in codes if code != 'custom' or row[0] == candidate_id]
                    active = saved_feedback.get('goal_reason_codes', [saved_feedback.get('reason_code')] if saved_feedback.get('scope') == 'goal' else [])
                    saved_feedback['goal_reason_codes'] = [code for code in active if code not in removed and not ('custom' in removed and code not in REASONS)]
                    saved_feedback['scope'] = 'goal' if saved_feedback['goal_reason_codes'] else 'listing'
                    if 'custom' in removed:
                        saved_feedback['note'] = ''
                    db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(item), row[0]))
                blocked = policy_block(goal, item)
                if blocked:
                    db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED',lease_until=0 WHERE candidate_id=? AND status IN ('QUEUED','RUNNING')", (row[0],))
                elif item.get('snapshot') and item['status'] == 'REJECTED' and item.get('exclusion_reason', '').startswith(('You rejected', 'Your purchase preference')):
                    item.update(status='DETAIL_READY')
                    item.pop('exclusion_reason', None)
                    db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(item), row[0]))
            candidate = json.loads(db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=?', (candidate_id,)).fetchone()[0])
            if data['action'] == 'deeper' and policy_block(goal, candidate):
                raise ValueError('remove_purchase_preference_before_investigating')
            if data['action']=='deeper':
                from .goal_review import exclusion
                if exclusion(goal,candidate):raise ValueError('candidate_conditions_need_confirmation_before_investigating')
            if data['action']=='deeper' and not candidate.get('case_id'):
                if not candidate.get('admitted') and len(self.repo.admitted(db,goal))>=goal['limits']['investigations']:
                    count=len(self.repo.admitted(db,goal))
                    used=db.execute('SELECT COUNT(*) FROM purchase_goal_requests WHERE goal_id=?',(identity,)).fetchone()[0]
                    if count>=8 or used+2>goal['limits']['model_requests']:
                        raise ValueError('goal_investigation_budget_exhausted')
                    goal['limits']['investigations']=count+1
                goal['last_error']=None
                pending=db.execute("SELECT 1 FROM purchase_goal_jobs WHERE candidate_id=? AND kind IN ('DETAIL','INVESTIGATE') AND status IN ('QUEUED','RUNNING')",(candidate_id,)).fetchone()
                if not pending:
                    try:
                        stale=time.time()-datetime.fromisoformat(candidate['snapshot']['fetched_at'].replace('Z','+00:00')).timestamp()>3600
                    except (KeyError,TypeError,ValueError):
                        stale=True
                    if stale:
                        if goal['detail_count']>=goal['limits']['candidate_details']:
                            if goal['detail_count']>=40:
                                raise ValueError('goal_detail_budget_exhausted')
                            goal['limits']['candidate_details']=goal['detail_count']+1
                        goal['detail_count']+=1
                        self.repo.enqueue(db,goal,'DETAIL',['investigate',data['event_id']],candidate_id=candidate_id)
                    else:
                        candidate.update(status='DETAIL_READY')
                        db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),candidate_id))
            self.worker.aggregate(db, goal)
            self.repo.enqueue(db, goal, 'RANK', ['user-feedback', data['event_id']])
        signature = {**data, 'candidate_id': candidate_id}
        if not data['reason_codes']:
            signature.pop('reason_codes')
        self.repo.mutate(owner, identity, data['event_id'], data['expected_revision'], signature, apply)
        return self.view(owner, identity)

    def value_priorities(self, owner, identity, payload):
        from contracts.purchase_goals import GoalValueChange
        data = GoalValueChange.model_validate(payload).model_dump()
        def apply(db, goal):
            if goal['lifecycle'] != 'OPEN':
                raise Conflict('purchase_goal_closed')
            if any(r['attribute'] == 'shutter_count' for r in data['priorities']) and goal['category'] != 'camera':
                raise ValueError('shutter_priority_requires_camera_goal')
            goal.update(value_priorities=data['priorities'], value_priority_source='explicit_user_selection',
                value_priority_revision=goal.get('value_priority_revision', 0) + 1)
            from .goal_value import reviewed_values
            for row in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=?', (identity,)).fetchall():
                candidate = json.loads(row[0])
                if candidate.get('case_id') and self.worker.eligible(goal, candidate):
                    record = self.cases.get(candidate['case_id'])
                    if record['revision'] == candidate.get('case_revision'):
                        candidate['reviewed_value_facts'] = reviewed_values(record, candidate['snapshot'])
                        db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate['candidate_id']))
            self.worker.aggregate(db, goal)
            self.repo.enqueue(db, goal, 'RANK', ['value-priorities', data['event_id']])
        return self.repo.mutate(owner, identity, data['event_id'], data['expected_revision'], data, apply)

    def checkout(self, owner, identity, candidate_id, payload):
        from contracts.purchase_goals import GoalCheckoutInput
        data = GoalCheckoutInput.model_validate(payload).model_dump()
        candidate = self.repo.candidate(owner, identity, candidate_id)
        value = (str(data['total_minor'] // 100) + '.' + str(data['total_minor'] % 100).zfill(2)).rstrip('0').rstrip('.')
        evidence_id = 'checkout_' + digest([owner, identity, candidate_id, data['event_id']])[:24]
        entry = {'evidence_id': evidence_id, 'attribute': 'total_price_usd', 'value': data['total_minor'] / 100,
            'kind': 'buyer_confirmation', 'text': 'I checked this exact listing checkout total: USD ' + value + ' including item, shipping and tax.',
            'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted'}
        return self.evidence(owner, identity, candidate_id, {'event_id': data['event_id'], 'expected_revision': data['expected_revision'], 'evidence': [entry]},
            checkout=data, signature={'checkout_confirmation': data})

    def evidence(self, owner, identity, candidate_id, payload, *, checkout=None, signature=None):
        entries = [Evidence.model_validate(e).model_dump() for e in payload['evidence']]
        from .spec_context import fact_issue
        for entry in entries:
            if entry['attribute'] != 'seller_reply' and entry['time']=='current' and entry['certainty']=='asserted' and fact_issue(entry['text']):
                raise ValueError('Confirm a current exact-unit fact; questions, uncertain statements and historical readings cannot be saved as asserted evidence.')
        event_id = payload['event_id']
        def apply(db, goal):
            if goal['lifecycle'] != 'OPEN':
                raise Conflict('purchase_goal_closed')
            row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=? AND goal_id=?', (candidate_id, identity)).fetchone()
            if not row:
                raise KeyError('goal_candidate_not_found')
            candidate = json.loads(row[0])
            from .goal_review import policy_block
            if policy_block(goal, candidate):
                raise Conflict('restore_rejected_option_before_adding_evidence')
            if any(e['subject'] != candidate['item_id'] for e in entries):
                raise ValueError('goal_evidence_subject_mismatch')
            from .goal_negotiation import apply_reply, price_only
            useful = []
            before = candidate.get('negotiation')
            for entry in entries:
                terms = apply_reply(goal, candidate, entry, created_at=(signature or {}).get('seller_message_time'))
                if not price_only(entry, terms):
                    useful.append(entry)
            if before != candidate.get('negotiation') and candidate.get('case_id'):
                from .goal_negotiation import blocks_message
                db.lock('research-case', candidate['case_id'])
                record = self.cases.get(candidate['case_id'])
                record['seller_negotiation'] = candidate.get('negotiation')
                retained = []
                for task in record['pending_tasks']:
                    if task['kind'] == 'seller_contact' and blocks_message(goal, candidate, task.get('text', '')):
                        record.setdefault('task_history', []).append({**task, 'status': 'STALE', 'reason': 'price_discussion_closed'})
                    else:
                        retained.append(task)
                record['pending_tasks'] = retained
                self.cases._write(db, record)
            if not useful:
                if before != candidate.get('negotiation'):
                    candidate['version'] += 1
                    db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate_id))
                self.worker.aggregate(db, goal)
                return
            if candidate.get('evidence_pending'):
                raise Conflict('candidate_evidence_is_processing')
            if checkout:
                from .goal_checkout import checkout_metadata
                candidate['checkout_total'] = checkout_metadata(goal, candidate, checkout['total_minor'], entries[0]['evidence_id'], item_minor=checkout.get('item_minor'))
                candidate.setdefault('price_evidence_scopes', {})[entries[0]['evidence_id']] = 'all_in'
                previous = self.cases.get(candidate['case_id'])['evidence'] if candidate.get('case_id') else candidate.get('seed_evidence', [])
                inactive = {identity for e in previous for identity in e.get('supersedes', [])}
                entries[0]['supersedes'] = sorted(e['evidence_id'] for e in previous if e['attribute'] == 'total_price_usd'
                    and e['kind'] == 'buyer_confirmation' and e['evidence_id'] not in inactive and e['evidence_id'] != entries[0]['evidence_id'])
                Evidence.model_validate(entries[0])
            if candidate.get('case_id'):
                record = self.cases.get(candidate['case_id'])
                indexed = {e['evidence_id']: e for e in record['evidence']}
                for entry in entries:
                    if entry['evidence_id'] in indexed and indexed[entry['evidence_id']] != entry:
                        raise Conflict('evidence_identity_changed')
                    indexed[entry['evidence_id']] = entry
                validate_corrections(list(indexed.values()))
                candidate['evidence_pending'] = True
                work = {'case_revision': record['revision'], 'evidence': entries, 'event_id': event_id}
            else:
                self.repo.admit(db, goal, candidate)
                indexed = {e['evidence_id']: e for e in candidate.get('seed_evidence', [])}
                for entry in entries:
                    if entry['evidence_id'] in indexed and indexed[entry['evidence_id']] != entry:
                        raise Conflict('evidence_identity_changed')
                    indexed[entry['evidence_id']] = entry
                validate_corrections(list(indexed.values()))
                candidate['seed_evidence'] = list(indexed.values())
                work = {}
            candidate.update(version=candidate['version'] + 1, result_invalidated=True)
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate_id))
            goal['recommendations'] = [c for c in goal['recommendations'] if c != candidate_id]
            goal['phase'] = 'INVESTIGATING'
            goal['last_error']=None
            self.repo.enqueue(db, goal, 'INVESTIGATE', ['evidence', event_id], candidate_id=candidate_id, payload=work)
        return self.repo.mutate(owner, identity, event_id, payload['expected_revision'], signature or payload, apply)

    def action(self, owner, identity, payload):
        action = payload['action']
        def apply(db, goal):
            if action=='restore_archived':
                if not goal.get('archived'):
                    raise Conflict('purchase_not_archived')
                from .purchase_goal_store import active_goal_limit
                if goal.get('lifecycle_before_archive','OPEN') in ('OPEN','PAUSED') and db.execute("SELECT COUNT(*) FROM purchase_goals WHERE owner_id=? AND status IN ('OPEN','PAUSED')",(owner,)).fetchone()[0]>=active_goal_limit():
                    raise ValueError('active_goal_limit_reached')
                before=goal.pop('lifecycle_before_archive','OPEN')
                goal.update(archived=False,lifecycle='PAUSED' if before in ('OPEN','PAUSED') else before,phase='PAUSED' if before in ('OPEN','PAUSED') else 'CLOSED')
                return
            if action=='archive':
                if goal.get('archived'):
                    raise Conflict('purchase_already_archived')
                goal.update(archived=True,lifecycle_before_archive=goal['lifecycle'],lifecycle='CANCELLED',phase='CLOSED',recommendations=[])
                db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED',lease_until=0 WHERE goal_id=? AND status IN ('QUEUED','RUNNING')",(identity,))
                return
            if action == 'resume':
                if goal['lifecycle'] != 'PAUSED':
                    raise Conflict('goal_is_not_paused')
                goal.update(lifecycle='OPEN', phase='PLANNING', recommendations=[])
                self.repo.enqueue(db, goal, 'PLAN', payload['event_id'])
                return
            if goal['lifecycle'] != 'OPEN':
                raise Conflict('purchase_goal_closed')
            if action == 'replan':
                self.repo.replan(db, goal, 'user_requested_strategy_change', payload['event_id'])
                return
            if action == 'apply_experiences':
                from .goal_memory import GoalMemory
                goal['experience_context'] = GoalMemory(self.repo).context(owner, goal, db=db)
                return
            if action == 'apply_preferences':
                from .goal_input import preferences
                context = self.repo.preference_context(db, owner, goal)
                goal.update(preference_context=context, preference_snapshot=context)
                goal['soft_preferences'] = preferences(goal['request']) + [p for memory in context for p in preferences(memory['text'])]
                self.repo.enqueue(db, goal, 'RANK', ['preferences', payload['event_id']])
                return
            if action == 'continue_candidate':
                row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=? AND goal_id=?', (payload.get('candidate_id'), identity)).fetchone()
                if not row:
                    raise KeyError('goal_candidate_not_found')
                candidate = json.loads(row[0])
                from .investigation_questions import invalid_seller_drafts
                repair_draft = bool(candidate.get('case_id') and invalid_seller_drafts(self.cases.get(candidate['case_id'])))
                if (not candidate.get('case_id') or candidate['requirements_revision'] != goal['requirements_revision']
                        or not repair_draft and candidate['status'] not in ('NEEDS_REVIEW', 'RESPONSE_INCOMPLETE', 'MODEL_UNAVAILABLE', 'BUDGET_EXHAUSTED','ANALYSIS_FAILED')):
                    raise Conflict('candidate_not_ready_to_continue')
                for status, raw in db.execute('SELECT status,payload FROM purchase_goal_requests WHERE goal_id=?', (identity,)):
                    if json.loads(raw)['config'].get('candidate_id') == candidate['candidate_id'] and status in ('STARTED', 'UNKNOWN'):
                        raise Conflict('prior_candidate_provider_outcome_unknown')
                if db.execute("SELECT 1 FROM purchase_goal_jobs WHERE candidate_id=? AND kind='INVESTIGATE' AND status IN ('QUEUED','RUNNING')", (candidate['candidate_id'],)).fetchone():
                    raise Conflict('candidate_work_already_queued')
                candidate.update(version=candidate['version'] + 1, result_invalidated=True)
                db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate['candidate_id']))
                goal.update(phase='INVESTIGATING', last_error=None, recommendations=[c for c in goal['recommendations'] if c != candidate['candidate_id']])
                self.repo.enqueue(db, goal, 'INVESTIGATE', ['continue', payload['event_id']], candidate_id=candidate['candidate_id'], payload={'resume_case': True})
                return
            if action == 'refresh_candidate':
                row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=? AND goal_id=?', (payload.get('candidate_id'), identity)).fetchone()
                if not row:
                    raise KeyError('goal_candidate_not_found')
                if goal['detail_count'] >= goal['limits']['candidate_details']:
                    if goal['detail_count']>=40:
                        raise ValueError('goal_detail_budget_exhausted')
                    goal['limits']['candidate_details']=goal['detail_count']+1
                candidate = json.loads(row[0])
                candidate.update(result_invalidated=True, version=candidate['version'] + 1)
                db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED',lease_until=0 WHERE candidate_id=? AND kind='INVESTIGATE' AND status IN ('QUEUED','RUNNING')",(candidate['candidate_id'],))
                if candidate.get('case_id'):
                    db.execute("UPDATE research_jobs SET status='CANCELLED',lease_until=0 WHERE case_id=? AND status IN ('QUEUED','RUNNING')",(candidate['case_id'],))
                db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate['candidate_id']))
                goal['recommendations'] = [c for c in goal['recommendations'] if c != candidate['candidate_id']]
                goal['detail_count'] += 1
                self.repo.enqueue(db, goal, 'DETAIL', payload['event_id'], candidate_id=candidate['candidate_id'])
                return
            if action == 'search_again':
                if not goal.get('plan') or goal['search_count'] >= goal['limits']['search_requests']:
                    raise ValueError('goal_search_budget_exhausted')
                for query in goal['plan']['queries']:
                    if goal['search_count'] >= goal['limits']['search_requests']:
                        break
                    goal['search_count'] += 1
                    self.repo.enqueue(db, goal, 'SEARCH', [payload['event_id'], query], payload={'query': query})
                goal['phase'] = 'DISCOVERING'
                return
            if action == 'purchased':
                row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=? AND goal_id=?',
                    (payload.get('candidate_id'), identity)).fetchone()
                if not row or payload['candidate_id'] not in goal['recommendations'] or not self.worker.eligible(goal, json.loads(row[0])):
                    raise ValueError('purchase_requires_current_reviewed_candidate')
                goal['selected_candidate_id'] = payload['candidate_id']
            goal.update(lifecycle={'pause': 'PAUSED', 'cancel': 'CANCELLED', 'purchased': 'PURCHASED'}[action], phase='CLOSED', recommendations=[])
            db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED',lease_until=0 WHERE goal_id=? AND status IN ('QUEUED','RUNNING')", (identity,))
        return self.repo.mutate(owner, identity, payload['event_id'], payload['expected_revision'], payload, apply)

    def add_listing(self, owner, identity, payload, market):
        goal = self.repo.get(owner, identity)
        if goal['lifecycle'] != 'OPEN':
            raise Conflict('purchase_goal_closed')
        preview = market.fetch(payload['url'])
        if preview['requires_variant_selection']:
            raise ValueError('select_specific_listing_variant')
        item = preview['items'][0]
        candidate_id = 'gc_' + digest([identity, item['item_id']])[:32]
        def apply(db, goal):
            if goal['lifecycle'] != 'OPEN':
                raise Conflict('purchase_goal_closed')
            snapshot = {'item': item, 'raw': preview['raw'], 'fetched_at': preview['fetched_at'], 'sha256': preview['sha256']}
            candidate = {'candidate_id': candidate_id, 'goal_id': identity, 'item_id': item['item_id'], 'title': item['title'],
                'url': preview['canonical_url'], 'version': 1, 'status': 'DETAIL_READY', 'case_id': None, 'snapshot': snapshot,
                'requirements_revision': goal['requirements_revision'], 'result_invalidated': True}
            db.execute('INSERT INTO purchase_goal_candidates VALUES(?,?,?,?,?) ON CONFLICT(id) DO NOTHING',
                (candidate_id, identity, None, goal['requirements_revision'], json.dumps(candidate)))
            if goal.get('intent'):
                self.repo.enqueue(db, goal, 'RANK', payload['event_id'])
        self.repo.mutate(owner, identity, payload['event_id'], payload['expected_revision'], payload, apply)
        return self.repo.candidate(owner, identity, candidate_id)

    def tick(self, clock=None):
        clock = time.time() if clock is None else clock
        count = 0
        with self.repo.store.connect() as db:
            rows = db.execute("SELECT id,owner_id FROM purchase_goals WHERE status='OPEN' ORDER BY rowid").fetchall()
        for identity, owner in rows:
            monitor_event = None
            with self.repo.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if not db.lock('purchase-goal', identity, wait=False):
                    continue
                goal = self.repo.get(owner, identity, db)
                if goal['lifecycle'] != 'OPEN':
                    continue
                before = digest(goal)
                deadline = datetime.fromisoformat(goal['deadline_at'].replace('Z', '+00:00')).timestamp() if goal.get('deadline_at') else None
                if deadline is not None and deadline <= clock:
                    from .goal_supervision import summary
                    self.worker.aggregate(db, goal)
                    candidates = [json.loads(r[0]) for r in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=?', (identity,))]
                    goal['final_summary'] = summary(goal, candidates, clock, 'final')
                    goal.update(lifecycle='EXPIRED', phase='CLOSED', recommendations=[])
                    db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED',lease_until=0 WHERE goal_id=? AND status IN ('QUEUED','RUNNING')", (identity,))
                    self.repo.notice(db, goal, 'deadline', 'The decision deadline has arrived. Review the saved candidates or create a new goal; requirements were not relaxed.')
                else:
                    from .goal_quota import resume_daily
                    resume_daily(self.repo,db,goal,clock)
                    self.worker.aggregate(db, goal)
                    active = db.execute("SELECT 1 FROM purchase_goal_jobs WHERE goal_id=? AND status IN ('QUEUED','RUNNING')", (identity,)).fetchone()
                    from .goal_supervision import supervise
                    until = max(self.repo.backoff_until(db, model.settings.execution_config()) for model in
                        (self.worker.goal_model, self.worker.planner_model, self.worker.reviewer_model))
                    if until > clock:
                        goal['provider_retry_after'] = until
                    earlier = goal.get('supervision', {}).get('reason')
                    supervise(self.repo, db, goal, clock, deadline)
                    reason = goal['supervision']['reason']
                    if reason != earlier and reason in ('worker_unavailable', 'expired_lease'):
                        monitor_event = 'monitor.' + reason
                    from .goal_freshness import refresh_due, reviewed_option
                    existing_candidates = [json.loads(r[0]) for r in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=?', (identity,))]
                    waiting_to_decide = (goal.get('freshness_policy') or {}).get('mode') == 'decision_window' and any(reviewed_option(goal, c) for c in existing_candidates)
                    if not waiting_to_decide and goal['next_due'] and goal['next_due'] <= clock and goal.get('plan'):
                        goal['next_due'] = clock + 21600
                        if goal['search_count'] < goal['limits']['search_requests'] and goal['phase'] not in ('NEEDS_INPUT', 'NEEDS_ATTENTION'):
                            query = goal['plan']['queries'][0] if goal['plan']['queries'] else None
                            if query:
                                goal['search_count'] += 1
                                self.repo.enqueue(db, goal, 'SEARCH', ['scheduled', int(clock // 21600)], payload={'query': query})
                    from .goal_value import comparison_key
                    from .goal_candidates import priority
                    existing_candidates.sort(key=lambda c: (comparison_key(goal, c, verified=True)[0], priority(goal, c)[0]))
                    for candidate in existing_candidates:
                        if not refresh_due(goal, clock):
                            continue
                        snapshot = candidate.get('snapshot') or {}
                        try:
                            age = clock - datetime.fromisoformat(snapshot['fetched_at'].replace('Z', '+00:00')).timestamp()
                        except (KeyError, ValueError):
                            continue
                        if (age < 3000 or not candidate.get('result_fresh') or candidate.get('result_invalidated')
                                or (candidate.get('result') or {}).get('suitability') != 'SUITABLE'
                                or candidate['requirements_revision'] != goal['requirements_revision']):
                            continue
                        if db.execute("SELECT 1 FROM purchase_goal_jobs WHERE candidate_id=? AND status IN ('QUEUED','RUNNING')", (candidate['candidate_id'],)).fetchone():
                            continue
                        if goal['detail_count'] >= goal['limits']['candidate_details']:
                            self.repo.notice(db, goal, 'refresh_budget', 'Listing refresh allowance is exhausted. Stale prices cannot be selected as current recommendations.')
                            continue
                        goal['detail_count'] += 1
                        self.repo.enqueue(db, goal, 'DETAIL', ['refresh', candidate['candidate_id'], snapshot['fetched_at']], candidate_id=candidate['candidate_id'])
                if digest(goal) != before:
                    goal['revision'] += 1
                count += 1
                self.repo.write(db, goal)
            if monitor_event:
                emit(monitor_event, severity='ERROR')
        return {'goals_checked': count, 'model_calls': 0}
