import hashlib
import json
from typing import Literal

from pydantic import Field

from .messaging import MessagingLoop, demo_image
from .tracking import create_record
from .tracking_models import Input, ListingInput


class DemoInput(Input):
    event_id: str = Field(min_length=1, max_length=160)
    scenario: Literal['purchase', 'decline', 'conflict']


def register_messaging_routes(app, store, process_images):
    loop = MessagingLoop(store, process_images=process_images)
    app.state.messaging = loop

    @app.get('/messaging/capabilities')
    def capabilities():
        return {'automatic_mock_loop': True, 'live_message_connected': False,
            'live_message_reason': 'Buyer OAuth consent and commerce.message scope have not been connected or verified.',
            'api': 'eBay Commerce Message v1', 'send_method': 'sendMessage',
            'receive_methods': ['getConversations', 'getConversation'],
            'real_platform_send': False}

    @app.get('/messaging/trackers/{tracker_id}')
    def status(tracker_id: str):
        store.get(tracker_id)
        return loop.status(tracker_id)

    @app.post('/messaging/demos', status_code=201)
    def demo(payload: DemoInput):
        source = {'scenario': payload.scenario, 'event_id': payload.event_id}
        digest = hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()
        listing = ListingInput.model_validate({'listing_id': 'loop-demo-' + payload.scenario + '-' + payload.event_id,
            'seller': 'simulated-seller', 'title': 'Apple iPhone 13 · ' + payload.scenario.capitalize() + ' demo',
            'description': 'Battery health 92%. Simulated listing and seller; no real seller contact or payment.',
            'variant': '128 GB / Midnight', 'is_simulated': True, 'use_llm': False,
            'listing_facts': {'model': 'iPhone 13', 'storage_gb': 128, 'item_price': {'schema_version': '1.0', 'amount_minor': 29900, 'currency': 'USD'}},
            'goals': {'minimum_battery': 90.0, 'no_cracks': payload.scenario != 'decline'},
            'context': {'inventory': 'single', 'access': 'available', 'power': 'available'},
            'images': [demo_image()] if payload.scenario != 'decline' else []})
        body = listing.model_dump(exclude={'buyer_profile_id', 'buyer_profile_revision', 'creation_id'})
        images = process_images(listing.images, 'listing', True)
        record = store.create(create_record(body, images), 'messaging-demo:' + payload.event_id, digest)
        return {'tracker': record, 'messaging': loop.enable_mock(record['tracker_id'], payload.scenario)}
