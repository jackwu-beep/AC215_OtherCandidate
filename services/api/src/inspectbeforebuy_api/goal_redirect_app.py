import os
import secrets
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from .cloud_identity import identity_token
from .kubernetes_entry import internal_api
from .ebay import parse_listing_url
from .observability import RequestLogging, configure


class HandoffToken(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field(pattern=r'^[A-Za-z0-9_-]{43}$')


def create_redirect_app(api_url=None, *, transport=None, token_provider=None):
    configure()
    target = (api_url or os.environ['API_URL']).rstrip('/')
    parsed = urlsplit(target)
    local = parsed.hostname in ('127.0.0.1', 'localhost')
    cluster = internal_api(target)
    if (parsed.scheme != 'https' and not (local and parsed.scheme == 'http') and not cluster or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path):
        raise ValueError('invalid_redirect_api_url')
    iam = not local and not cluster
    token_provider = token_provider or identity_token
    headers = {'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer',
        'X-Robots-Tag': 'noindex, nofollow', 'X-Content-Type-Options': 'nosniff'}
    app = FastAPI(title='InspectBeforeBuy listing redirect', docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(RequestLogging)

    @app.get('/health')
    @app.get('/outbound/health')
    def health():
        return {'service': 'listing-redirect', 'status': 'ok'}

    @app.get('/outbound', response_class=HTMLResponse)
    def landing():
        nonce = secrets.token_urlsafe(24)
        html = '''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Opening eBay · InspectBeforeBuy</title><body><h1>Opening the eBay listing…</h1>
<p id="status">Your purchase board stays open in the original tab.</p>
<noscript>Enable JavaScript to open this saved link, or return to your purchase board.</noscript>
<script nonce="NONCE">async function openListing() {
const token = new URLSearchParams(location.hash.slice(1)).get('token');
history.replaceState(null, '', location.pathname);
try {
if (!token || !/^[A-Za-z0-9_-]{43}$/.test(token)) throw new Error();
const result = await fetch('/outbound', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({token}), cache: 'no-store', credentials: 'omit'});
if (!result.ok) throw new Error();
const value = await result.json();
const destination = new URL(value.target);
if (destination.protocol !== 'https:' || destination.hostname !== 'www.ebay.com') throw new Error();
location.replace(destination.href);
} catch (_) { document.querySelector('h1').textContent = 'Unable to open this listing'; document.querySelector('#status').textContent = 'The link may have expired or the service is unavailable. Return to your original purchase tab and open the listing again.'; }
}
if (document.prerendering) document.addEventListener('prerenderingchange', openListing, {once:true}); else openListing();
</script></body></html>'''.replace('NONCE', nonce)
        policy = "default-src 'none'; script-src 'nonce-" + nonce + "'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        return HTMLResponse(html, headers={**headers, 'Content-Security-Policy': policy})

    @app.post('/outbound')
    def outbound(payload: HandoffToken, request: Request):
        upstream = {key: request.headers[key] for key in ('purpose', 'sec-purpose', 'sec-fetch-mode', 'sec-fetch-user', 'x-request-id') if key in request.headers}
        try:
            if iam:
                upstream['Authorization'] = 'Bearer ' + token_provider(target)
            with httpx.Client(timeout=15, trust_env=False, follow_redirects=False, transport=transport) as client:
                response = client.post(target + '/outbound', json=payload.model_dump(), headers=upstream)
            if response.status_code == 204:
                return Response(status_code=204, headers=headers)
            if response.status_code != 302:
                code = response.status_code if response.status_code in (404, 409, 410) else 503
                return JSONResponse({'detail': 'Listing link unavailable; return to your purchase board.'}, status_code=code, headers=headers)
            destination = response.headers.get('location', '')
            item, variant, canonical = parse_listing_url(destination)
            expected = 'https://www.ebay.com/itm/' + item + ('?var=' + variant if variant else '')
            if destination != expected:
                raise ValueError('invalid_listing_redirect')
            return JSONResponse({'target': destination}, headers=headers)
        except (httpx.HTTPError, ValueError):
            return JSONResponse({'detail': 'Listing service unavailable; return to your purchase board.'}, status_code=503, headers=headers)

    return app


def build_app():
    return create_redirect_app()
