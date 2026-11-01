import json
import time

from contracts.investigation import Evidence
from .agent.tools import digest
from .tracking_store import now


class SimulatedMessages:
    def __init__(self, repo, record, session):
        self.repo, self.record, self.session = repo, record, session
        self.conversation_id = 'simulated_' + record['case_id']

    def send(self, record, request, key, conversation_id=None):
        identity = self.record['case_id']
        with self.repo.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', identity)
            previous = db.execute('SELECT payload FROM research_simulated_provider WHERE id=?', (key,)).fetchone()
            if previous:
                return json.loads(previous[0])['receipt']
            number = db.execute('SELECT COUNT(*) FROM research_simulated_provider WHERE case_id=?', (identity,)).fetchone()[0]
            req = self.record['intent']['requirements'][0]
            target = req['target']
            good = target - 2 if req['operator'] == 'lte' else target if req['operator'] == 'eq' else target + 2
            bad = target + 3 if req['operator'] in ('lte', 'eq') else target - 3
            conflict = self.session['scenario'] == 'conflict' and number == 0
            value = target - 2 if conflict else bad if self.session['scenario'] == 'decline' else good
            observed = good if conflict else value
            suffix = '%' if req.get('unit') in ('percent', '%') or req['attribute'].endswith('_pct') else ''
            text = 'The current offered unit ' + req['attribute'] + ' is ' + str(value) + suffix + '.'
            body = {'messageId': 'sim-reply-' + key, 'messageBody': text,
                'senderUsername': 'simulated-seller', 'recipientUsername': 'simulated-buyer', 'createdDate': now(),
                'simulation_evidence': [Evidence(evidence_id='sim-observation-' + digest(key)[:24],
                    attribute=req['attribute'], value=observed, kind='observation', subject=self.record['product']['subject'],
                    text='Simulated typed observation of the current offered unit: ' + req['attribute'] + ' ' + str(observed) + '.',
                    time='current', certainty='asserted').model_dump()]}
            receipt = {'messageId': 'sim-sent-' + key, 'transport': 'simulated', 'real_platform_send': False}
            payload = {'receipt': receipt, 'message': body, 'available_at': time.time() + .25}
            db.execute('INSERT INTO research_simulated_provider VALUES(?,?,?)', (key, identity, json.dumps(payload)))
        return receipt

    def conversations(self, record):
        return [{'conversationId': self.conversation_id, 'referenceId': self.session['source']['legacy_item_id'],
            'conversationType': 'FROM_MEMBERS'}]

    def messages(self, conversation_id):
        if conversation_id != self.conversation_id:
            raise ValueError('simulation_conversation_mismatch')
        with self.repo.store.connect() as db:
            rows = [json.loads(r[0]) for r in db.execute('SELECT payload FROM research_simulated_provider WHERE case_id=? ORDER BY rowid',
                (self.record['case_id'],))]
        outgoing = [{'messageId': r['receipt']['messageId'], 'senderUsername': 'simulated-buyer'} for r in rows]
        return outgoing + [r['message'] for r in rows if r['available_at'] <= time.time()]

    def images(self, message):
        return []
