import hashlib
import json
from pathlib import Path

from contracts.purchase_quality import QualityCase
from ..ebay import EbayClient, EbayError
from ..tracking_store import now
from .quality_bundle import sha256


class CaptureMarket(EbayClient):
    def __init__(self, root, limit, **kwargs):
        super().__init__(**kwargs)
        self.path = Path(root) / 'capture-receipts.json'
        self.state = json.loads(self.path.read_text()) if self.path.exists() else {'http_limit': limit, 'requests': []}
        if self.state['http_limit'] != limit:
            raise ValueError('capture_http_limit_immutable')
        self.save()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(self.state, indent=2))
        temporary.replace(self.path)

    def _json(self, method, url, **kwargs):
        if len(self.state['requests']) >= self.state['http_limit']:
            raise ValueError('capture_http_budget_exhausted')
        receipt = {'number': len(self.state['requests']) + 1, 'method': method,
            'endpoint': url.split('?', 1)[0], 'status': 'STARTED', 'at': now()}
        self.state['requests'].append(receipt)
        self.save()
        try:
            result = super()._json(method, url, **kwargs)
            receipt['status'] = 'SUCCEEDED'
            return result
        except Exception as error:
            receipt.update(status='FAILED', reason=error.code if isinstance(error, EbayError) else type(error).__name__)
            raise
        finally:
            self.save()


def capture_case(root, spec, market):
    root = Path(root)
    case_id = spec['case_id']
    if not case_id or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-_' for c in case_id):
        raise ValueError('capture_case_id_requires_ascii_slug')
    folder = root / 'snapshots' / case_id
    folder.mkdir(parents=True, exist_ok=True)
    spec_path = folder / 'spec.json'
    if spec_path.exists() and json.loads(spec_path.read_text()) != spec:
        raise ValueError('capture_spec_changed')
    spec_path.write_text(json.dumps(spec, indent=2))
    search = folder / 'search.json'
    if not search.exists():
        result = market.search(spec['query'], limit=40)
        search.write_text(json.dumps(result, indent=2))
    result = json.loads(search.read_text())
    candidates, failures = [], []
    for item in result['items']:
        identity = item['itemId']
        path = folder / (hashlib.sha256(identity.encode()).hexdigest() + '.json')
        if not path.exists():
            try:
                snapshot = market.detail(identity)
                path.write_text(json.dumps(snapshot, indent=2))
            except EbayError as error:
                failures.append({'candidate_id': identity, 'reason': error.code})
                continue
        snapshot = json.loads(path.read_text())
        if snapshot['item']['item_id'] != identity:
            raise ValueError('capture_snapshot_identity_mismatch')
        candidates.append({'candidate_id': identity, 'snapshot_sha256': sha256(path.read_bytes()),
            'seller_group': hashlib.sha256(snapshot['item']['seller'].casefold().encode()).hexdigest(),
            'snapshot_file': str(path.relative_to(root))})
    if len(candidates) < 20:
        raise ValueError('capture_needs_at_least_twenty_candidates')
    case = QualityCase(case_id=case_id, category=spec['category'], split=spec['split'], source_mode='marketplace_snapshot',
        collected_at=result['fetched_at'], request=spec['request'],search_query=spec['query'], requirements=spec['requirements'], deadline_seconds=259200,
        budget_scope=spec['budget_scope'], value_priorities=spec.get('value_priorities', []), limits=spec.get('limits', {}), candidates=candidates).model_dump()
    return case, {'detail_failures': failures, 'source': 'eBay Browse API', 'actual_unit_inspections': 0, 'real_model_requests': 0}
