"""Isolated UI test server: synthetic eBay transport, real local OCR/Vision/RAG."""

import copy

import httpx
import uvicorn

from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.ebay import EbayClient, EbaySettings
from test.test_ebay import FakeBrowse


def main():
    single, group = FakeBrowse(), FakeBrowse()
    group.group = copy.deepcopy(group.group)
    for item in group.group['items']:
        item['itemId'] = item['itemId'].replace('123456789012', '223456789012')
        item['legacyItemId'] = '223456789012'
        item['primaryItemGroup']['itemGroupId'] = '223456789012'
    group.item = group.group['items'][0]

    def transport(request):
        is_group = (request.url.params.get('legacy_item_id') == '223456789012'
                    or request.url.params.get('item_group_id') == '223456789012')
        return (group if is_group else single)(request)

    ebay = EbayClient(EbaySettings('synthetic-client', 'synthetic-secret'), httpx.MockTransport(transport))
    app = create_app(ebay_client=ebay)
    uvicorn.run(app, host='0.0.0.0', port=8000)


if __name__ == '__main__':
    main()
