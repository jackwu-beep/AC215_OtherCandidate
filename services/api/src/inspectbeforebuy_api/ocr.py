import base64
import hashlib
import io
import re
import warnings
from pathlib import Path

import pytesseract
from PIL import Image, ImageOps

from .planner import extract
from .object_storage import install_local

OCR_VERSION = 'settings-ocr-v2'


def suggested_view(text):
    if re.search(r'battery\s+health|maximum\s+capacity', text, re.I):
        return 'battery_settings'
    if re.search(r'model\s+name|carrier\s+lock|serial\s+number', text, re.I):
        return 'device_info'
    if re.search(r'activation\s+lock|find\s+my\s+iphone', text, re.I):
        return 'account_settings'
    if re.search(r'parts\s+(?:and|&)\s+service|parts\s+history', text, re.I):
        return 'parts_settings'
    return 'other'


def capacity_geometry(words, indexes):
    """The percentage belongs alongside its label, not to a distant charge indicator."""
    label, value = indexes[:-1], indexes[-1]
    if not label:
        return False
    center = sum(words['top'][i] + words['height'][i]/2 for i in label) / len(label)
    height = max(words['height'][i] for i in indexes)
    return (abs(words['top'][value] + words['height'][value]/2-center) <= 1.5*height
            and words['left'][value] >= min(words['left'][i] for i in label))


def inspect_attachment(entry, root, *, auto_detect=False, timeout=12):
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
    install_local(path, data)
    result = {'image_id': 'img_' + digest[:24], 'sha256': digest, 'view': entry['view'],
              'association': entry['association'], 'width': image.width, 'height': image.height,
              'media_type': 'image/png' if original.format == 'PNG' else 'image/jpeg',
              'ocr_text': '', 'observations': [], 'error': None, 'ocr_version': OCR_VERSION,
              'ocr_attempts': [], 'processing_status': 'not_processed'}
    if entry['view'] in ('front_screen', 'back') or entry.get('relevance', 'unknown') != 'unknown' or entry.get('coverage', 'unknown') != 'unknown':
        result.update(relevance=entry.get('relevance', 'unknown'), coverage=entry.get('coverage', 'unknown'))
    if entry['view'] in ('front_screen', 'back'):
        return result
    if entry['view'] in ('exterior', 'other') and not auto_detect:
        result['error'] = 'no automatic visual model; exterior requires human image review'
        return result
    allowed_fields = {'battery_settings': {'battery_capacity_pct'}, 'device_info': {'carrier_lock', 'model', 'storage_gb'},
               'account_settings': {'activation_lock'}, 'parts_settings': {'parts_replacement', 'parts_origin'}}
    for mode in (6, 12):
        try:
            words = pytesseract.image_to_data(image, lang='eng', config=f'--psm {mode}', timeout=timeout, output_type=pytesseract.Output.DICT)
        except (pytesseract.TesseractNotFoundError, pytesseract.TesseractError, RuntimeError):
            result['ocr_attempts'].append({'mode': mode, 'error': 'OCR unavailable or timed out'})
            result['error'] = 'OCR unavailable or timed out; evidence remains unknown'
            result['processing_status'] = 'service_unavailable'
            continue
        text, spans = '', []
        for i, word in enumerate(words['text']):
            if not word.strip():
                continue
            start = len(text)
            text += word + ' '
            spans.append((start, len(text), i))
        attempt = {'mode': mode, 'text': text.strip(), 'words': [{k: words[k][i] for k in ('text','left','top','width','height')} for _, _, i in spans]}
        result['ocr_attempts'].append(attempt)
        if auto_detect and entry['view'] in ('other', 'exterior'):
            view = suggested_view(text)
            if view != 'other':
                result.update(view=view, suggested_view=view, view_origin='ocr_suggestion')
        allowed = allowed_fields.get(result['view'], set())
        rows, _, _ = extract(text.strip(), result['image_id'])
        if result['view'] == 'device_info':
            from .assessment import extract_identity
            rows += extract_identity(text.strip(), result['image_id'], settings_only=True)
        for row in rows:
            if row['field'] not in allowed:
                continue
            if row['field'] == 'battery_capacity_pct' and not re.search(r'maximum\s+capacity', row['quote'], re.I):
                continue
            indexes = [i for start, end, i in spans if start < row['end'] and end > row['start']]
            if not indexes or row['field'] == 'battery_capacity_pct' and not capacity_geometry(words, indexes):
                continue
            x = min(words['left'][i] for i in indexes)
            y = min(words['top'][i] for i in indexes)
            right = max(words['left'][i] + words['width'][i] for i in indexes)
            bottom = max(words['top'][i] + words['height'][i] for i in indexes)
            result['observations'].append({**row, 'evidence_id': 'ev_' + digest[:24] + '_' + str(len(result['observations'])),
                'image_id': result['image_id'], 'association': entry['association'], 'scope': 'image',
                'method': 'tesseract_eng', 'bbox': {'x': x, 'y': y, 'width': right-x, 'height': bottom-y}})
        if result['observations']:
            result.update(ocr_text=text.strip(), selected_ocr_mode=mode, error=None, processing_status='extracted')
            break
        result['ocr_text'] = text.strip()
        result['processing_status'] = 'unclassified_photo' if not allowed else 'ocr_unreadable'
        result['error'] = 'no readable applicable setting value; evidence remains unknown'
    return result
