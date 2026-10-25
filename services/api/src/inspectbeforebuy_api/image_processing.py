"""Shared image transport/deduplication for UI, imports and inspection tools."""

import base64
import copy
import hashlib

from .ocr import inspect_attachment
from .vision_evidence import inspect_vision


def image_body(entry):
    body = entry.model_dump() if hasattr(entry, 'model_dump') else dict(entry)
    # Optional v3 metadata must not change historical v1/v2 action digests.
    for key in ('relevance', 'coverage'):
        if body.get(key) == 'unknown':
            body.pop(key)
    return body

def process_images(entries, root, vision_url, source_id, is_simulated, existing=(),
                   attachment_reader=inspect_attachment, vision_reader=inspect_vision, auto_detect=False):
    images, known = [], {i['sha256']: i for i in existing}
    for entry in entries:
        entry = image_body(entry)
        try:
            digest = hashlib.sha256(base64.b64decode(entry['data_base64'], validate=True)).hexdigest()
        except ValueError as error:
            raise ValueError('invalid or oversized PNG/JPEG image') from error
        previous = known.get(digest)
        if previous is None:
            image = attachment_reader(entry, root, auto_detect=True) if auto_detect else attachment_reader(entry, root)
        else:
            image = copy.deepcopy(previous)
            old_view = image['view']
            if entry['view'] != old_view:
                if old_view not in ('other', 'exterior') or entry['view'] != 'front_screen':
                    raise ValueError('the same image has conflicting views; retain its earlier provenance')
                image.setdefault('metadata_history', []).append({'source_id': source_id,
                    'previous_view': old_view, 'reason': 'submitted image metadata explicitly identifies the phone front'})
                image['view'] = 'front_screen'
            for key in ('relevance', 'coverage'):
                incoming = entry.get(key, 'unknown')
                prior = image.get(key, 'unknown')
                if incoming != 'unknown' and prior != 'unknown' and incoming != prior:
                    raise ValueError('the same image has conflicting relevance or coverage metadata')
                if incoming != 'unknown':
                    image[key] = incoming
            prior_association, incoming_association = image['association'], entry['association']
            if prior_association != 'unknown' and incoming_association != 'unknown' and prior_association != incoming_association:
                raise ValueError('the same image has conflicting offered-unit or sample association')
            if prior_association == 'unknown' and incoming_association != 'unknown':
                image.setdefault('association_history', []).append({'source_id': source_id,
                    'previous': prior_association, 'current': incoming_association})
                image['association'] = incoming_association
                for observation in image['observations']:
                    observation['association'] = incoming_association
        if image['view'] == 'front_screen':
            previous_vision = image.get('vision')
            needs_prediction = (previous_vision is None or previous_vision['status'] in ('unavailable', 'invalid_response')
                or previous_vision.get('relevance') != image.get('relevance', 'unknown')
                or previous_vision.get('coverage') != image.get('coverage', 'unknown'))
            if needs_prediction:
                observation = vision_reader(image, entry['data_base64'], vision_url, source_id, is_simulated)
                image['vision'] = observation
                if observation['evidence_id'] not in {o['evidence_id'] for o in image['observations']}:
                    image['observations'].append(observation)
        if image['sha256'] != digest:
            raise ValueError('image processor digest does not match the supplied original bytes')
        duplicate = next((i for i, value in enumerate(images) if value['sha256'] == digest), None)
        if duplicate is None:
            images.append(image)
        else:
            images[duplicate] = image
        known[digest] = image
    return images

