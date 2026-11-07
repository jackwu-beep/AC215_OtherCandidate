"""Read-only Browse connector and conservative source-preserving normalization."""

import base64
import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, urlsplit

import httpx

from contracts.buyer_profiles import normalize_phone_model, normalize_storage_gb, normalize_usd_money
from .tracking_store import now
from .config_env import runtime_env


class EbayError(Exception):
    def __init__(self, status, code, message, retry_after=None):
        self.status, self.code, self.message, self.retry_after = status, code, message, retry_after
        super().__init__(message)


@dataclass(frozen=True)
class EbaySettings:
    client_id: str = field(default='', repr=False)
    client_secret: str = field(default='', repr=False)
    environment: str = 'production'
    marketplace: str = 'EBAY_US'

    @classmethod
    def from_env(cls):
        env = runtime_env()
        return cls(env.get('EBAY_CLIENT_ID', ''), env.get('EBAY_CLIENT_SECRET', ''),
                   env.get('EBAY_ENVIRONMENT', 'production'), env.get('EBAY_MARKETPLACE_ID', 'EBAY_US'))

    @property
    def configured(self):
        return bool(self.client_id and self.client_secret and self.environment in ('production', 'sandbox')
                    and self.marketplace == 'EBAY_US')

    @property
    def origin(self):
        return 'https://api.ebay.com' if self.environment == 'production' else 'https://api.sandbox.ebay.com'


def parse_listing_url(value, environment='production'):
    try:
        url = urlsplit(value.strip())
        hosts = {'ebay.com', 'www.ebay.com'} if environment == 'production' else {'sandbox.ebay.com', 'www.sandbox.ebay.com'}
        if (url.scheme != 'https' or url.hostname not in hosts or url.username or url.password
                or url.port not in (None, 443)):
            raise ValueError()
        match = re.fullmatch(r'/itm/(?:[^/]+/)?(\d{9,15})/?', url.path)
        if not match:
            raise ValueError()
        variants = parse_qs(url.query, keep_blank_values=True).get('var', [])
        if variants and (len(variants) != 1 or not re.fullmatch(r'\d{9,15}', variants[0])):
            raise ValueError()
        item_id, variant = match[1], variants[0] if variants else None
        host = 'www.ebay.com' if environment == 'production' else 'www.sandbox.ebay.com'
        return item_id, variant, f'https://{host}/itm/{item_id}' + (f'?var={variant}' if variant else '')
    except (ValueError, AttributeError):
        raise ValueError('Use a full HTTPS eBay US /itm/ listing URL; shortened links are not supported.') from None


def content_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def safe_image_url(value):
    try:
        url = urlsplit(value)
        return (url.scheme == 'https' and bool(url.hostname) and
                (url.hostname == 'ebayimg.com' or url.hostname.endswith('.ebayimg.com'))
                and not url.username and not url.password and url.port in (None, 443))
    except (ValueError, TypeError):
        return False


