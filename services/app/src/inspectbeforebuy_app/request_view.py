def current_request(record, *, result_fresh=True):
    status = record['status']
    allowed = {'DRAFT_READY': {'DRAFT'}, 'AWAITING_REPLY': {'AWAITING_REPLY'}, 'NO_REPLY': {'NO_REPLY'}}.get(status, set())
    if status == 'DRAFT_READY' and not result_fresh:
        return None
    if 'current_request_id' in record:
        return next((r for r in record['requests'] if r['request_id'] == record['current_request_id']
                     and r['status'] in allowed), None)
    return next((r for r in reversed(record['requests']) if r['status'] in allowed
                 and (r['status'] != 'DRAFT' or record['analysis']['draft'] in (r['text'], r.get('question_text')))), None)
