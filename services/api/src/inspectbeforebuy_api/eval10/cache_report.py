import json
from pathlib import Path

from ..cache_usage import cache_fields
from ..investigation_prompts import planner_messages, reviewer_messages


def common_prefix(left, right):
    for index, (a, b) in enumerate(zip(left, right)):
        if a != b:
            return index
    return min(len(left), len(right))


def packet_report(directory):
    rows = []
    previous = {}
    for path in sorted(Path(directory).glob('*-model-requests.json')):
        for request in json.loads(path.read_text()):
            role = request['config']['role']
            if role not in ('planner', 'reviewer'):
                continue
            before = request['messages']
            state = json.loads(before[-1]['content'])
            if role == 'planner':
                raw = before[0]['content'].split('\nAvailable tools and strict parameter schemas: ', 1)[1]
                tools, _ = json.JSONDecoder().raw_decode(raw)
                after = planner_messages(state, tools)
            else:
                after = reviewer_messages(state)
            if json.loads(after[-1]['content']) != state:
                raise ValueError('prompt_state_changed_during_compaction')
            old = json.dumps(before, ensure_ascii=False, separators=(',', ':')).encode()
            new = json.dumps(after, ensure_ascii=False, separators=(',', ':')).encode()
            prior = previous.get(role)
            usage = request.get('output', {}).get('usage') or {}
            row = {'task': path.name.split('-')[0], 'role': role, 'status': request['status'],
                'before_bytes': len(old), 'after_bytes': len(new), 'same_state': True,
                'before_shared_prefix_bytes': common_prefix(prior[0], old) if prior else None,
                'after_shared_prefix_bytes': common_prefix(prior[1], new) if prior else None,
                'original_usage': usage, **cache_fields(usage)}
            previous[role] = (old, new)
            rows.append(row)
    old = sum(row['before_bytes'] for row in rows)
    new = sum(row['after_bytes'] for row in rows)
    return {'mode': 'offline_saved_packet_analysis', 'paid_calls': 0, 'requests': len(rows),
        'before_bytes': old, 'after_bytes': new, 'input_bytes_reduction_pct': round((old - new) / old * 100, 2) if old else 0,
        'requests_with_cache_counters': sum(row['cache_usage_status'] == 'reported' for row in rows),
        'cache_hit_requests_observed': sum(row['cache_usage_status'] == 'reported' and row['cache_hit_tokens'] > 0 for row in rows),
        'actual_cache_savings_usd': None, 'rows': rows}