class EbayClient:
    def __init__(self, settings=None, transport=None):
        self.settings = settings or EbaySettings.from_env()
        self.transport = transport
        self._token, self._expires = '', 0
        self._lock = threading.Lock()

    def _client(self):
        return httpx.Client(timeout=httpx.Timeout(20, connect=5), trust_env=False,
                            follow_redirects=False, transport=self.transport)

    def search(self, query, *, country='US', postal_code=None, limit=20, offset=0):
        if not isinstance(query, str) or not 2 <= len(query.strip()) <= 300:
            raise ValueError('invalid_marketplace_query')
        if not re.fullmatch(r'[A-Z]{2}', country) or not 1 <= limit <= 50:
            raise ValueError('invalid_marketplace_search')
        if type(offset) is not int or not 0 <= offset <= 10000:
            raise ValueError('invalid_marketplace_offset')
        filters = 'buyingOptions:{FIXED_PRICE},deliveryCountry:' + country
        if postal_code:
            if not re.fullmatch(r'[A-Za-z0-9 -]{2,12}', postal_code):
                raise ValueError('invalid_delivery_postal_code')
            filters += ',deliveryPostalCode:' + postal_code
        params = {'q': query, 'limit': str(limit), 'filter': filters}
        if offset:
            params['offset'] = str(offset)
        raw = self.get('item_summary/search', params)
        return {'query': query, 'fetched_at': now(), 'marketplace': self.settings.marketplace,
            'offset': offset, 'next_offset': offset + limit if raw.get('next') and offset + limit <= 10000 else None,
            'items': (raw.get('itemSummaries') or [])[:limit], 'raw': raw, 'sha256': content_hash(raw)}

    def detail(self, item_id):
        from urllib.parse import quote
        if not isinstance(item_id, str) or not re.fullmatch(r'v1\|\d+\|\d+', item_id):
            raise ValueError('invalid_marketplace_item_id')
        raw = self.get('item/' + quote(item_id, safe=''))
        if raw.get('itemId') != item_id:
            raise EbayError(502, 'ebay_item_mismatch', 'eBay returned an unexpected item identity.')
        return {'item': normalize_item(raw), 'raw': raw, 'fetched_at': now(), 'sha256': content_hash(raw)}

    def _json(self, method, url, **kwargs):
        try:
            with self._client() as client, client.stream(method, url, **kwargs) as response:
                if response.status_code >= 300:
                    status = response.status_code
                    if status == 429:
                        retry = response.headers.get('Retry-After', '')
                        raise EbayError(429, 'ebay_rate_limited', 'eBay rate limit reached. Try again later.',
                                        retry if retry.isdigit() and len(retry) <= 6 else None)
                    if status in (401, 403):
                        raise EbayError(status, 'ebay_access_denied',
                            'eBay rejected authentication or Browse API access. Check the keyset environment and application permissions.')
                    if status in (404, 410):
                        raise EbayError(404, 'ebay_item_unavailable', 'eBay could not return this listing or selected variant.')
                    if status == 400:
                        raise EbayError(422, 'ebay_request_rejected', 'eBay rejected this item or variant. Check the listing URL.')
                    raise EbayError(502, 'ebay_upstream_error', 'eBay could not complete the request. Try again later.')
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > 4 * 1024 * 1024:
                        raise EbayError(502, 'ebay_response_too_large', 'eBay returned an oversized listing response.')
                result = json.loads(data)
                if not isinstance(result, dict):
                    raise ValueError()
                return result
        except httpx.TimeoutException:
            raise EbayError(504, 'ebay_timeout', 'eBay timed out. Retry the preview; no tracker was added.') from None
        except httpx.HTTPError:
            raise EbayError(502, 'ebay_network_error', 'Could not connect to eBay. Retry the preview.') from None
        except (ValueError, UnicodeError):
            raise EbayError(502, 'ebay_invalid_response', 'eBay returned an unreadable response.') from None

    def token(self):
        if not self.settings.configured:
            raise EbayError(503, 'ebay_not_configured', 'Configure the eBay client ID, client secret and US marketplace in the API environment.')
        with self._lock:
            if self._token and time.monotonic() < self._expires:
                return self._token
            result = self._json('POST', self.settings.origin + '/identity/v1/oauth2/token',
                auth=(self.settings.client_id, self.settings.client_secret),
                data={'grant_type': 'client_credentials', 'scope': 'https://api.ebay.com/oauth/api_scope'})
            token, expires = result.get('access_token'), result.get('expires_in')
            if not isinstance(token, str) or not token or type(expires) not in (int, float) or expires <= 0:
                raise EbayError(502, 'ebay_invalid_token_response', 'eBay did not return a usable application token.')
            self._token, self._expires = token, time.monotonic() + max(0, expires - 60)
            return token

    def get(self, path, params=None):
        for attempt in range(2):
            try:
                return self._json('GET', self.settings.origin + '/buy/browse/v1/' + path,
                    params=params, headers={'Authorization': 'Bearer ' + self.token(),
                        'X-EBAY-C-MARKETPLACE-ID': self.settings.marketplace, 'Accept-Language': 'en-US'})
            except EbayError as error:
                if error.status != 401 or attempt:
                    raise
                with self._lock:
                    self._token, self._expires = '', 0

    def fetch(self, url):
        legacy_id, variant_id, canonical_url = parse_listing_url(url, self.settings.environment)
        params = {'legacy_item_id': legacy_id}
        if variant_id:
            params['legacy_variation_id'] = variant_id
        raw = self.get('item/get_item_by_legacy_id', params)
        responses = [{'path': 'item/get_item_by_legacy_id', 'params': params, 'payload': raw}]
        if not isinstance(raw.get('itemId'), str) or not re.fullmatch(r'v1\|' + legacy_id + r'\|\d+', raw['itemId']):
            raise EbayError(502, 'ebay_item_mismatch', 'eBay returned an unexpected item identity.')
        if variant_id and raw['itemId'].split('|')[-1] != variant_id:
            raise EbayError(502, 'ebay_variant_mismatch', 'eBay did not return the requested variant.')
        group_info = raw.get('primaryItemGroup') or {}
        if not isinstance(group_info, dict):
            raise EbayError(502, 'ebay_invalid_group', 'eBay returned unreadable variant metadata.')
        group_id = group_info.get('itemGroupId')
        items, requires_selection = [raw], bool(not variant_id and raw['itemId'].split('|')[-1] != '0')
        if group_id and not variant_id:
            group = self.get('item/get_items_by_item_group', {'item_group_id': str(group_id)})
            responses.append({'path': 'item/get_items_by_item_group', 'params': {'item_group_id': str(group_id)}, 'payload': group})
            items = group.get('items')
            if not isinstance(items, list) or not items or len(items) > 500:
                raise EbayError(502, 'ebay_invalid_group', 'eBay did not return usable variant choices.')
            if any(not isinstance(i, dict) or not isinstance(i.get('itemId'), str)
                   or not re.fullmatch(r'v1\|' + legacy_id + r'\|\d+', i['itemId']) for i in items):
                raise EbayError(502, 'ebay_invalid_group', 'eBay returned inconsistent variant identities.')
            requires_selection = True
        try:
            normalized = [normalize_item(i) for i in items]
        except (TypeError, AttributeError, KeyError):
            raise EbayError(502, 'ebay_invalid_response', 'eBay returned unreadable item details.') from None
        return {'canonical_url': canonical_url, 'legacy_item_id': legacy_id,
                'marketplace': self.settings.marketplace, 'environment': self.settings.environment,
                'fetched_at': now(), 'raw': responses, 'sha256': content_hash(responses),
                'requires_variant_selection': requires_selection, 'items': normalized}

    def download_image(self, url):
        if not safe_image_url(url):
            raise EbayError(422, 'ebay_image_url_rejected', 'Only HTTPS eBay-hosted listing images can be imported.')
        try:
            # Separate, credential-free request. Redirects are deliberately not followed.
            with self._client() as client, client.stream('GET', url) as response:
                if response.status_code != 200:
                    raise EbayError(502, 'ebay_image_unavailable', 'A selected photo could not be downloaded. Retry or deselect it.')
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > 5 * 1024 * 1024:
                        raise EbayError(422, 'ebay_image_too_large', 'A selected photo exceeds the existing 5 MiB image limit.')
                return base64.b64encode(data).decode()
        except httpx.HTTPError:
            raise EbayError(502, 'ebay_image_unavailable', 'A selected photo could not be downloaded. Retry or deselect it.') from None


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden += 1
        elif tag in ('br', 'p', 'div', 'li', 'tr', 'td', 'h1', 'h2', 'h3') and not self.hidden:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.hidden = max(0, self.hidden - 1)
        elif tag in ('p', 'div', 'li', 'tr', 'td') and not self.hidden:
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain_text(value):
    parser = PlainText()
    parser.feed(value if isinstance(value, str) else '')
    return '\n'.join(line.strip() for line in ''.join(parser.parts).splitlines() if line.strip())


