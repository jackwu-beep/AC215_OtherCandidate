"""Seller evidence intake shared by the tracker and purchase-task adapters."""
import copy

from .planner import ASSESSMENT_FIELDS
from .tracking import add_reply
from .tracking_store import Conflict


def record_seller_reply(store, tracker_id, payload, body, *, process_images, extract,
                        allow_unsolicited=False, guidance=None):
    replay = store.replay(tracker_id, payload.event_id, body)
    if replay:
        return replay
    record = store.get(tracker_id)
    if record['revision'] != payload.expected_revision:
        raise Conflict('listing changed; refresh before recording evidence' if allow_unsolicited
                       else 'revision changed; refresh before submitting')
    if not allow_unsolicited:
        request = next((r for r in record['requests'] if r['request_id'] == payload.request_id), None)
        if request is None or request['status'] not in ('AWAITING_REPLY', 'NO_REPLY'):
            raise ValueError('reply must refer to an outstanding request on this tracker')
        if any(field not in ASSESSMENT_FIELDS for field in payload.declined_fields):
            raise ValueError('unknown declined field')
        if any(field not in request['fields'] for field in payload.declined_fields):
            raise ValueError('declined field was not requested')
    source_id = 'reply_' + payload.event_id
    images = process_images(payload.images, source_id, record['is_simulated'], record['images'])
    extraction = extract(payload.message, source_id, False if allow_unsolicited else record['use_llm'])

    def apply(current):
        data = payload.model_dump()
        if allow_unsolicited:
            request = next((r for r in current['requests'] if r['request_id'] == payload.request_id), None) if payload.request_id else None
            if payload.request_id and request is None:
                raise ValueError('seller request is not on this listing')
            if request is None or request['status'] not in ('AWAITING_REPLY', 'NO_REPLY'):
                request = {'request_id': 'incoming_' + payload.event_id, 'text': '',
                           'fields': sorted({f['field'] for f in current['analysis']['findings']} & ASSESSMENT_FIELDS),
                           'gap_ids': [], 'status': 'AWAITING_REPLY', 'sent_at': None,
                           'mode': 'incoming_evidence', 'deadline': None}
                current['requests'].append(request)
            data = {'event_id': payload.event_id, 'request_id': request['request_id'],
                    'message': payload.message, 'conversation_id': payload.conversation_id,
                    'context': None, 'associated_image_ids': [], 'declined_fields': []}
        return add_reply(current, data, images, extraction)

    if guidance is not None:
        prepared = guidance(apply(copy.deepcopy(record)))
        return store.update(tracker_id, payload.event_id, payload.expected_revision, body, lambda _: prepared)
    return store.update(tracker_id, payload.event_id, payload.expected_revision, body, apply)
