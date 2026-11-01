import hashlib
import json


def serialized(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def put(db, value):
    raw = serialized(value)
    if len(raw) > 2048 and isinstance(value, dict):
        node = {'type': 'object', 'items': {k: put(db, v) for k, v in value.items()}}
    elif len(raw) > 2048 and isinstance(value, list):
        node = {'type': 'array', 'items': [put(db, v) for v in value]}
    else:
        node = {'type': 'literal', 'value': value}
    payload = serialized(node)
    key = hashlib.sha256(payload.encode()).hexdigest()
    db.execute('INSERT INTO research_payloads VALUES(?,?) ON CONFLICT(id) DO NOTHING', (key, payload))
    return key


def get(db, key, depth=0):
    if depth > 64:
        raise ValueError('runtime_payload_depth_invalid')
    row = db.execute('SELECT payload FROM research_payloads WHERE id=?', (key,)).fetchone()
    if not row or hashlib.sha256(serialized(json.loads(row[0])).encode()).hexdigest() != key:
        raise ValueError('runtime_payload_integrity_failed')
    node = json.loads(row[0])
    if node['type'] == 'literal':
        return node['value']
    if node['type'] == 'object':
        return {k: get(db, v, depth + 1) for k, v in node['items'].items()}
    if node['type'] == 'array':
        return [get(db, v, depth + 1) for v in node['items']]
    raise ValueError('runtime_payload_type_invalid')


def snapshot(db, record, at, reason='state_saved'):
    key = put(db, record)
    previous = db.execute('SELECT sequence,payload FROM research_snapshots WHERE case_id=? ORDER BY sequence DESC LIMIT 1',
        (record['case_id'],)).fetchone()
    if previous and json.loads(previous[1])['state_ref'] == key:
        return
    sequence = previous[0] + 1 if previous else 1
    metadata = {'state_ref': key, 'at': at, 'reason': reason, 'revision': record['revision']}
    db.execute('INSERT INTO research_snapshots VALUES(?,?,?)', (record['case_id'], sequence, serialized(metadata)))


def expand_request(db, payload):
    if 'input_ref' in payload:
        return {**payload, **get(db, payload['input_ref'])}
    return payload
