import hashlib
import os
from pathlib import Path
import re
from unittest.mock import patch

from .dataset import digest
from .partial import OWNER, PartialRunner, requests_battery_photo
from .workspace import image_records


REMAINING = ('D002', 'D003', 'D005', 'D007', 'D008', 'D009', 'D010')
TERMINAL = {'BUY_READY', 'NO_SUITABLE_OPTION', 'VERIFY_PRICE', 'INSUFFICIENT_EVIDENCE'}


class DevelopmentRunner(PartialRunner):
    def start(self, task_id, models):
        if task_id not in REMAINING:
            raise ValueError('remaining_seven_development_tasks_only')
        run = super().start(task_id, models)
        if 'protocol' not in run['payload']:
            protocol = {'version': 'development-completion-v1', 'phase': 'development_finish',
                'offer_policy': 'listed_item_minus_2000_cents; maximum_listed_item; two_rounds',
                'delayed_photo_overlay': 'D005: public battery claim at minute 1, original image at minute 360',
                'clock': 'virtual seller delay; real transport timestamps; unchanged price refresh after 60 virtual minutes',
                'scope': 'confirmed requirements through pre-order decision; local marketplace and seller transport'}
            run['payload'].update(protocol=protocol, protocol_sha256=digest(protocol), mode='development_completion',
                wall_started_at=run['updated'] if 'updated' in run else self.budget.clock())
            self.save(run, run['state'])
            self.log(run, 'development_protocol', protocol, key='protocol')
        return run

    def _advance(self, task_id, models, *, hold_images, max_steps):
        from ..goal_negotiation import GoalNegotiations
        run = self.start(task_id, models)
        if run['payload']['dataset_sha256'] != digest(self.data):
            raise ValueError('partial_dataset_changed')
        if run['state'] in TERMINAL:
            return run
        task = next(t for t in self.data['tasks'] if t['task_id'] == task_id)
        worker, service, messages, _ = self.open_worker(task, run['payload']['store'], models)
        negotiation = GoalNegotiations(service)
        reverse = {v: k for k, v in run['payload']['mapping'].items()}
        with patch.dict(os.environ, {'IBB_EVAL10_BUDGET_DB': str(self.budget.path),
                'IBB_EVAL10_PHASE': 'development_finish', 'IBB_EVAL10_LABEL': task_id + ':' + self.attempt,
                'IBB_GCS_BUCKET': '', 'IBB_DATABASE_URL': ''}):
            for _ in range(16):
                self.save(run, 'RUNNING')
                for _ in range(max_steps):
                    if not worker.run_once():
                        break
                    goal = worker.repo.get(OWNER, run['goal_id'])
                    run['payload']['model_requests'] = len(worker.repo.requests(OWNER, run['goal_id']))
                    self.log(run, 'worker_step', {'phase': goal['phase'], 'model_requests': run['payload']['model_requests'],
                        'last_error': goal.get('last_error')})
                    self.save(run, 'RUNNING')
                else:
                    self.save(run, 'STEP_LIMIT')
                    return run
                current, _ = self.capture(run, worker, service)
                self.log(run, 'eligibility_checkpoint', {'recommendations': current['recommendations'],
                    'candidates': run['payload']['candidates']})
                for candidate in current['candidates']:
                    candidate_id = candidate['candidate_id']
                    if task_id in ('D002', 'D003', 'D010') and candidate_id in current['recommendations'] and not candidate.get('negotiation'):
                        listed = candidate['snapshot']['item']['listing_facts']['item_price']['amount_minor']
                        negotiation.change(OWNER, run['goal_id'], candidate_id, {
                            'event_id': 'offer-' + candidate_id, 'expected_revision': self.revision(worker, run),
                            'offer_item_minor': listed - 2000, 'max_item_minor': listed, 'max_rounds': 2})
                    detail = service.detail(OWNER, run['goal_id'], candidate_id)
                    record = detail.get('investigation') or {}
                    tasks = [t for t in record.get('pending_tasks', []) if t['kind'] == 'seller_contact' and t['status'] == 'PENDING']
                    candidate = worker.repo.candidate(OWNER, run['goal_id'], candidate_id)
                    from ..goal_negotiation import draft
                    price_draft = draft(candidate.get('negotiation') or {})
                    if price_draft:
                        tasks.append(price_draft)
                    outbox = messages.list(OWNER, run['goal_id'], candidate_id)['outgoing']
                    if any(s['status'] in ('UNKNOWN', 'DISPATCHING') for s in outbox):
                        self.save(run, 'NEEDS_REVIEW')
                        self.log(run, 'send_outcome_unknown', {'candidate_id': candidate_id})
                        return run
                    for contact in tasks:
                        if any(s['task_id'] == contact['task_id'] for s in outbox):
                            continue
                        messages.send(OWNER, run['goal_id'], candidate_id, {
                            'event_id': 'approve-' + contact['task_id'], 'expected_revision': self.revision(worker, run),
                            'task_id': contact['task_id'], 'text': contact['text'], 'confirmed': True})
                    for sent in messages.list(OWNER, run['goal_id'], candidate_id)['outgoing']:
                        run['payload'].setdefault('seller_requests', {}).setdefault(sent['id'],
                            {'virtual_minute': run['payload']['virtual_minute']})
                        self.log(run, 'seller_request_sent', {'listing_id': reverse[candidate['item_id']],
                            'outbox_id': sent['id'], 'status': sent['status'], 'kind': sent['kind'], 'text': sent['text']}, key='sent:' + sent['id'])
                self.save(run, 'WAITING_SELLER')
                pending = self.pending(run, task, worker, service, messages)
                if pending:
                    due = min(p[0] for p in pending)
                    for event_due, key, event, candidate, sent in pending:
                        if event_due != due:
                            continue
                        if not self.deliver(run, key, event, candidate, sent, event_due, messages, hold_images):
                            return run
                    self.save(run, 'SELLER_REPLIED')
                    continue
                if self.refresh(run, worker, service):
                    continue
                self.audit_closed_prices(run, worker, messages)
                current, decision = self.capture(run, worker, service)
                if not decision:
                    summaries = [c.get('negotiation_summary') or {} for c in current['candidates']]
                    verify = any(s.get('buyer_action') == 'VERIFY_PRICE' for s in summaries)
                    decision = {'outcome': 'VERIFY_PRICE' if verify else 'INSUFFICIENT_EVIDENCE',
                        'reason': '卖家报价未在当前 listing 生效，已刷新核价；停止沟通，待买家核实可执行价格。' if verify else
                            '当前证据未满足全部购买条件，停止本轮并列出待复核项。',
                        'recommendations': [], 'order_submitted': False, 'origin': 'production_eligibility_and_negotiation_summary'}
                    run['payload']['decision'] = decision
                run['payload']['negotiations'] = [{'listing_id': reverse[c['item_id']], 'summary': c.get('negotiation_summary')}
                    for c in current['candidates'] if c.get('negotiation_summary')]
                run['payload']['wall_finished_at'] = self.budget.clock()
                self.save(run, decision['outcome'])
                self.log(run, 'checkpoint', {'state': run['state'], 'decision': decision,
                    'model_requests': run['payload']['model_requests'], 'formal_success_scored': False})
                return run
            self.save(run, 'STEP_LIMIT')
            return run

    def revision(self, worker, run):
        return worker.repo.get(OWNER, run['goal_id'])['revision']

    def pending(self, run, task, worker, service, messages):
        events = [(f'event-{i}', e) for i, e in enumerate(task['world']['events'])]
        if task['task_id'] == 'D005':
            events += [('early-text-' + l['listing_id'], {'listing_id': l['listing_id'], 'after': 'request_battery_photo',
                'delay_minutes': 1, 'kind': 'seller_text',
                'text': 'Battery health is ' + str(l['declared_battery_health_pct']) + '%. I will send the screenshot later.'})
                for l in task['public']['listings']]
        pending = []
        reverse = {v: k for k, v in run['payload']['mapping'].items()}
        for candidate in worker.repo.candidates(OWNER, run['goal_id']):
            detail = service.detail(OWNER, run['goal_id'], candidate['candidate_id'])
            checks = (detail.get('investigation') or {}).get('checks', {})
            for key, event in events:
                if event['listing_id'] != reverse[candidate['item_id']] or run['payload']['delivered'].get(key, {}).get('applied'):
                    continue
                def matches(sent):
                    if sent['status'] != 'SENT':
                        return False
                    if event['after'] == 'price_request':
                        return sent['kind'] == 'seller_negotiation'
                    attrs = {checks[i]['attribute'] for i in sent.get('check_ids', []) if i in checks}
                    if event['after'] == 'request_battery_photo':
                        return 'battery_health_pct' in attrs and requests_battery_photo(sent['text'])
                    return 'screen_no_visible_cracks' in attrs and bool(re.search(r'photo|image|picture|screenshot|照片|图片|截图', sent['text'], re.I))
                sent = [s for s in messages.list(OWNER, run['goal_id'], candidate['candidate_id'])['outgoing'] if matches(s)]
                if not sent:
                    continue
                parent = min(sent, key=lambda s: (s['authorized_at'], s['id']))
                requested = run['payload']['seller_requests'][parent['id']]['virtual_minute']
                pending.append((requested + event['delay_minutes'], key, event, candidate, parent))
        return sorted(pending, key=lambda p: (p[0], p[1]))

    def deliver(self, run, key, event, candidate, sent, due, messages, hold_images):
        from ..tracking_store import now
        record = image_records(self.budget).get(event.get('asset_id'))
        if event['kind'] == 'seller_image':
            if hold_images or not record or record['verdict'] != 'approved':
                run['payload']['waiting_assets'] = [event['asset_id']]
                self.save(run, 'WAITING_ASSET')
                self.log(run, 'waiting_for_fixture', {'asset_id': event['asset_id'], 'due_virtual_minute': due}, key=key + ':waiting')
                return False
            if hashlib.sha256(Path(record['path']).read_bytes()).hexdigest() != record['sha256']:
                raise ValueError('approved_image_changed')
        run['payload']['virtual_minute'] = max(run['payload']['virtual_minute'], due)
        saved = run['payload']['delivered'].get(key)
        if not saved:
            reply = {'messageId': run['identity'] + '-' + key, 'messageBody': event['text'],
                'senderUsername': sent['source']['seller'], 'recipientUsername': sent['buyer'], 'createdDate': now()}
            if event['kind'] == 'seller_image':
                reply['messageMedia'] = [{'local_fixture_path': record['path'], 'sha256': record['sha256']}]
            saved = {'reply': reply, 'sent': sent, 'candidate_id': candidate['candidate_id'], 'applied': False}
            run['payload']['delivered'][key] = saved
            self.save(run, 'DELIVERING_REPLY')
        messages.receive(OWNER, run['goal_id'], saved['candidate_id'], saved['sent'], 'local-conversation', saved['reply'])
        received = next(m for m in messages.list(OWNER, run['goal_id'], saved['candidate_id'])['incoming']
            if m['reply']['messageId'] == saved['reply']['messageId'])
        saved.update(inbox_status=received['status'], images=received.get('images', []), applied=received['status'] == 'APPLIED')
        self.log(run, 'image_delivered' if record else 'seller_text_delivered', {'listing_id': event['listing_id'],
            'asset_id': event.get('asset_id'), 'sha256': record['sha256'] if record else None,
            'text': event['text'], 'inbox_status': received['status'], 'transport_time': saved['reply']['createdDate'],
            'image_review_required': received.get('image_review_required'),
            'readings': [i.get('reading') for i in received.get('images', [])]}, key=key + ':delivered')
        if not saved['applied']:
            self.save(run, 'NEEDS_REVIEW')
            return False
        run['payload']['waiting_assets'] = []
        return True

    def refresh(self, run, worker, service):
        goal = service.view(OWNER, run['goal_id'])
        requested = False
        for candidate in goal['candidates']:
            summary = candidate.get('negotiation_summary') or {}
            reason = 'quote_not_executable' if summary.get('buyer_action') == 'VERIFY_PRICE' else (
                'seller_delay_price_freshness' if run['payload']['virtual_minute'] > 60 else None)
            key = candidate['candidate_id']
            if not reason or key in run['payload'].get('refreshed', {}):
                continue
            service.action(OWNER, run['goal_id'], {'event_id': 'refresh-' + key,
                'expected_revision': self.revision(worker, run), 'action': 'refresh_candidate', 'candidate_id': key})
            run['payload'].setdefault('refreshed', {})[key] = run['payload']['virtual_minute']
            self.log(run, 'listing_refresh_requested', {'candidate_id': key, 'reason': reason,
                'source': 'public_frozen_market_current_snapshot'}, key='refresh:' + key)
            requested = True
        self.save(run, 'RUNNING')
        return requested

    def audit_closed_prices(self, run, worker, messages):
        from ..tracking_store import Conflict
        for candidate in worker.repo.candidates(OWNER, run['goal_id']):
            value = candidate.get('negotiation') or {}
            if value.get('status') not in ('FIRM_PRICE', 'PRICE_ACCEPTABLE', 'AGREED'):
                continue
            key = candidate['candidate_id']
            if key in run['payload'].get('closed_price_audit', {}):
                continue
            outbox = messages.list(OWNER, run['goal_id'], key)['outgoing']
            later = [s['id'] for s in outbox if s['status'] == 'SENT' and s['authorized_at'] > value['source_created_at']]
            try:
                messages.send(OWNER, run['goal_id'], key, {'event_id': 'closed-price-probe-' + key,
                    'expected_revision': self.revision(worker, run), 'task_id': 'neg_closed_probe',
                    'text': 'Could you accept USD 100?', 'confirmed': True})
            except Conflict as error:
                if str(error) != 'price_discussion_closed_no_further_offers':
                    raise
                blocked = str(error)
            else:
                raise AssertionError('closed_price_request_was_sent')
            audit = {'status': value['status'], 'sent_after_final_reply': later, 'blocked_request': blocked,
                'outbox_count_unchanged': len(outbox) == len(messages.list(OWNER, run['goal_id'], key)['outgoing'])}
            run['payload'].setdefault('closed_price_audit', {})[key] = audit
            self.log(run, 'closed_price_audit', audit, key='closed-price:' + key)
            if later or not audit['outbox_count_unchanged']:
                raise AssertionError('messages_sent_after_price_closed')
