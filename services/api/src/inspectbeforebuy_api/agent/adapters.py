import base64
import os
from ..config_env import runtime_env

from .tools import ToolError


def handlers(store):
    def ocr(record, inputs):
        from ..ocr import inspect_attachment
        results = []
        for image in record['images']:
            if image['image_id'] in inputs['image_ids']:
                raw = store.image_bytes(image['sha256'])
                result = inspect_attachment({'data_base64': base64.b64encode(raw).decode(),
                    'view': image['view'], 'association': image['association']}, store.root, auto_detect=True, timeout=8)
                if result['processing_status'] == 'unavailable':
                    raise ToolError('ocr_unavailable')
                results.append(result)
        return {'images': results, 'scope': 'image_only'}

    def vision(record, inputs):
        from ..vision_evidence import inspect_vision
        results = []
        for image in record['images']:
            if image['image_id'] in inputs['image_ids']:
                raw = base64.b64encode(store.image_bytes(image['sha256'])).decode()
                result = inspect_vision(image, raw, runtime_env()['VISION_URL'], 'agent-adapter', record['is_simulated'])
                if result.get('status') == 'unavailable':
                    raise ToolError('vision_unavailable')
                results.append(result)
        return {'signals': results, 'scope': 'provisional_image_signal'}

    def ebay(record, inputs):
        from ..ebay import EbayClient
        url = record.get('ebay_source', {}).get('canonical_url')
        if not url:
            raise ToolError('case_ebay_reference_missing')
        return EbayClient().fetch(url)

    def rag(record, inputs):
        from ..tracking import add_guidance
        requested = {g['field'] for g in record['analysis']['selected']}
        if set(inputs['fields']) - requested:
            raise ToolError('rag_unrequested_field')
        add_guidance(record, runtime_env()['RAG_URL'])
        if record['guidance_status'] == 'unavailable':
            raise ToolError('rag_unavailable')
        return {'guidelines': record['guidelines'], 'scope': 'general_guidance_only'}

    return {'ocr_read': ocr, 'vision_read': vision, 'ebay_read': ebay, 'rag_guidance': rag}
