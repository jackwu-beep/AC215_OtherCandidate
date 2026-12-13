import base64
import hashlib
from io import BytesIO
import json
import re

from PIL import Image

from .ocr import inspect_attachment, capacity_geometry
from .tracking_store import now


MEDIA_VERSION = 'goal-media-v1'


def initialize(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS purchase_goal_image_cache(sha256 TEXT NOT NULL,version TEXT NOT NULL,
            payload TEXT NOT NULL,PRIMARY KEY(sha256,version));
        CREATE TABLE IF NOT EXISTS purchase_goal_message_images(owner_id TEXT NOT NULL,goal_id TEXT NOT NULL,
            candidate_id TEXT NOT NULL,message_id TEXT NOT NULL,sha256 TEXT NOT NULL,payload TEXT NOT NULL,
            PRIMARY KEY(owner_id,message_id,sha256));
    ''')


def battery_reading(image):
    values = {}
    for attempt in image.get('ocr_attempts', []):
        rows = attempt.get('words') or []
        if not rows:
            continue
        words = {key: [r.get(key, 0 if key != 'text' else '') for r in rows]
            for key in ('text', 'left', 'top', 'width', 'height')}
        normalized = [re.sub(r'[^a-z]', '', str(row.get('text', '')).lower()) for row in rows]
        labels = []
        for index, word in enumerate(normalized):
            if word in ('maximumcapacity', 'batterycapacity'):
                labels.append(([index], 'Maximum Capacity' if word == 'maximumcapacity' else 'Battery capacity'))
            if word in ('maximum', 'battery') and index + 1 < len(rows) and normalized[index + 1] == 'capacity':
                labels.append(([index, index + 1], 'Maximum Capacity' if word == 'maximum' else 'Battery capacity'))
        for index, row in enumerate(rows):
            text = str(row.get('text', '')).strip()
            match = re.fullmatch(r'(\d{1,3})%', text)
            separate = re.fullmatch(r'\d{1,3}', text) and index + 1 < len(rows) and str(rows[index + 1].get('text', '')).strip() == '%'
            if not match and not separate:
                continue
            number = int(match[1] if match else text)
            if not 0 <= number <= 100:
                continue
            if separate and not capacity_geometry(words, [index, index + 1]):
                continue
            for indexes, label in labels:
                label_height = max(words['height'][i] for i in indexes)
                centers = [words['top'][i] + words['height'][i] / 2 for i in indexes]
                if max(centers) - min(centers) > label_height or words['left'][index] < max(words['left'][i] for i in indexes):
                    continue
                if capacity_geometry(words, indexes + [index]):
                    values[number] = {'value': number, 'quote': label + ' ' + str(number) + '%',
                        'method': 'tesseract_eng_label_geometry', 'ocr_mode': attempt.get('mode')}
    return next(iter(values.values())) if len(values) == 1 else None


def wrong_unit(text):
    # A newly received attachment can still depict a past state of this unit.
    # Match explicit image history, not unrelated history of the phone/battery.
    return bool(re.search(r'\b(?:another|other) (?:phone|unit|device)|\b(?:sample|example) (?:image|photo|picture)|'
        r'\b(?:old|previous|historical) (?:image|photo|picture|screenshot)\b|'
        r"\blast (?:year|month|week)['’]s (?:image|photo|picture|screenshot)\b|"
        r'\b(?:image|photo|picture|screenshot) (?:was |is )?(?:taken|captured|saved) last (?:year|month|week)\b|'
        r'(?:去年|上个?[月周]|上星期)(?:的)?(?:截图|截的图|照片)|'
        r'另一台|其他(?:手机|设备)|样例|示例|旧图|旧截图|不是(?:当前|这台)', text, re.I))


class GoalMedia:
    def __init__(self, store, *, inspector=None):
        self.store = store
        self.inspector = inspector or inspect_attachment
        with store.connect() as db:
            initialize(db)

    def inspect(self, entry):
        try:
            raw = base64.b64decode(entry['data_base64'], validate=True)
        except (ValueError, KeyError, TypeError) as error:
            raise ValueError('message_image_encoding_invalid') from error
        if not raw or len(raw) > 4 * 1024 * 1024:
            raise ValueError('message_image_exceeds_four_megabytes')
        sha = hashlib.sha256(raw).hexdigest()
        artifact = self.store.artifacts.put(raw)
        if artifact['sha256'] != sha:
            raise ValueError('message_image_digest_mismatch')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('goal-image-ocr', sha)
            old = db.execute('SELECT payload FROM purchase_goal_image_cache WHERE sha256=? AND version=?', (sha, MEDIA_VERSION)).fetchone()
            if old:
                return {**json.loads(old[0]), 'cache_hit': True}
            try:
                with Image.open(BytesIO(raw)) as image:
                    if image.format not in ('PNG', 'JPEG') or image.width * image.height > 20_000_000:
                        raise ValueError('message_image_format_invalid')
                    image.verify()
                result = self.inspector({'data_base64': entry['data_base64'], 'view': 'other',
                    'association': 'seller_asserted_unit'}, self.store.root, auto_detect=True)
                if result.get('sha256') != sha:
                    raise ValueError('message_image_processor_digest_mismatch')
                reading = battery_reading(result)
                processed = {'sha256': sha, 'image_id': 'gimg_' + sha[:24], 'reading': reading,
                    'processing_status': 'extracted' if reading else 'image_review_required',
                    'error': None if reading else result.get('error') or 'image_review_required',
                    'ocr_text': result.get('ocr_text', ''), 'ocr_attempts': result.get('ocr_attempts', []),
                    'processor_version': MEDIA_VERSION}
            except (ValueError, OSError, Image.DecompressionBombError) as error:
                processed = {'sha256': sha, 'image_id': 'gimg_' + sha[:24], 'reading': None,
                    'processing_status': 'image_review_required', 'error': str(error)[:200],
                    'ocr_text': '', 'ocr_attempts': [], 'processor_version': MEDIA_VERSION}
            db.execute('INSERT INTO purchase_goal_image_cache VALUES(?,?,?)', (sha, MEDIA_VERSION, json.dumps(processed)))
        return {**processed, 'cache_hit': False}

    def process(self, owner, goal_id, candidate_id, item_id, message_id, entries, *, text=''):
        if not isinstance(entries, list) or len(entries) > 5:
            raise ValueError('message_media_invalid')
        images, evidence, errors = [], [], []
        seen = set()
        for index, entry in enumerate(entries):
            try:
                image = self.inspect(entry)
            except ValueError as error:
                errors.append(str(error)[:200])
                identity = 'gimg_ev_' + hashlib.sha256((message_id + ':invalid:' + str(index)).encode()).hexdigest()[:32]
                evidence.append({'evidence_id': identity, 'attribute': 'image_review_required', 'value': None,
                    'kind': 'observation', 'text': 'Seller attachment could not be processed and requires image review.',
                    'subject': item_id, 'time': 'unknown', 'certainty': 'uncertain'})
                continue
            sha = image['sha256']
            if sha in seen:
                continue
            seen.add(sha)
            image.update(source_message_id=message_id, subject=item_id,
                association='review_required' if wrong_unit(text) else 'seller_asserted_unit',
                bound_at=now())
            reading = image.get('reading') if not wrong_unit(text) else None
            if not reading:
                image['processing_status'] = 'image_review_required'
                image['reading'] = None
            with self.store.connect() as db:
                self.store.artifacts.bind(db, 'goal_photo', goal_id + ':' + candidate_id, sha)
                self.store.artifacts.bind(db, 'goal_message_media', owner + ':' + goal_id + ':' + candidate_id + ':' + message_id, sha)
                db.execute('INSERT INTO purchase_goal_message_images VALUES(?,?,?,?,?,?) ON CONFLICT(owner_id,message_id,sha256) '
                    'DO UPDATE SET payload=excluded.payload', (owner, goal_id, candidate_id, message_id, sha, json.dumps(image)))
            identity = 'gimg_ev_' + hashlib.sha256((message_id + ':' + sha).encode()).hexdigest()[:32]
            if reading:
                evidence.append({'evidence_id': identity, 'attribute': 'battery_health_pct', 'value': reading['value'],
                    'kind': 'observation', 'text': 'Seller attachment SHA-256 ' + sha + '. OCR shows ' + reading['quote'] + ' on the same settings row.',
                    'subject': item_id, 'time': 'current', 'certainty': 'asserted'})
            else:
                evidence.append({'evidence_id': identity, 'attribute': 'image_review_required', 'value': None,
                    'kind': 'observation', 'text': 'Seller attachment SHA-256 ' + sha + ' requires image review. No current-unit battery health observation established.',
                    'subject': item_id, 'time': 'unknown', 'certainty': 'uncertain'})
            images.append(image)
        return {'images': images, 'evidence': evidence, 'errors': errors}
