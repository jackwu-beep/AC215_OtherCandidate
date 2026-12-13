import copy
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
import re
import threading
import time
from uuid import uuid4

from contracts.investigation import Product

from .agent.tools import digest
from .ebay import EbayClient, EbayError
from .goal_planner import GoalModel, messages, price_ceiling, validate_plan
from .goal_candidates import priority
from .investigator import Investigator
from .llm import JsonModel, ModelSettings
from .observability import bound, emit
from .purchase_goal_store import GoalRepository
from .tracking_store import now
from .traceroot_monitor import monitor_run


def goal_role_settings(role):
    from .config_env import runtime_env
    settings = ModelSettings.from_env(role)
    if role == 'planner' and not runtime_env().get('LLM_PLANNER_TIMEOUT_SECONDS'):
        settings = replace(settings, timeout=max(180, settings.timeout))
    return settings


def snapshot_total(snapshot):
    facts = snapshot.get('item', {}).get('listing_facts', {})
    item, shipping = facts.get('item_price'), facts.get('shipping_price')
    if not item or not shipping or item.get('currency') != 'USD' or shipping.get('currency') != 'USD':
        return None
    if facts.get('sale_type') != 'fixed_price':
        return None
    return item['amount_minor'] + shipping['amount_minor']


class GoalWorker:
    def __init__(self, store, *, goal_model=None, planner_model=None, reviewer_model=None, market=None, sources=None):
        self.repo = GoalRepository(store)
        self.goal_model = goal_model or JsonModel(goal_role_settings('goal'))
        self.planner_model = planner_model or JsonModel(goal_role_settings('planner'))
        self.reviewer_model = reviewer_model or JsonModel(goal_role_settings('reviewer'))
        from .research_sources import SourceBackend
        self.market = market or EbayClient()
        self.sources = sources if sources is not None else SourceBackend(rag_url=os.getenv('RAG_URL', ''))
        self.owner = 'goal_worker_' + uuid4().hex

    def engine(self, job):
        return Investigator(self.repo.store,
            planner_model=GoalModel(self.planner_model, self.repo, job, 'planner'),
            reviewer_model=GoalModel(self.reviewer_model, self.repo, job, 'reviewer'), sources=self.sources)

    def run_once(self, job_id=None):
        self.pulse(job_id)
        if (self.repo.store.root / 'RECOVERY_HOLD').exists():
            return False
        configs = {r: model.settings.execution_config() for r, model in [('goal', self.goal_model), ('planner', self.planner_model), ('reviewer', self.reviewer_model)]}
        job = self.repo.claim(self.owner, job_id=job_id, provider_configs=configs,
            include_simulated=not getattr(self.market,'live_only',False))
        if not job:
            return False
        if not self.repo.is_live(job):
            self.repo.abandon(job)
            return True
        done = threading.Event()
        def renew():
            while not done.wait(20):
                self.pulse(job['job_id'])
                if not self.repo.heartbeat(job):
                    break
        thread = threading.Thread(target=renew, daemon=True)
        thread.start()
        started = time.monotonic()
        with (bound(goal_id=job['goal_id'], job_id=job['job_id'], generation=job['generation']),
              monitor_run('goal.' + job['kind'].lower())):
            emit('goal.step_started', tool=job['kind'])
            try:
                goal = self.repo.get(job['owner_id'], job['goal_id'])
                getattr(self, job['kind'].lower())(job, goal)
                emit('goal.step_finished', tool=job['kind'], duration_ms=round((time.monotonic() - started) * 1000, 3))
            except Exception as error:
                code = getattr(error, 'code', None) or (str(error) if re.fullmatch(r'[a-z][a-z0-9_]{1,100}', str(error)) else type(error).__name__)
                exception_type = type(error).__name__
                emit('goal.step_failed', severity='ERROR', tool=job['kind'], exception_type=exception_type, error_code=code)
                def failed(db, goal):
                    goal.update(phase='NEEDS_ATTENTION', last_error=code)
                    if code == 'daily_goal_model_budget_exhausted' and job['kind'] in ('PLAN','REFINE'):
                        goal['daily_quota_step'] = {'kind':job['kind'],'payload':job['payload'],'requirements_revision':job['requirements_revision']}
                    if job.get('candidate_id'):
                        row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=? AND goal_id=?', (job['candidate_id'],goal['goal_id'])).fetchone()
                        if row:
                            candidate=json.loads(row[0])
                            candidate.update(status='DETAIL_FAILED' if job['kind']=='DETAIL' else 'ANALYSIS_FAILED',failure_reason=code,updated_at=now(),result_invalidated=True)
                            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),job['candidate_id']))
                    if code in ('model_rate_limited', 'model_http_429', 'model_provider_backoff'):
                        goal['provider_retry_after'] = self.repo.backoff_until(db, self.goal_model.settings.execution_config())
                    self.repo.notice(db, goal, 'step_failed:' + job['job_id'], 'A saved step needs attention. Your evidence is retained; no automatic model retry was made.')
                    db.execute('UPDATE purchase_goal_jobs SET payload=? WHERE id=?',
                        (json.dumps({**job['payload'], 'exception_type': exception_type}), job['job_id']))
                self.repo.finish(job, failed)
            finally:
                done.set()
                thread.join(timeout=1)
                if not self.repo.is_live(job):
                    self.repo.abandon(job)
        return True

    def pulse(self, job_id=None):
        with self.repo.store.connect() as db:
            db.execute('INSERT INTO purchase_goal_workers VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET seen=excluded.seen,payload=excluded.payload',
                (self.owner, db.clock(), json.dumps({'job_id': job_id})))

    def plan(self, job, goal):
        if goal.get('search_query'):
            self.discover(job, goal)
            return
        if self.goal_model.settings.provider == 'offline' or not self.goal_model.settings.configured:
            def unavailable(db, goal):
                goal.update(phase='NEEDS_ATTENTION', last_error='goal_model_unavailable')
            self.repo.finish(job, unavailable)
            return
        preferences = goal.get('preference_context', [])
        from .goal_memory import GoalMemory
        goal = {**goal, 'experience_context': GoalMemory(self.repo).validate_context(goal['owner_id'], goal, goal.get('experience_context', []))}
        if goal.get('plan') and goal.get('intent') and goal.get('plan_strategy_revision', 1) == goal.get('strategy_revision', 1):
            plan, intent = goal['plan'], goal['intent']
        else:
            if goal.get('intent') and goal.get('strategy_revision', 1) > 1:
                goal = {**goal, 'requirements': goal['intent']['requirements']}
            self.prepare_catalog(job, goal)
            goal = {**goal, 'model_guidance': self.repo.get(goal['owner_id'], goal['goal_id']).get('model_guidance', [])}
            from .goal_working_memory import GoalWorkspace
            goal['goal_working_memory'] = GoalWorkspace(self.repo).read(goal['owner_id'], goal['goal_id'], role='goal', persist=True)
            packet = messages(goal, preferences)
            output = GoalModel(self.goal_model, self.repo, job, 'goal').complete(packet)
            plan, intent = validate_plan(output.data, goal)
            if goal.get('intent') and goal.get('strategy_revision', 1) > 1 and intent['requirements'] != goal['intent']['requirements']:
                raise ValueError('strategy_cannot_change_requirements')
        def apply(db, goal):
            previous_category = goal.pop('previous_category', goal['category'])
            goal.update(plan=plan, intent=intent, title=plan['title'], category=plan['category'],
                plan_strategy_revision=goal.get('strategy_revision', 1),
                preference_snapshot=[p for p in preferences if p['category'] == plan['category']], recommendations=[], last_error=None,
                phase='NEEDS_INPUT' if plan['clarifications'] or not plan['queries'] else 'DISCOVERING')
            if not goal.get('experience_context_initialized') and previous_category == 'unknown' and goal['category'] != 'unknown':
                goal['experience_context'] = GoalMemory(self.repo).context(goal['owner_id'], goal, db=db)
                goal['experience_context_initialized'] = True
            if plan['clarifications'] or not plan['queries']:
                self.repo.notice(db, goal, 'clarification', '\n'.join(plan['clarifications']) or 'Add enough detail to begin searching.')
                return
            for query in plan['queries']:
                if not isinstance(query, str) or not 2 <= len(query.strip()) <= 300:
                    raise ValueError('goal_query_invalid')
                if goal['search_count'] >= goal['limits']['search_requests']:
                    break
                goal['search_count'] += 1
                self.repo.enqueue(db, goal, 'SEARCH', [job['job_id'], query], payload={'query': query})
            for row in db.execute('SELECT id,payload FROM purchase_goal_candidates WHERE goal_id=?', (goal['goal_id'],)).fetchall():
                candidate = json.loads(row[1])
                if previous_category not in (None, 'unknown', plan['category']):
                    candidate.update(status='OUT_OF_SCOPE', result_invalidated=True)
                    db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), row[0]))
                    continue
                if candidate.get('snapshot') and candidate.get('requirements_revision') != goal['requirements_revision']:
                    candidate.update(status='DETAIL_READY', result_invalidated=True)
                    db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), row[0]))
            self.repo.enqueue(db, goal, 'RANK', job['job_id'])
        self.repo.finish(job, apply)

    def discover(self, job, goal):
        from contracts.investigation import Intent
        intent = Intent(use=goal['request'][:1500], requirements=goal['requirements']).model_dump()
        query = goal['search_query'].strip()
        if not 2 <= len(query) <= 300:
            raise ValueError('marketplace_search_phrase_required')
        def apply(db, current):
            current.update(title=query, intent=intent, last_error=None, phase='DISCOVERING',
                criteria_reviewed=bool(current.get('conditions_confirmed')), requires_criteria_review=True,
                plan={'queries':[query], 'model_options':[], 'clarifications':[], 'category':current['category'],
                    'title':query, 'origin':'buyer_search_phrase','rationale':'Search the buyer-confirmed phrase first; review conditions after listings arrive.'}, plan_strategy_revision=current.get('strategy_revision',1))
            reuse=bool(job['payload'].get('reuse_discovery') and db.execute('SELECT 1 FROM purchase_goal_candidates WHERE goal_id=?',(current['goal_id'],)).fetchone())
            if not reuse and current['search_count'] >= current['limits']['search_requests']:
                current.update(phase='NEEDS_ATTENTION', last_error='goal_search_budget_exhausted')
                return
            if not reuse:
                current['search_count'] += 1
                self.repo.enqueue(db, current, 'SEARCH', [job['job_id'],query], payload={'query':query})
            for row in db.execute('SELECT id,payload FROM purchase_goal_candidates WHERE goal_id=?', (current['goal_id'],)).fetchall():
                candidate=json.loads(row[1])
                from .goal_scope import scope
                from .goal_scope import search_key
                if candidate.get('search_query') and search_key(candidate['search_query']) != search_key(query):
                    candidate.update(status='OUT_OF_SCOPE',result_invalidated=True)
                    db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),row[0]))
                    continue
                if candidate['status']=='OUT_OF_SCOPE':
                    from .goal_scope import scope
                    if (scope(current,candidate) or {}).get('status')!='MISMATCH':
                        candidate.update(status='DETAIL_READY' if candidate.get('snapshot') else 'DISCOVERED',result_invalidated=True)
                        db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),row[0]))
                if candidate.get('snapshot') and candidate.get('requirements_revision') != current['requirements_revision']:
                    candidate.update(status='DETAIL_READY', result_invalidated=True)
                    db.execute('UPDATE purchase_goal_candidates SET requirements_revision=?,payload=? WHERE id=?',
                        (current['requirements_revision'],json.dumps(candidate),row[0]))
                if reuse and not candidate.get('snapshot') and (scope(current,candidate) or {}).get('status')!='MISMATCH':
                    from .goal_freshness import discovery_limit
                    if current['detail_count'] < discovery_limit(current):
                        current['detail_count'] += 1
                        self.repo.enqueue(db,current,'DETAIL',['conditions',job['job_id'],row[0]],candidate_id=row[0])
            if reuse:
                self.repo.enqueue(db,current,'RANK',['conditions',job['job_id']])
        self.repo.finish(job, apply)

    def refine(self, job, goal):
        from .goal_working_memory import GoalWorkspace
        from .goal_planner import validate_criteria_review
        goal = {**goal,'goal_working_memory':GoalWorkspace(self.repo).read(goal['owner_id'],goal['goal_id'],role='goal',persist=True)}
        packet = messages(goal,goal.get('preference_context',[]))
        output = GoalModel(self.goal_model,self.repo,job,'goal').complete(packet)
        plan,intent = validate_criteria_review(output.data,goal)
        def apply(db,current):
            current.update(intent=intent, requirements=intent['requirements'],criteria_reviewed=True,
                plan={**plan,'queries':[current['search_query']]},last_error=None,
                phase='NEEDS_INPUT' if plan['clarifications'] else 'INVESTIGATING')
            self.repo.enqueue(db,current,'RANK',['criteria',job['job_id']])
        self.repo.finish(job,apply)

    def prepare_catalog(self, job, goal):
        if not self.sources or not getattr(self.sources, 'rag_url', '') or goal.get('catalog_attempted'):
            return
        with self.repo.locked_goal(goal['goal_id']) as db:
            current = self.repo.get(goal['owner_id'], goal['goal_id'], db)
            if not self.repo.live(db, job) or current['search_count'] >= current['limits']['search_requests']:
                return
            current.update(catalog_attempted=True, search_count=current['search_count'] + 1)
            self.repo.write(db, current)
        try:
            response = self.sources.search_knowledge(goal['request'][:300], goal['category'])
        except Exception as error:
            response = {'sources': [], 'error_type': type(error).__name__}
        with self.repo.locked_goal(goal['goal_id']) as db:
            if self.repo.live(db, job):
                current = self.repo.get(goal['owner_id'], goal['goal_id'], db)
                current.update(model_guidance=response.get('sources', [])[:4], catalog_receipt=response)
                self.repo.write(db, current)

    def search(self, job, goal):
        result = self.market.search(job['payload']['query'], country=goal['delivery_country'],
            postal_code=goal['delivery_postal_code'], limit=20, offset=job['payload'].get('offset', 0))
        def apply(db, goal):
            goal.setdefault('search_receipts', []).append(result)
            existing = sum(not goal.get('search_query') or json.loads(r[0]).get('search_query')==job['payload']['query'] for r in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=?',(goal['goal_id'],)))
            summaries = sorted(result['items'], key=lambda r: priority(goal, {'summary': r})[0])
            for item in summaries:
                item_id = item.get('itemId')
                if not isinstance(item_id, str):
                    continue
                identity = 'gc_' + digest([goal['goal_id'], item_id])[:32]
                prior = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=?', (identity,)).fetchone()
                if prior:
                    previous = json.loads(prior[0])
                    if previous.get('search_query') == job['payload']['query']:
                        continue
                elif existing >= 40:
                    continue
                candidate = {**(json.loads(prior[0]) if prior else {}),'candidate_id': identity, 'goal_id': goal['goal_id'], 'item_id': item_id,
                    'title': str(item.get('title', item_id))[:500], 'url': item.get('itemWebUrl', ''), 'version': 1,
                    'summary': item, 'case_id': None, 'status': 'DISCOVERED', 'result_invalidated': True,
                    'source_mode': self.market.item_source_mode(item_id) if hasattr(self.market, 'item_source_mode') else getattr(self.market, 'source_mode', 'synthetic' if goal['is_simulated'] else 'live_marketplace'),
                    'requirements_revision': goal['requirements_revision'], 'discovered_at':result['fetched_at'],
                    'search_query':job['payload']['query']}
                if prior:
                    candidate.update(version=previous['version']+1,case_id=previous.get('case_id'),requirements_revision=previous['requirements_revision'])
                from .goal_scope import scope
                match = scope(goal,candidate)
                if match and match['status'] == 'MISMATCH':
                    candidate.update(status='OUT_OF_SCOPE',exclusion_reason=match['reason'])
                db.execute('INSERT INTO purchase_goal_candidates VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET requirements_revision=excluded.requirements_revision,payload=excluded.payload',
                    (identity, goal['goal_id'], candidate.get('case_id'), candidate['requirements_revision'], json.dumps(candidate)))
                existing += int(not prior or bool(goal.get('search_query') and previous.get('search_query')!=job['payload']['query']))
                from .goal_freshness import discovery_limit
                if candidate['status'] != 'OUT_OF_SCOPE' and goal['detail_count'] < discovery_limit(goal):
                    goal['detail_count'] += 1
                    self.repo.enqueue(db, goal, 'DETAIL', [identity, job['job_id']], candidate_id=identity)
            if result.get('next_offset') is not None and existing < 40 and goal['search_count'] < goal['limits']['search_requests']:
                goal['search_count'] += 1
                self.repo.enqueue(db, goal, 'SEARCH', [job['job_id'], result['next_offset']],
                    payload={'query': job['payload']['query'], 'offset': result['next_offset']})
            goal.update(phase='INVESTIGATING', last_error=None, next_due=time.time() + 21600)
            if result['items'] and goal.get('search_query') and not goal.get('criteria_reviewed') and self.goal_model.settings.configured:
                self.repo.enqueue(db,goal,'REFINE','criteria')
            self.repo.enqueue(db, goal, 'RANK', job['job_id'])
        self.repo.finish(job, apply)

    def detail(self, job, goal):
        candidate = self.repo.candidate(goal['owner_id'], goal['goal_id'], job['candidate_id'])
        try:
            snapshot = self.market.detail(candidate['item_id'])
        except EbayError as error:
            if error.code != 'ebay_item_unavailable':
                raise
            snapshot = copy.deepcopy(candidate.get('snapshot') or {'item': {}})
            snapshot['item']['unavailable_reason'] = 'eBay can no longer return this listing or selected variant; it is unavailable for investigation.'
            snapshot.update(fetched_at=now(), availability_error={'code':error.code,'status':error.status})
        # Parse the marketplace response before entering the write transaction.
        from .goal_listing_assessment import listing_claims
        listing_claims({**candidate, 'snapshot': snapshot})
        def apply(db, goal):
            row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=?', (candidate['candidate_id'],)).fetchone()
            current = json.loads(row[0])
            unchanged = digest(current.get('snapshot', {}).get('item')) == digest(snapshot['item'])
            from .goal_listing_assessment import assess_listing, VERSION
            reusable = (unchanged and current.get('result_fresh') and not current.get('evidence_pending')
                and current['requirements_revision'] == goal['requirements_revision']
                and (current.get('listing_assessment') or {}).get('version') == VERSION)
            from .goal_negotiation import refresh_price
            refresh_price(goal, current, snapshot)
            current.update(snapshot=snapshot, status='UNAVAILABLE' if snapshot['item'].get('unavailable_reason') else current['status'] if reusable else 'DETAIL_READY',
                result_invalidated=not reusable, version=current['version'] if unchanged else current['version'] + 1)
            current['listing_assessment'] = assess_listing(goal, current)
            current['updated_at'] = now()
            if snapshot.get('raw', {}).get('itemWebUrl'):
                current['url'] = snapshot['raw']['itemWebUrl']
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(current), current['candidate_id']))
            if snapshot['item'].get('unavailable_reason'):
                self.stop_unavailable(db, goal, current, job)
            elif job['payload'].get('resume_investigation') is not None:
                current['status']='INVESTIGATING'
                db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(current),current['candidate_id']))
                self.repo.enqueue(db,goal,'INVESTIGATE',['availability-checked',job['job_id']],candidate_id=current['candidate_id'],payload=job['payload']['resume_investigation'])
            if not unchanged or snapshot['item'].get('unavailable_reason'):
                goal['recommendations'] = [c for c in goal['recommendations'] if c != current['candidate_id']]
            self.repo.enqueue(db, goal, 'RANK', job['job_id'])
        self.repo.finish(job, apply)

    def stop_unavailable(self, db, goal, candidate, job):
        candidate.update(status='UNAVAILABLE',result_invalidated=True,result_fresh=False,version=candidate['version']+1,
            exclusion_reason=candidate['snapshot']['item']['unavailable_reason'],updated_at=now())
        db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),candidate['candidate_id']))
        db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED',lease_until=0 WHERE candidate_id=? AND id<>? AND status IN ('QUEUED','RUNNING')",(candidate['candidate_id'],job['job_id']))
        if candidate.get('case_id'):
            db.execute("UPDATE research_jobs SET status='CANCELLED',lease_until=0 WHERE case_id=? AND status IN ('QUEUED','RUNNING')",(candidate['case_id'],))
        goal['recommendations']=[c for c in goal['recommendations'] if c!=candidate['candidate_id']]
        self.repo.notice(db,goal,'listing-unavailable:'+candidate['candidate_id'],'A listing is no longer available. Its recommendation and pending investigation were stopped; saved evidence remains available.')
        self.aggregate(db,goal,exclude_job=job['job_id'])

    def rank(self, job, goal):
        # Score the current snapshot without holding the purchase lock. The writer
        # rechecks both inputs and always evaluates time-sensitive quotes in place.
        prepared = {}
        base_revision = goal['revision']
        if goal.get('intent'):
            for row in self.repo.candidates(goal['owner_id'], goal['goal_id']):
                if row['status'] in ('DETAIL_READY', 'ANALYSIS_PAUSED') and not row.get('checkout_total'):
                    prepared[row['candidate_id']] = (row, priority(goal, row))
        def apply(db, goal):
            if not goal.get('intent'):
                return
            if db.execute("SELECT 1 FROM purchase_goal_jobs WHERE goal_id=? AND requirements_revision=? AND kind IN ('SEARCH','DETAIL','REFINE') AND status IN ('QUEUED','RUNNING')", (goal['goal_id'], goal['requirements_revision'])).fetchone():
                return
            if (goal.get('plan') or {}).get('clarifications'):
                goal['phase']='NEEDS_INPUT'
                return
            if goal.get('requires_criteria_review') and not goal.get('criteria_reviewed') and self.goal_model.settings.configured and db.execute(
                    'SELECT 1 FROM purchase_goal_candidates WHERE goal_id=?',(goal['goal_id'],)).fetchone():
                goal.update(phase='NEEDS_ATTENTION',last_error=goal.get('last_error') or 'criteria_review_incomplete')
                return
            candidates = [json.loads(r[0]) for r in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=?', (goal['goal_id'],))]
            ready = []
            for candidate in candidates:
                if candidate['status'] not in ('DETAIL_READY','ANALYSIS_PAUSED'):
                    continue
                from .goal_review import exclusion
                reason = exclusion(goal, candidate)
                if reason:
                    candidate.pop('daily_resume_pending',None)
                    candidate.update(status='REJECTED', exclusion_reason=reason, requirements_revision=goal['requirements_revision'])
                    db.execute('UPDATE purchase_goal_candidates SET requirements_revision=?,payload=? WHERE id=?',
                        (goal['requirements_revision'], json.dumps(candidate), candidate['candidate_id']))
                    continue
                ready.append(candidate)
            for candidate in ready:
                saved = prepared.get(candidate['candidate_id'])
                if saved and goal['revision'] == base_revision and saved[0] == candidate:
                    key, reasons, comparison = saved[1]
                else:
                    key, reasons, comparison = priority(goal, candidate)
                changes = dict(priority=list(key), priority_reasons=reasons, comparison=comparison)
                if 'exclusion_reason' not in candidate and all(candidate.get(k) == v for k, v in changes.items()):
                    continue
                candidate.pop('exclusion_reason', None)
                candidate.update(changes)
                db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate['candidate_id']))
            configured = all(m.settings.provider != 'offline' and m.settings.configured for m in (self.planner_model,self.reviewer_model)) and (
                not goal.get('requires_criteria_review') or goal.get('criteria_reviewed'))
            if ready and not configured:
                for candidate in ready:
                    candidate.update(status='ANALYSIS_PAUSED', analysis_reason='model_not_enabled')
                    db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate),candidate['candidate_id']))
                goal.update(phase='NEEDS_ATTENTION', last_error='investigation_model_not_enabled')
                return
            ready.sort(key=lambda c: c['priority'])
            if hasattr(self.planner_model,'allows_candidate'):
                ready = [c for c in ready if self.planner_model.allows_candidate(goal['goal_id'],c['candidate_id'])]
            if os.getenv('IBB_GOAL_AUTO_INVESTIGATE','1')=='0':
                ready=[c for c in ready if c.get('case_id') or (c.get('user_feedback') or {}).get('decision')=='deeper']
            current = [c for c in candidates if c.get('case_id') and c['requirements_revision'] == goal['requirements_revision']]
            slots = max(0, goal['limits']['investigations'] - len(self.repo.admitted(db, goal)))
            running = sum(c['status'] in ('INVESTIGATING', 'QUEUED', 'RESEARCHING', 'NEEDS_CONTINUATION') for c in candidates)
            capacity = max(0, goal['limits'].get('parallel_investigations', 2) - running)
            from .goal_allocation import allocate
            selected = allocate(goal, ready, candidates, slots, capacity)
            for candidate, allocation_reason in selected:
                candidate.setdefault('allocation_reason', allocation_reason)
                self.repo.admit(db, goal, candidate)
                candidate.update(status='INVESTIGATING', requirements_revision=goal['requirements_revision'])
                resume_case = candidate.pop('daily_resume_pending',False)
                db.execute('UPDATE purchase_goal_candidates SET requirements_revision=?,payload=? WHERE id=?',
                    (goal['requirements_revision'], json.dumps(candidate), candidate['candidate_id']))
                self.repo.enqueue(db, goal, 'INVESTIGATE', [job['job_id'], candidate['candidate_id'], candidate['version']], candidate_id=candidate['candidate_id'],payload={'resume_case':True} if resume_case else None)
            actionable = bool(allocate(goal, ready, candidates, 1, capacity)) if capacity else False
            if ready and not selected and slots == 0 and capacity and actionable:
                self.repo.notice(db, goal, 'investigation_allowance', 'The candidate investigation allowance is exhausted. Promising uninvestigated candidates remain saved; expanding the allowance requires your explicit choice.')
                goal.update(phase='NEEDS_ATTENTION', last_error='goal_investigation_budget_exhausted')
            elif goal.get('last_error') == 'goal_investigation_budget_exhausted' and not actionable:
                goal.update(phase='WAITING', last_error=None)
            viable = any(c['status'] not in ('REJECTED', 'UNAVAILABLE', 'OUT_OF_SCOPE')
                and (c.get('result') or {}).get('suitability') != 'UNSUITABLE' for c in candidates)
            if not ready and not viable:
                goal.update(phase='NO_MATCH_IN_SEARCHED_SCOPE')
                self.repo.notice(db, goal, 'no_match', 'No qualifying candidate in the searched scope. You can change the requirements or add a listing.')
            elif viable and goal['phase'] == 'NO_MATCH_IN_SEARCHED_SCOPE':
                goal['phase'] = 'INVESTIGATING'
            self.aggregate(db, goal, exclude_job=job['job_id'])
        self.repo.finish(job, apply)

    def case(self, job, goal, candidate):
        from .goal_checkout import case_intent, checked_quote
        from .goal_listing_assessment import seed_evidence, VERSION
        engine = self.engine(job)
        intent = case_intent(goal)
        from .goal_exceptions import requirements,active
        intent['requirements']=requirements(goal,candidate)
        exceptions=active(goal,candidate)
        if exceptions:
            quotes='; '.join(e['confirmation_text'] for e in exceptions)+'; Review listing photos for disclosed wear or scratches; ask for close-ups if their severity is unclear.'
            intent['use']=intent['use'][:max(0,1498-len(quotes))]+'; '+quotes
        checkout_id = candidate['checkout_total']['evidence_id'] if checked_quote(goal, candidate) else None
        if candidate.get('case_id'):
            record = engine.repo.get(candidate['case_id'])
            negotiation = candidate.get('negotiation') or {}
            from .goal_negotiation import current
            negotiation = negotiation if current(goal, candidate) else {}
            if record.get('seller_negotiation', {}) != negotiation:
                with self.repo.store.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    db.lock('research-case', record['case_id'])
                    record = engine.repo.get(record['case_id'])
                    record['seller_negotiation'] = copy.deepcopy(negotiation)
                    engine.repo._write(db, record)
            if record['limits']['model_requests']<goal['limits']['model_requests']:
                with self.repo.store.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    db.lock('research-case',record['case_id'])
                    record=engine.repo.get(record['case_id'])
                    record['limits']['model_requests']=goal['limits']['model_requests']
                    engine.repo._write(db,record)
            scope_changed = (goal['budget_scope'] == 'all_in' and record.get('purchase_goal_budget_scope') != 'all_in'
                or record.get('price_evidence_scopes', {}) != candidate.get('price_evidence_scopes', {})
                or record.get('active_checkout_evidence_id') != checkout_id)
            if record.get('intent')!=intent or record.get('purchase_goal_requirements_revision') != goal['requirements_revision'] or record.get('purchase_goal_snapshot') != digest(candidate['snapshot']['item']) or scope_changed or record.get('listing_assessment_version') != VERSION:
                with self.repo.store.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    db.lock('research-case', record['case_id'])
                    record = engine.repo.get(record['case_id'])
                    prior_revision = record['revision']
                    if job['payload'].get('evidence') and job['payload']['case_revision'] != prior_revision:
                        raise ValueError('candidate_input_changed_before_rebase')
                    from .investigation_questions import archive_questions
                    archive_questions(record)
                    record.update(intent=intent, revision=record['revision'] + 1, turn=0, checks={}, assertions=[],
                        purchase_goal_exceptions=exceptions,
                        assumptions={}, pending_tasks=[], result_fresh=False, review_pending=False, status='QUEUED',
                        purchase_goal_requirements_revision=goal['requirements_revision'], purchase_goal_budget_scope=goal['budget_scope'],
                        active_checkout_evidence_id=checkout_id,
                        price_evidence_scopes=candidate.get('price_evidence_scopes', {}))
                    record['purchase_goal_snapshot'] = digest(candidate['snapshot']['item'])
                    record['listing_assessment_version'] = VERSION
                    record['evidence'] = [e for e in record['evidence'] if not e['evidence_id'].startswith('listing_')] + seed_evidence(candidate)
                    record['listing_evidence_ids'] = [e['evidence_id'] for e in seed_evidence(candidate)]
                    item = candidate['snapshot']['item']
                    total = snapshot_total(candidate['snapshot'])
                    record['product']['description'] = item['description'][:10000]
                    if total is not None:
                        previous = [e['evidence_id'] for e in record['evidence'] if e['attribute'] == 'total_price_usd' and e['kind'] == 'seller_statement']
                        price = {'evidence_id': 'platform-price-' + candidate['snapshot']['sha256'][:20], 'attribute': 'total_price_usd',
                            'value': total / 100, 'kind': 'seller_statement', 'text': 'Platform listed item plus shipping before tax: USD ' + str(total / 100),
                            'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted', 'supersedes': previous}
                        if price['evidence_id'] not in previous:
                            record['evidence'].append(price)
                    for key in ('plan_scope', 'evidence_review_candidate', 'evidence_review_transition', 'review_feedback', 'last_effective_decision'):
                        record.pop(key, None)
                    record['input_fingerprint'] = digest({k: record[k] for k in ('intent', 'product', 'evidence', 'context')})
                    db.execute("UPDATE research_jobs SET status='CANCELLED',lease_until=0 WHERE case_id=? AND status IN ('QUEUED','RUNNING')", (record['case_id'],))
                    if job['payload'].get('evidence'):
                        record['goal_rebase_receipt'] = {'job_id': job['job_id'], 'event_id': job['payload']['event_id'],
                            'from_revision': prior_revision, 'to_revision': record['revision']}
                    engine.repo._write(db, record)
                    engine.repo._queue(db, record, 'goal-rebase:' + str(goal['requirements_revision']))
                    record['_goal_rebased_from'] = prior_revision
            saved_rebase = record.get('goal_rebase_receipt', {})
            if (job['payload'].get('evidence') and saved_rebase.get('job_id') == job['job_id']
                    and saved_rebase.get('event_id') == job['payload']['event_id']
                    and saved_rebase.get('from_revision') == job['payload']['case_revision']
                    and saved_rebase.get('to_revision') == record['revision']):
                record['_goal_rebased_from'] = saved_rebase['from_revision']
            return engine, record
        snapshot = candidate['snapshot']
        with self.repo.locked_goal(goal['goal_id']) as db:
            if not self.repo.live(db, job):
                raise ValueError('stale_goal_job')
            row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=?', (candidate['candidate_id'],)).fetchone()
            candidate = json.loads(row[0])
            self.repo.admit(db, goal, candidate)
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate['candidate_id']))
        item = snapshot['item']
        total = snapshot_total(snapshot)
        price_text = '\nPlatform listed item price plus known shipping before tax: USD ' + str(total / 100) if total is not None else '\nDelivered price is unknown.'
        money=lambda value:value['currency']+' '+format(value['amount_minor']/100,'.2f') if value else 'unknown'
        facts=item['listing_facts']
        price_context='Listing price components before tax: item '+money(facts.get('item_price'))+'; shipping '+money(facts.get('shipping_price'))+'; sale type '+facts.get('sale_type','unknown')+'.'
        product = Product(title=item['title'], category=goal['category'], model=item['listing_facts'].get('model') or '',
            subject=candidate['item_id'], description=(price_context+price_text+'\n'+item['description'])[:10000], listing_url=candidate['url'])
        evidence = copy.deepcopy(candidate.get('seed_evidence', [])) + seed_evidence(candidate)
        if total is not None:
            evidence.append({'evidence_id': 'platform-price-' + snapshot['sha256'][:20], 'attribute': 'total_price_usd', 'value': total / 100,
                'kind': 'seller_statement', 'text': price_text.strip(), 'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted'})
        record = engine.repo.create({'product': product.model_dump(), 'intent': intent, 'evidence': evidence,
            'is_simulated': goal['is_simulated'], 'initial_retrieval': True}, 'purchase-goal-candidate:' + candidate['candidate_id'],
            limits={'model_requests': goal['limits']['model_requests'], 'search_requests': 4, 'read_requests': 6, 'turns': 12},
            metadata={'purchase_goal_id': goal['goal_id'], 'purchase_goal_owner': goal['owner_id'],
                'seller_negotiation': copy.deepcopy(candidate.get('negotiation') or {}),
                'purchase_goal_budget_scope': goal['budget_scope'], 'price_evidence_scopes': candidate.get('price_evidence_scopes', {}),
                'active_checkout_evidence_id': checkout_id,
                'purchase_goal_requirements_revision': goal['requirements_revision'], 'purchase_goal_snapshot': digest(snapshot['item']),
                'purchase_goal_exceptions':exceptions,
                'listing_assessment_version': VERSION, 'listing_evidence_ids': [e['evidence_id'] for e in seed_evidence(candidate)]})
        with self.repo.locked_goal(goal['goal_id']) as db:
            if not self.repo.live(db, job):
                return engine, record
            row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=?', (candidate['candidate_id'],)).fetchone()
            value = json.loads(row[0])
            value['case_id'] = record['case_id']
            db.execute('UPDATE purchase_goal_candidates SET case_id=?,payload=? WHERE id=?', (record['case_id'], json.dumps(value), candidate['candidate_id']))
        return engine, record

    def investigate(self, job, goal):
        candidate = self.repo.candidate(goal['owner_id'], goal['goal_id'], job['candidate_id'])
        if candidate.get('status')=='UNAVAILABLE' or (candidate.get('snapshot') or {}).get('item',{}).get('unavailable_reason'):
            self.repo.finish(job,lambda db,current:self.stop_unavailable(db,current,candidate,job))
            return
        try:
            age=time.time()-datetime.fromisoformat(candidate['snapshot']['fetched_at'].replace('Z','+00:00')).timestamp()
        except (KeyError,ValueError,TypeError):
            age=float('inf')
        if not 0<=age<300 or candidate.get('status')=='DETAIL_FAILED':
            def refresh(db,current):
                candidate.update(result_invalidated=True,version=candidate['version']+1,status='CHECKING_AVAILABILITY')
                current['recommendations']=[c for c in current['recommendations'] if c!=candidate['candidate_id']]
                if current['detail_count']>=current['limits']['candidate_details']:
                    candidate.update(status='ANALYSIS_PAUSED',analysis_reason='availability_refresh_allowance_exhausted')
                    current.update(phase='NEEDS_ATTENTION',last_error='goal_detail_budget_exhausted')
                else:
                    current['detail_count']+=1
                    self.repo.enqueue(db,current,'DETAIL',['before-investigation',job['job_id']],candidate_id=candidate['candidate_id'],payload={'resume_investigation':job['payload']})
                db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?',(json.dumps(candidate),candidate['candidate_id']))
            self.repo.finish(job,refresh)
            return
        engine, record = self.case(job, goal, candidate)
        if job['payload'].get('evidence'):
            expected = job['payload']['case_revision']
            if record.get('_goal_rebased_from') == expected:
                expected = record['revision']
            record = engine.repo.evidence(record['case_id'], expected, job['payload']['event_id'], job['payload']['evidence'])
        if record['status'] == 'NEEDS_CONTINUATION' or job['payload'].get('resume_case') and record['status'] not in ('QUEUED','RESEARCHING','COMPLETE'):
            not_dispatched = job['payload'].get('resume_case') and record.get('last_error') in (
                'goal_model_budget_exhausted', 'goal_review_request_reserved', 'daily_goal_model_budget_exhausted', 'model_provider_backoff', 'architecture_provider_budget_exhausted')
            record = engine.repo.resume(record['case_id'], record['revision'], job['job_id'], retry_not_dispatched=bool(not_dispatched))
        child = engine.repo.claim(self.owner, only_case=record['case_id'])
        if child:
            stopped = threading.Event()
            def renew_child():
                while not stopped.wait(20):
                    if not engine.repo.heartbeat(child):
                        break
            thread = threading.Thread(target=renew_child, daemon=True)
            thread.start()
            try:
                from .goal_checkout import checked_quote
                ceiling = price_ceiling(goal['intent'])
                over_checkout = (goal['budget_scope'] == 'all_in' and checked_quote(goal, candidate)
                    and ceiling is not None and candidate['checkout_total']['amount_minor'] > round(ceiling * 100))
                if over_checkout:
                    from .investigator import assess
                    from .investigation_reconciliation import ensure_requirements
                    ensure_requirements(record)
                    result = assess(record)
                    over_checkout = any(c['attribute'] == 'total_price_usd' and c['requirement_status'] == 'UNMET'
                        and candidate['checkout_total']['evidence_id'] in c['evidence_ids'] for c in result['findings'])
                if over_checkout:
                    record.update(result={**result, 'coverage_reviewed': False, 'as_of_input': record['input_fingerprint']},
                        result_fresh=True, status='COMPLETE', review_pending=False, last_error=None, decision_origin='controller_hard_price_exclusion')
                    engine.repo.save(child, record, done=True)
                else:
                    engine.execute(child, request_limit=1, can_continue=lambda: self.repo.is_live(job))
            finally:
                stopped.set()
                thread.join(timeout=1)
        current = engine.repo.get(record['case_id'])
        recover_child = False
        if not child and current['status'] in ('QUEUED', 'RESEARCHING'):
            with self.repo.store.connect() as db:
                recover_child = bool(db.execute("SELECT 1 FROM research_jobs WHERE case_id=? AND status='QUEUED'",
                    (record['case_id'],)).fetchone())
        if child:
            with self.repo.store.connect() as db:
                pending = db.execute('SELECT status,lease_until FROM research_jobs WHERE id=?', (child['execution_id'],)).fetchone()
                recover_child = bool(pending and pending[0] == 'RUNNING' and pending[1] <= db.clock())
        def apply(db, goal):
            row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=?', (candidate['candidate_id'],)).fetchone()
            value = json.loads(row[0])
            from .goal_value import reviewed_values
            value['reviewed_value_facts'] = reviewed_values(current, value['snapshot'])
            value.update(status=current['status'], result_invalidated=False, evidence_pending=False,
                requirements_revision=goal['requirements_revision'], result=current.get('result'),
                result_fresh=current['result_fresh'], case_revision=current['revision'])
            value['updated_at'] = now()
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(value), value['candidate_id']))
            if recover_child:
                self.repo.enqueue(db, goal, 'INVESTIGATE', ['child-lease-recovery', job['job_id']], candidate_id=value['candidate_id'])
            elif current['status'] == 'NEEDS_CONTINUATION':
                self.repo.enqueue(db, goal, 'INVESTIGATE', [job['job_id'], current['turn']], candidate_id=value['candidate_id'])
            elif current['status'] in ('MODEL_UNAVAILABLE', 'BUDGET_EXHAUSTED', 'NEEDS_REVIEW', 'RESPONSE_INCOMPLETE'):
                goal.update(phase='NEEDS_ATTENTION')
                self.repo.notice(db, goal, 'candidate_attention:' + value['candidate_id'], 'A candidate needs attention; saved evidence is retained.')
            self.aggregate(db, goal, exclude_job=job['job_id'])
            self.repo.enqueue(db, goal, 'RANK', ['after-investigation', job['job_id']])
        self.repo.finish(job, apply)

    def aggregate(self, db, goal, *, exclude_job=''):
        candidates = [json.loads(r[0]) for r in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=?', (goal['goal_id'],))]
        suitable = []
        for c in candidates:
            result = c.get('result') or {}
            if self.eligible(goal, c):
                suitable.append(c)
        from .goal_value import comparison_key
        for candidate in suitable:
            _, details = comparison_key(goal, candidate, verified=True)
            candidate['value_comparison'] = details
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate['candidate_id']))
        suitable.sort(key=lambda c: (comparison_key(goal, c, verified=True)[0], priority(goal, c)[0]))
        previous = goal['recommendations']
        goal['recommendations'] = [c['candidate_id'] for c in suitable]
        if suitable:
            goal['phase'] = 'DECISION_READY'
            if previous != goal['recommendations']:
                self.repo.notice(db, goal, 'recommendation:' + digest(goal['recommendations']), 'Reviewed candidates are ready to compare. Prices are snapshots; checkout remains your decision.')
        elif goal['phase'] not in ('NEEDS_ATTENTION', 'NEEDS_INPUT', 'PLANNING', 'DISCOVERING', 'NO_MATCH_IN_SEARCHED_SCOPE'):
            active = db.execute("SELECT 1 FROM purchase_goal_jobs WHERE goal_id=? AND id<>? AND status IN ('QUEUED','RUNNING')", (goal['goal_id'], exclude_job)).fetchone()
            goal['phase'] = 'INVESTIGATING' if active else 'WAITING'

    @staticmethod
    def eligible(goal, candidate):
        result = candidate.get('result') or {}
        snapshot = candidate.get('snapshot') or {}
        if (goal.get('lifecycle') != 'OPEN' or candidate.get('result_invalidated') or not candidate.get('result_fresh')
                or candidate.get('requirements_revision') != goal.get('requirements_revision') or result.get('suitability') != 'SUITABLE'
                or not result.get('coverage_reviewed') or not snapshot or snapshot['item'].get('unavailable_reason')):
            return False
        if goal.get('deadline_at') and datetime.fromisoformat(goal['deadline_at'].replace('Z', '+00:00')).timestamp() <= time.time():
            return False
        from .goal_negotiation import price_pending
        if price_pending(goal, candidate):
            return False
        from .goal_conditions import review_conditions
        if review_conditions(goal):
            return False
        if goal.get('requires_criteria_review') and not goal.get('criteria_reviewed'):
            return False
        from .goal_scope import scope
        match = scope(goal,candidate)
        if match and match['status'] != 'MATCH':
            return False
        from .goal_review import exclusion
        if exclusion(goal, candidate):
            return False
        try:
            age = time.time() - datetime.fromisoformat(snapshot['fetched_at'].replace('Z', '+00:00')).timestamp()
        except (ValueError, KeyError):
            return False
        if not 0 <= age <= 3600:
            return False
        total = snapshot_total(snapshot)
        from contracts.conditions import matches
        prices = [r for r in goal['intent']['requirements'] if r['attribute']=='total_price_usd']
        if not prices:
            return True
        if goal['budget_scope'] == 'all_in':
            from .goal_checkout import checked_quote
            quote = candidate.get('checkout_total') or {}
            findings = result.get('findings', [])
            return (checked_quote(goal, candidate) and all(matches(quote['amount_minor']/100,r) for r in prices)
                and any(c['attribute'] == 'total_price_usd' and c.get('requirement_status') == 'MET'
                    and quote['evidence_id'] in c.get('evidence_ids', []) for c in findings))
        return total is not None and all(matches(total/100,r) for r in prices)
