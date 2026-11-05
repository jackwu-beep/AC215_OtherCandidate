import base64
import hashlib
import ipaddress
import json
import re
import socket
import subprocess
import sys
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

import httpx

from .config_env import runtime_env
from .ebay import plain_text


class SourceError(ValueError):
    pass


def stamp():
    return datetime.now(timezone.utc).isoformat()


def source_card(url, text, *, title='', kind='reference', model='', category='', fresh=False, origin='web'):
    text = text[:20000]
    checksum = hashlib.sha256(text.encode()).hexdigest()
    identity = hashlib.sha256((url + '\n' + checksum).encode()).hexdigest()
    return {'source_id': 'src_' + identity[:32], 'url': url, 'title': title[:500], 'text': text,
        'sha256': checksum, 'kind': kind, 'model': model, 'category': category,
        'fresh': fresh, 'retrieved_at': stamp(), 'origin': origin}


class SourceBackend:
    def __init__(self, *, transport=None, resolver=None, rag_url=None):
        self.transport, self.resolver = transport, resolver or socket.getaddrinfo
        self.env = runtime_env()
        self.rag_url = self.env.get('RAG_URL', 'http://rag:8001') if rag_url is None else rag_url

    def capabilities(self):
        provider = self.env.get('WEB_SEARCH_PROVIDER', 'exa')
        available = provider == 'exa' or provider == 'brave' and bool(self.env.get('BRAVE_SEARCH_API_KEY'))
        xhs = self.env.get('XHS_RETRIEVAL_ENABLED') == '1' and bool(self.env.get('XHS_BRIDGE_URL') and self.env.get('XHS_BRIDGE_TOKEN'))
        community_provider = self.env.get('COMMUNITY_SEARCH_PROVIDER', 'hybrid')
        community = available or xhs if community_provider == 'hybrid' else available if community_provider == 'public_web' else xhs if community_provider == 'xiaohongshu' else False
        return {'search_community': community, 'read_comments': xhs,
            'read_xiaohongshu': xhs, 'buyer_community_login_required': False,
            'community_provider': community_provider, 'community_scope': 'anecdotal_reference_only',
            'search_knowledge': bool(self.rag_url),
            'search_web': available, 'web_search_provider': provider,
            'read_source': True, 'supported_formats': ['text/html', 'text/plain', 'application/pdf'],
            'missing_web_configuration': ['BRAVE_SEARCH_API_KEY'] if provider == 'brave' and not available else []}

    def search_knowledge(self, query, category=''):
        try:
            with httpx.Client(timeout=20, trust_env=False, transport=self.transport) as client:
                response = client.post(self.rag_url.rstrip('/') + '/retrieve',
                    json={'query': query, 'top_k': 3})
                response.raise_for_status()
                body = response.json()
            if body.get('evidence_scope') != 'general_guidance_only':
                raise SourceError('knowledge_scope_invalid')
            results = []
            for row in body.get('results', [])[:3]:
                card = source_card(row['source_url'], row['text'], title=row.get('document_title', ''),
                    category=row.get('category', ''), kind=self.kind(row['source_url']), origin='frozen_knowledge')
                card.update(index_hash=body['index_hash'], applicability='must_review', fresh=False)
                results.append(card)
            return {'sources': results, 'index_hash': body['index_hash'], 'scope': 'general_guidance_only'}
        except (httpx.HTTPError, KeyError, TypeError, json.JSONDecodeError):
            raise SourceError('knowledge_unavailable') from None

    def search_web(self, query, category=''):
        provider = self.env.get('WEB_SEARCH_PROVIDER', 'exa')
        if provider == 'exa':
            from .exa_search import ExaError, ExaSearch
            try:
                try:
                    timeout = float(self.env.get('WEB_SEARCH_TIMEOUT_SECONDS', '20'))
                except (ValueError, TypeError):
                    raise SourceError('web_search_timeout_invalid') from None
                return ExaSearch(transport=self.transport, timeout=timeout).search(query, category)
            except ExaError as error:
                failure = SourceError(str(error))
                failure.retry_after = error.retry_after
                raise failure from None
        if provider != 'brave':
            raise SourceError('web_search_disabled' if provider == 'disabled' else 'web_search_provider_invalid')
        key = self.env.get('BRAVE_SEARCH_API_KEY')
        if not key:
            raise SourceError('web_search_configuration_missing:BRAVE_SEARCH_API_KEY')
        try:
            with httpx.Client(timeout=20, trust_env=False, transport=self.transport, follow_redirects=False) as client:
                response = client.get('https://api.search.brave.com/res/v1/web/search',
                    params={'q': query, 'count': 5}, headers={'X-Subscription-Token': key, 'Accept': 'application/json'})
                response.raise_for_status()
                body = response.json()
            return {'candidates': [{'url': r['url'], 'title': r.get('title', '')[:500],
                'snippet': r.get('description', '')[:1000], 'is_evidence': False}
                for r in body.get('web', {}).get('results', [])[:5]]}
        except (httpx.HTTPError, KeyError, TypeError, json.JSONDecodeError):
            raise SourceError('web_search_unavailable') from None

    def search_community(self, query, category=''):
        provider = self.env.get('COMMUNITY_SEARCH_PROVIDER', 'hybrid')
        upstream_unavailable = None
        if provider in ('hybrid', 'xiaohongshu') and self.env.get('XHS_RETRIEVAL_ENABLED') == '1':
            from .community_sources import CommunitySources
            try:
                return CommunitySources(self.env, self.transport).call('search', query)
            except SourceError as error:
                if provider == 'xiaohongshu':
                    raise
                upstream_unavailable = {'provider': 'xiaohongshu', 'action': 'search', 'reason': str(error),
                    'login_expiry_confirmed': False, 'buyer_login_required': False}
        if provider in ('public_web', 'hybrid'):
            if not self.capabilities()['search_web']:
                raise SourceError('community_retrieval_disabled')
            from .exa_search import ExaError, ExaSearch
            try:
                result = ExaSearch(transport=self.transport, timeout=20).search(query, category, purpose='community')
                if upstream_unavailable:
                    result['upstream_unavailable'] = upstream_unavailable
                return result
            except ExaError as error:
                failure = SourceError(str(error))
                failure.retry_after = error.retry_after
                raise failure from None
        raise SourceError('community_retrieval_disabled')

    def read_comments(self, url):
        from .community_sources import CommunitySources
        return CommunitySources(self.env, self.transport).call('comments', url)

    def kind(self, url):
        host = (urlsplit(url).hostname or '').lower()
        domains = {'support.apple.com': 'manufacturer_spec', 'helpguide.sony.net': 'manufacturer_spec',
            'cam.start.canon': 'manufacturer_spec', 'onlinemanual.nikonimglib.com': 'manufacturer_spec',
            'psref.lenovo.com': 'manufacturer_spec', 'support.lenovo.com': 'manufacturer_spec',
            'www.ebay.com': 'platform_policy', 'developer.ebay.com': 'platform_policy'}
        return domains.get(host, 'reference')

    def destination(self, url):
        try:
            parts = urlsplit(url)
            if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
                    or parts.port not in (None, 443) or parts.fragment):
                raise SourceError('source_url_rejected')
            addresses = {row[4][0] for row in self.resolver(parts.hostname, 443, type=socket.SOCK_STREAM)}
            if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):
                raise SourceError('source_address_rejected')
            return parts, sorted(addresses)[0]
        except (ValueError, OSError):
            raise SourceError('source_destination_unavailable') from None

    def read_source(self, url):
        if (urlsplit(url).hostname or '').lower() in ('www.xiaohongshu.com', 'xiaohongshu.com'):
            from .community_sources import CommunitySources
            return CommunitySources(self.env, self.transport).call('read', url)
        original = url
        try:
            with httpx.Client(timeout=20, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                for _ in range(4):
                    parts, address = self.destination(url)
                    request_url = httpx.URL(url).copy_with(host=address)
                    with client.stream('GET', request_url, headers={'Host': parts.hostname, 'Accept': 'text/html,text/plain'},
                            extensions={'sni_hostname': parts.hostname}) as response:
                        if response.status_code in (301, 302, 303, 307, 308):
                            url = urljoin(url, response.headers.get('location', ''))
                            continue
                        response.raise_for_status()
                        mime = response.headers.get('content-type', '').split(';')[0].strip()
                        if mime not in ('text/html', 'text/plain', 'application/pdf'):
                            raise SourceError('source_format_unsupported')
                        raw = bytearray()
                        for chunk in response.iter_bytes():
                            raw.extend(chunk)
                            if len(raw) > 1024 * 1024:
                                raise SourceError('source_size_limit')
                        if mime == 'application/pdf':
                            code = ('import sys; from io import BytesIO; from pypdf import PdfReader; '
                                'reader=PdfReader(BytesIO(sys.stdin.buffer.read())); '
                                'assert not reader.is_encrypted; '
                                'print("\\n".join((p.extract_text() or "") for p in reader.pages[:12])[:20000])')
                            try:
                                parsed = subprocess.run([sys.executable, '-I', '-c', code], input=raw,
                                    capture_output=True, timeout=10, check=False)
                            except (OSError, subprocess.TimeoutExpired):
                                raise SourceError('source_pdf_parse_unavailable') from None
                            if parsed.returncode:
                                raise SourceError('source_pdf_parse_failed')
                            text = parsed.stdout.decode('utf-8', errors='replace')
                        else:
                            text = raw.decode(response.encoding or 'utf-8', errors='replace')
                            if mime == 'text/html':
                                title = re.search(r'<title[^>]*>(.*?)</title>', text, re.I | re.S)
                                text = plain_text(text)
                                if title and text.strip() == plain_text(title[1]).strip():
                                    raise SourceError('source_body_unavailable')
                        if not text.strip():
                            raise SourceError('source_empty')
                        card = source_card(url, text, title=parts.hostname, kind=self.kind(url), origin='web', fresh=True)
                        card.update(requested_url=original, raw_sha256=hashlib.sha256(raw).hexdigest(), raw_base64=base64.b64encode(raw).decode(),
                            http_status=response.status_code, request_ids={k: v for k, v in response.headers.items()
                                if 'request-id' in k or 'correlation-id' in k})
                        if mime == 'application/pdf':
                            card.update(content_scope='pdf_text_excerpt', exhaustive=False, parser='pypdf-6.18.1', page_limit=12)
                        return {'sources': [card]}
                raise SourceError('source_redirect_limit')
        except httpx.HTTPError:
            raise SourceError('source_read_unavailable') from None


class FixtureSources:
    kind = SourceBackend.kind
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def capabilities(self):
        return {'search_knowledge': True, 'search_web': True, 'read_source': True, 'fixture': True}

    def search_knowledge(self, query, category=''):
        self.calls.append(('search_knowledge', query))
        return {'sources': [source_card(**r, origin='http_fixture') for r in self.rows
            if not category or r.get('category') == category]}

    def search_web(self, query, category=''):
        self.calls.append(('search_web', query))
        return {'candidates': [{'url': r['url'], 'title': r.get('title', ''), 'is_evidence': False} for r in self.rows]}

    def read_source(self, url):
        self.calls.append(('read_source', url))
        row = next((r for r in self.rows if r['url'] == url), None)
        if not row:
            raise SourceError('fixture_source_missing')
        return {'sources': [source_card(**row, origin='http_fixture')]}
