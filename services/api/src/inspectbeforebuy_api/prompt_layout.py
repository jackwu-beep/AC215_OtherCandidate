import json


PREFIX_FIELDS = ('model_role', 'response_contract', 'intent', 'context', 'capabilities', 'limits',
    'product', 'evidence', 'sources', 'checks', 'immutable_check_criteria')
TAIL_FIELDS = ('goal_working_memory', 'counters', 'model_requests_remaining', 'review_feedback',
    'validation_feedback', 'executed_actions', 'review_history')


def canonical(value):
    if isinstance(value, dict):
        return {key: canonical(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [canonical(item) for item in value]
    return value


def compact_json(value):
    return json.dumps(canonical(value), ensure_ascii=False, separators=(',', ':'))


def state_json(state):
    order = [key for key in PREFIX_FIELDS if key in state]
    order += sorted(set(state) - set(PREFIX_FIELDS) - set(TAIL_FIELDS))
    order += [key for key in TAIL_FIELDS if key in state]
    return json.dumps({key: canonical(state[key]) for key in order}, ensure_ascii=False, separators=(',', ':'))
