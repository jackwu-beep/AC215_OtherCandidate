import base64
import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def payload(text='', **changes):
    result = {'listing_id': 'fixture-one', 'seller': 'fixture-seller', 'title': 'iPhone fixture',
              'description': text, 'is_simulated': True, 'goals': {'minimum_battery': 90.0},
              'context': {'inventory': 'single', 'access': 'available', 'power': 'available'}}
    result.update(changes)
    return result


def picture(text, association='seller_asserted_unit', view='battery_settings'):
    image = Image.new('RGB', (1000, 280), 'white')
    draw = ImageDraw.Draw(image)
    candidates = ['/System/Library/Fonts/Supplemental/Arial.ttf', '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf']
    font = next((ImageFont.truetype(p, 40) for p in candidates if Path(p).exists()), ImageFont.load_default(size=40))
    draw.text((35, 40), text, fill='black', font=font)
    buf = io.BytesIO();image.save(buf, format='PNG')
    return {'data_base64': base64.b64encode(buf.getvalue()).decode(), 'view': view, 'association': association}