def usd(value):
    if (not isinstance(value, dict) or value.get('currency') != 'USD'
            or value.get('convertedFromCurrency', 'USD') != 'USD' or not isinstance(value.get('value'), str)):
        return None
    try:
        return normalize_usd_money(value['value']).model_dump(mode='json')
    except ValueError:
        return None


def normalize_item(raw):
    """Map advertised data only; unknowns never become inferred device facts."""
    title, seller = raw.get('title'), (raw.get('seller') or {}).get('username')
    if not isinstance(title, str) or not title.strip() or not isinstance(seller, str) or not seller.strip():
        raise EbayError(502, 'ebay_incomplete_listing', 'eBay returned a listing without its title or seller.')
    warnings, pointers, facts = [], {}, {'model': None, 'storage_gb': None, 'item_price': usd(raw.get('price')),
        'shipping_price': None, 'sale_type': 'auction' if 'AUCTION' in (raw.get('buyingOptions') or []) else
        'fixed_price' if 'FIXED_PRICE' in (raw.get('buyingOptions') or []) else 'unknown'}
    aspects = [a for a in (raw.get('localizedAspects') or []) if isinstance(a, dict)
               and isinstance(a.get('name'), str) and isinstance(a.get('value'), str)]
    for key, names, normalize in (('model', {'model'}, normalize_phone_model),
            ('storage_gb', {'storage capacity'}, normalize_storage_gb)):
        candidates = [(i, a) for i, a in enumerate(raw.get('localizedAspects') or [])
                      if isinstance(a, dict) and str(a.get('name', '')).lower() in names]
        values = []
        for i, aspect in candidates:
            try:
                value = normalize(aspect.get('value'))
                values.append(value)
            except (ValueError, TypeError):
                warnings.append(f'Ambiguous {key} item specific retained without a typed value.')
        if candidates and len(values) == len(candidates) and len(set(values)) == 1:
            facts[key] = values[0]
            pointers[key] = [f'/localizedAspects/{i}/value' for i, a in candidates]
    shipping = raw.get('shippingOptions') or []
    costs = [usd(s.get('shippingCost')) for s in shipping if isinstance(s, dict)]
    if (shipping and len(costs) == len(shipping) and all(c is not None for c in costs)
            and all(s.get('shippingCostType') == 'FIXED' for s in shipping)
            and len({json.dumps(c, sort_keys=True) for c in costs}) == 1):
        facts['shipping_price'] = costs[0]
        pointers['shipping_price'] = [f'/shippingOptions/{i}/shippingCost' for i in range(len(shipping))]
    else:
        warnings.append('Shipping total is unknown or depends on destination/service; no free-shipping assumption was made.')
    if facts['item_price'] is None:
        warnings.append('No supported exact USD item price; budget remains unknown.')
    if facts['sale_type'] != 'fixed_price':
        warnings.append('This is not an established fixed-price purchase; a bid does not establish the budget.')
    pointers['item_price'] = ['/price']
    pointers['sale_type'] = ['/buyingOptions']
    description = plain_text(raw.get('description', raw.get('shortDescription', '')))
    specifics = '\n'.join(a['name'] + ': ' + a['value'] for a in aspects)
    condition = raw.get('conditionDescription') or ''
    text = '\n\n'.join(s for s in (description, condition, specifics) if s)
    if len(text) > 20000:
        warnings.append('Assessment text was truncated to 20,000 characters; the complete API response is retained.')
        text = text[:20000]
    gallery = []
    for source in [raw.get('image')] + (raw.get('additionalImages') or []):
        if isinstance(source, dict) and safe_image_url(source.get('imageUrl')) and source['imageUrl'] not in gallery:
            gallery.append(source['imageUrl'])
    unavailable = None
    try:
        if raw.get('itemEndDate') and datetime.fromisoformat(raw['itemEndDate'].replace('Z', '+00:00')) <= datetime.now(timezone.utc):
            unavailable = 'The listing end time has passed. Fetch an active listing before importing.'
    except (ValueError, TypeError):
        warnings.append('The listing end time could not be interpreted.')
    availability = raw.get('estimatedAvailabilities') or []
    if availability and all(a.get('estimatedAvailabilityStatus') == 'OUT_OF_STOCK'
            or a.get('estimatedAvailableQuantity') == 0 or a.get('estimatedRemainingQuantity') == 0 for a in availability):
        unavailable = 'eBay reports this item or variant out of stock.'
    if unavailable:
        warnings.append(unavailable)
    return {'item_id': raw['itemId'], 'title': title[:500], 'seller': seller[:160],
            'description': text, 'condition': raw.get('condition', ''), 'aspects': aspects,
            'listing_facts': facts, 'fact_sources': pointers, 'gallery': gallery,
            'warnings': warnings, 'price_display': raw.get('price'), 'shipping_options': shipping,
            'unavailable_reason': unavailable}
