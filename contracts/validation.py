import hashlib
import json
from pathlib import Path

from PIL import Image

from contracts.models import EvidenceBundle


def check_sources(bundle: EvidenceBundle, root: Path) -> None:
    root = root.resolve()
    paths = {}
    for source in bundle.sources:
        path = (root / source.path).resolve()
        if Path(source.path).is_absolute() or not path.is_relative_to(root):
            raise ValueError(f'{source.source_id}: source path must stay inside fixture root')
        if not path.is_file():
            raise ValueError(f'{source.source_id}: source file missing')
        if hashlib.sha256(path.read_bytes()).hexdigest() != source.sha256:
            raise ValueError(f'{source.source_id}: SHA-256 mismatch')
        paths[source.source_id] = path
    sizes = {}
    for image in bundle.listing.images:
        with Image.open(paths[image.source_id]) as file:
            file.load()
            if file.size != (image.width, image.height):
                raise ValueError(f'{image.image_id}: dimensions differ from image file')
            sizes[image.source_id] = file.size
    for item in bundle.seller_claims + bundle.text_evidence + bundle.visual_evidence + bundle.guidelines:
        locator = item.source
        path = paths[locator.source_id]
        if locator.text_span is not None:
            text = path.read_text()
            if locator.json_pointer is not None:
                value = json.loads(text)
                if not locator.json_pointer.startswith('/'):
                    raise ValueError('JSON pointer must start with /')
                for part in locator.json_pointer[1:].split('/'):
                    part = part.replace('~1', '/').replace('~0', '~')
                    value = value[int(part)] if isinstance(value, list) else value[part]
                if not isinstance(value, str):
                    raise ValueError('text span must point to a string')
                text = value
            span = locator.text_span
            if span.end > len(text) or text[span.start:span.end] != span.quote:
                raise ValueError(f'{locator.source_id}: text span is out of bounds or quote differs')
        if locator.bbox is not None:
            if locator.source_id not in sizes:
                raise ValueError('bounding box must refer to a listing image')
            width, height = sizes[locator.source_id]
            box = locator.bbox
            if box.x + box.width > width or box.y + box.height > height:
                raise ValueError(f'{locator.source_id}: bounding box exceeds image')
    raw_listing = json.loads(paths[bundle.listing.source_id].read_text())
    for key in ('title', 'description', 'asking_price'):
        observed = getattr(bundle.listing, key)
        if hasattr(observed, 'model_dump'):
            observed = observed.model_dump(exclude={'schema_version'})
        if raw_listing.get(key) != observed:
            raise ValueError(f'listing.{key}: differs from raw snapshot')
    for reply in bundle.replies:
        raw_reply = json.loads(paths[reply.source_id].read_text())
        if raw_reply.get('message') != reply.message:
            raise ValueError(f'{reply.reply_id}: message differs from raw reply')
