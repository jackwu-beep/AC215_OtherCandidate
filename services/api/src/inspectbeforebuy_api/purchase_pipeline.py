import json

from contracts.investigation import InvestigationInput

from .agent.tools import digest
from .investigation_store import InvestigationRepository
from .tracking_store import Conflict


def case_id(tracker_id):
    return 'inv_' + digest('purchase-tracker:' + tracker_id)[:32]


def legacy_input(record):
    goals = record['goals']
    requirements = []
    def add(attribute, operator, target, kind='observation', unit=''):
        requirements.append({'requirement_id': 'saved_' + attribute, 'attribute': attribute,
            'operator': operator, 'target': target, 'evidence_kind': kind, 'unit': unit})
    if goals.get('minimum_battery') is not None:
        add('battery_health_pct', 'gte', goals['minimum_battery'],
            'seller_statement' if goals.get('evidence') == 'seller_statement' else 'observation', 'percent')
    for key, attribute, target in [('carrier_unlocked', 'carrier_unlocked', True), ('account_unlocked', 'account_unlocked', True),
            ('fully_working', 'fully_working', True), ('no_cracks', 'visible_crack', False)]:
        if goals.get(key):
            add(attribute, 'eq', target)
    if goals.get('parts', 'any') != 'any':
        add('parts_history', 'eq' if goals['parts'] == 'OEM' else 'known', 'OEM' if goals['parts'] == 'OEM' else None)
    profile = (record.get('buyer_profile') or {}).get('profile') or {}
    mapping = {'model': ('model', 'eq'), 'storage': ('storage_gb', 'gte'), 'battery': ('battery_health_pct', 'gte'),
        'budget': ('total_price_usd_cents', 'lte'), 'carrier': ('carrier_unlocked', 'eq'), 'screen': ('visible_crack', 'eq')}
    for key, criterion in profile.get('requirements', {}).items():
        if key not in mapping or criterion.get('importance') != 'required':
            continue
        attribute, operator = mapping[key]
        target = criterion['target']
        if key == 'carrier':
            target = target == 'unlocked'
        if key == 'screen':
            target = False
        if key == 'budget':
            if target['currency'] != 'USD':
                raise ValueError('saved_budget_currency_not_supported')
            target = target['amount_minor']
        requirements = [r for r in requirements if r['attribute'] != attribute]
        add(attribute, operator, target, unit='percent' if key == 'battery' else '')
    facts = record.get('listing_facts') or {}
    use = 'Assess the actual item for purchase against my saved requirements. '
    if any(r['attribute'] == 'battery_health_pct' and r['evidence_kind'] == 'observation' for r in requirements):
        use += 'Battery Health screenshot of the unit to be sent is required. '
    evidence = []
    for reply in record.get('replies', []):
        if reply.get('message', '').strip():
            evidence.append({'evidence_id': 'saved_reply_' + digest(reply)[:24], 'attribute': 'seller_reply',
                'kind': 'seller_statement', 'text': reply['message'], 'value': None, 'subject': record['listing_id']})
    for image in record.get('images', []):
        if image.get('ocr_text'):
            evidence.append({'evidence_id': 'saved_ocr_' + image['image_id'], 'attribute': 'image_ocr', 'kind': 'observation',
                'text': image['ocr_text'], 'value': None,
                'subject': record['listing_id'] if image.get('association') == 'seller_asserted_unit' else 'unassigned'})
    return {'product': {'title': record['title'], 'description': record['snapshot'].get('description', '')[:10000],
        'model': facts.get('model') or '', 'subject': record['listing_id'],
        'attributes': {'selected_variant': record['variant'], 'saved_goals': json.dumps(goals),
            'saved_profile': json.dumps(profile), 'saved_listing_facts': json.dumps(facts)},
        'listing_url': (record.get('ebay_source') or {}).get('canonical_url') or record['snapshot'].get('url', '')},
        'intent': {'use': use, 'requirements': requirements}, 'evidence': evidence, 'is_simulated': record['is_simulated']}


class PurchasePipeline:
    def __init__(self, store):
        self.store = store
        self.repo = getattr(store, 'investigations', None) or InvestigationRepository(store)

    def linked(self, tracker_id):
        try:
            return self.repo.get(case_id(tracker_id))
        except KeyError:
            return None

    def from_tracker(self, tracker_id):
        old = self.store.get(tracker_id)
        current = self.linked(tracker_id)
        if current:
            self.sync_one(current, old)
            return self.repo.get(current['case_id'])
        metadata = {'legacy_source': {'tracker_id': tracker_id, 'revision': old['revision']}}
        if old.get('ebay_source'):
            metadata['ebay_source'] = {**old['ebay_source'], 'seller': old['seller']}
        return self.repo.create({**legacy_input(old), 'initial_retrieval': True},
            'purchase-tracker:' + tracker_id, metadata=metadata)

    def sync_one(self, current, old):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock_case(old['tracker_id'])
            row = db.execute('SELECT payload FROM trackers WHERE id=?', (old['tracker_id'],)).fetchone()
            if not row:
                raise KeyError(old['tracker_id'])
            self.sync_record(db, json.loads(row[0]))

    def sync_record(self, db, old):
        """Adapt a tracker commit into the same evidence command used by Goals.

        The caller holds the tracker lock. Migration takes locks in this order
        too, so neither a tracker event nor a new binding can be lost between
        the compatibility history and the canonical investigation queue.
        """
        identity = case_id(old['tracker_id'])
        if not db.execute('SELECT 1 FROM research_cases WHERE id=?', (identity,)).fetchone():
            return
        db.lock('research-case', identity)
        current = self.repo.get(identity, db)
        if (current.get('legacy_source') or {}).get('tracker_id') != old['tracker_id']:
            raise Conflict('tracker_purchase_binding_mismatch')
        if current['legacy_source']['revision'] == old['revision'] or current['lifecycle'] != 'OPEN':
            return
        data = InvestigationInput.model_validate(legacy_input(old)).model_dump()
        if data['intent'] != current['intent'] or data['product'] != current['product']:
            current.update(status='NEEDS_REVIEW', result_fresh=False, last_error='saved_listing_or_buyer_requirements_changed')
            current.setdefault('task_history', []).extend({**t, 'status': 'STALE'} for t in current['pending_tasks'])
            current['pending_tasks'] = []
            self.repo._write(db, current)
            db.execute("UPDATE research_jobs SET status='CANCELLED',lease_until=0 WHERE case_id=? AND status IN ('QUEUED','RUNNING')", (current['case_id'],))
            return
        entries = [e for e in data['evidence'] if e['evidence_id'] not in {x['evidence_id'] for x in current['evidence']}]
        updated = self.repo.evidence(current['case_id'], current['revision'],
            'tracker-revision:' + str(old['revision']), entries, db=db)
        updated['legacy_source']['revision'] = old['revision']
        self.repo._write(db, updated)

    def sync_existing(self):
        for record in self.repo.list():
            if record.get('legacy_source') and record['lifecycle'] == 'OPEN':
                try:
                    self.sync_one(record, self.store.get(record['legacy_source']['tracker_id']))
                except (KeyError, Conflict):
                    continue
