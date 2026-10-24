"""Read one current eBay Production listing through the application preview API.

Default previews configuration. --run obtains an application token, searches for
one item and reads its details. Creates no tracker, messages, orders or purchases.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.ebay import EbayClient, EbayError, EbaySettings


def check(client, report, listing_url=None):
    if client.settings.environment != 'production':
        raise EbayError(422, 'ebay_production_required', 'This acceptance requires Production configuration.')
    client.token()
    report['checks']['application_oauth'] = True
    if not listing_url:
        search = client.get('item_summary/search', {'q': 'iPhone 13 unlocked', 'category_ids': '9355', 'limit': '1'})
        items = search.get('itemSummaries') or []
        item_id = items[0].get('itemId', '') if items else ''
        match = re.fullmatch(r'v1\|(\d{9,15})\|(\d+)', item_id)
        if not match:
            raise EbayError(502, 'ebay_live_search_empty_or_invalid', 'Search returned no usable item.')
        listing_url = 'https://www.ebay.com/itm/' + match[1]
        if match[2] != '0':
            listing_url += '?var=' + match[2]
        report['checks']['browse_search'] = True
    from fastapi.testclient import TestClient
    with tempfile.TemporaryDirectory(prefix='ibb-ebay-live-') as directory, patch.dict(os.environ, {
            'LLM_PROVIDER': 'offline', 'LLM_AUTH_MODE': 'api_key',
            'IBB_DATABASE_URL': '', 'IBB_GCS_BUCKET': '', 'TRACKING_ROOT': directory}):
        from inspectbeforebuy_api.main import create_app
        app = create_app(Path(directory), 'http://127.0.0.1:9', 'http://127.0.0.1:9', client, agent_background=False)
        with TestClient(app) as api:
            response = api.post('/ebay/previews', json={'url': listing_url})
            if response.status_code != 201:
                code = response.json().get('code', 'ebay_preview_failed')
                raise EbayError(response.status_code, code, 'Application preview did not succeed.')
            preview = response.json()
            item = preview['items'][0]
            if not item.get('title') or not preview.get('sha256'):
                raise EbayError(502, 'ebay_preview_missing_evidence', 'Preview lacks title or source hash.')
            report['checks']['application_preview'] = True
            report['listing'] = {key: preview.get(key) for key in ('canonical_url', 'legacy_item_id', 'fetched_at', 'sha256', 'requires_variant_selection')}
            report['listing'].update(title=item['title'], listing_facts=item.get('listing_facts'),
                                     gallery_images=len(item.get('gallery', [])))
            if api.get('/trackers').json():
                raise EbayError(500, 'ebay_check_created_tracker', 'Read-only check unexpectedly created a tracker.')
            report['checks']['no_tracker_created'] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--env-file', type=Path)
    parser.add_argument('--listing-url')
    parser.add_argument('--output', type=Path, default=ROOT / 'test/output/ebay-live.json')
    args = parser.parse_args()
    if args.env_file:
        os.environ['IBB_ENV_FILE'] = str(args.env_file.resolve())
    settings = EbaySettings.from_env()
    report = {'status': 'preview', 'checks': {}, 'environment': settings.environment,
        'marketplace': settings.marketplace, 'configured': settings.configured,
        'credentials_present': {'EBAY_CLIENT_ID': bool(settings.client_id), 'EBAY_CLIENT_SECRET': bool(settings.client_secret)}}
    if not args.run:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    try:
        check(EbayClient(settings), report, args.listing_url)
        report['status'] = 'passed'
    except EbayError as error:
        report.update(status='blocked' if error.code == 'ebay_not_configured' else 'failed', reason_code=error.code, application_status=error.status)
    except Exception as error:
        report.update(status='failed', reason_code=type(error).__name__)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
