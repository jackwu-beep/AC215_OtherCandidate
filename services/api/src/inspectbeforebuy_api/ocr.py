import base64
import hashlib
import io
import re
import warnings
from pathlib import Path

import pytesseract
from PIL import Image, ImageOps

from .planner import extract


def inspect_attachment(entry, root):
    try:
        data = base64.b64decode(entry['data_base64'], validate=True)
        if len(data) > 5 * 1024 * 1024:
            raise ValueError('image exceeds 5 MiB')
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            original = Image.open(io.BytesIO(data))
            if original.format not in ('PNG', 'JPEG') or original.width * original.height > 20000000:
                raise ValueError('only PNG/JPEG up to 20 megapixels are accepted')
            original.load()
            image = ImageOps.exif_transpose(original).convert('RGB')
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError('invalid or oversized PNG/JPEG image') from exc
    digest = hashlib.sha256(data).hexdigest()
    folder = Path(root) / 'attachments'
    folder.mkdir(exist_ok=True)
    path = folder / digest
    if not path.exists():
        path.write_bytes(data)
    result = {'image_id': 'img_' + digest[:24], 'sha256': digest, 'view': entry['view'],
              'association': entry['association'], 'width': image.width, 'height': image.height,
              'media_type': 'image/png' if original.format == 'PNG' else 'image/jpeg',
              'ocr_text': '', 'observations': [], 'error': None}
    if entry['view'] in ('front_screen', 'back') or entry.get('relevance', 'unknown') != 'unknown' or entry.get('coverage', 'unknown') != 'unknown':
        result.update(relevance=entry.get('relevance', 'unknown'), coverage=entry.get('coverage', 'unknown'))
    if entry['view'] in ('front_screen', 'back'):
        return result
    if entry['view'] in ('exterior', 'other'):
        result['error'] = 'no automatic visual model; exterior requires human image review'
        return result
    allowed = {'battery_settings': {'battery_capacity_pct'}, 'device_info': {'carrier_lock', 'model', 'storage_gb'},
               'account_settings': {'activation_lock'}, 'parts_settings': {'parts_replacement', 'parts_origin'}}[entry['view']]
    try:
        words = pytesseract.image_to_data(image, lang='eng', config='--psm 6', timeout=12, output_type=pytesseract.Output.DICT)
        text, spans = '', []
        for i, word in enumerate(words['text']):
            if not word.strip():
                continue
            start = len(text)
            text += word + ' '
            spans.append((start, len(text), i))
        result['ocr_text'] = text.strip()
        rows, _, _ = extract(result['ocr_text'], result['image_id'])
        if entry['view'] == 'device_info':
            from .assessment import extract_identity
            rows += extract_identity(result['ocr_text'], result['image_id'], settings_only=True)
        for row in rows:
            if row['field'] not in allowed:
                continue
            if row['field'] == 'battery_capacity_pct' and not re.search(r'maximum\s+capacity', row['quote'], re.I):
                continue
            indexes = [i for start, end, i in spans if start < row['end'] and end > row['start']]
            x = min(words['left'][i] for i in indexes)
            y = min(words['top'][i] for i in indexes)
            right = max(words['left'][i] + words['width'][i] for i in indexes)
            bottom = max(words['top'][i] + words['height'][i] for i in indexes)
            result['observations'].append({**row, 'evidence_id': 'ev_' + digest[:24] + '_' + str(len(result['observations'])),
                'image_id': result['image_id'], 'association': entry['association'], 'scope': 'image',
                'method': 'tesseract_eng', 'bbox': {'x': x, 'y': y, 'width': right-x, 'height': bottom-y}})
        if not result['observations']:
            result['error'] = 'no readable applicable setting value; evidence remains unknown'
    except (pytesseract.TesseractNotFoundError, pytesseract.TesseractError, RuntimeError):
        result['error'] = 'OCR unavailable or timed out; evidence remains unknown'
    return result
