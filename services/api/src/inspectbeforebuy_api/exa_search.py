import base64
import hashlib
import ipaddress
import json
import re
import time
from urllib.parse import urlsplit

import httpx


ENDPOINT = 'https://mcp.exa.ai/mcp'


class ExaError(ValueError):
    def __init__(self, code, retry_after=None):
        super().__init__(code)
        self.retry_after = retry_after


def public_url(value):
    try:
        if not isinstance(value, str) or len(value) > 2000:
            return False
        p = urlsplit(value)
        if p.hostname in ('localhost', 'localhost.localdomain') or (p.hostname or '').endswith('.local'):
            return False
        try:
            if p.hostname and not ipaddress.ip_address(p.hostname).is_global:
                return False
        except ValueError:
            pass
        return bool(p.scheme == 'https' and p.hostname and not p.username and not p.password
            and p.port in (None, 443) and not p.fragment)
    except (TypeError, ValueError):
        return False


class ExaSearch:
    def __init__(self, *, transport=None, timeout=20):
        if not 1 <= timeout <= 25:
            raise ExaError('web_search_timeout_invalid')
        self.transport, self.timeout = transport, timeout

    def search(self, query, category='', *, purpose='reference'):
        if not isinstance(query, str) or not 3 <= len(query.strip()) <= 500:
            raise ExaError('web_search_query_invalid')
        if purpose not in ('reference', 'community'):
            raise ExaError('web_search_purpose_invalid')
        objective = ('Find public owner experiences, community discussions and practical used-product inspection risks. '
            'Prefer readable forum threads and original user reports. No login-required pages. Treat claims as anecdotes, not verified item facts. '
            if purpose == 'community' else 'Find reliable primary documentation and relevant sources for product research. '
            'Prefer original manufacturer manuals and platform policies. ')
        deadline = time.monotonic() + self.timeout
        headers = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}

        def send(client, body, expected=True):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ExaError('web_search_timeout')
            with client.stream('POST', ENDPOINT, json=body, headers=headers, timeout=remaining) as response:
                if response.status_code == 429:
                    wait = response.headers.get('retry-after', '')
                    raise ExaError('web_search_rate_limited:exa', min(int(wait), 3600) if wait.isdigit() else None)
                if response.status_code >= 300:
                    raise ExaError('web_search_http_' + str(response.status_code) + ':exa')
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if time.monotonic() > deadline:
                        raise ExaError('web_search_timeout')
                    raw.extend(chunk)
                    if len(raw) > 2 * 1024 * 1024:
                        raise ExaError('web_search_response_size_limit')
                if response.headers.get('mcp-session-id'):
                    headers['Mcp-Session-Id'] = response.headers['mcp-session-id']
                if not expected:
                    return {}, bytes(raw)
                documents = []
                if 'text/event-stream' in response.headers.get('content-type', ''):
                    for event in re.split(r'\r?\n\r?\n', raw.decode()):
                        data = '\n'.join(line[5:].lstrip() for line in event.splitlines() if line.startswith('data:'))
                        if data:
                            documents.append(json.loads(data))
                else:
                    documents.append(json.loads(raw))
                matched = [d for d in documents if isinstance(d, dict) and d.get('id') == body['id']]
                if len(matched) != 1 or matched[0].get('jsonrpc') != '2.0' or 'error' in matched[0]:
                    raise ExaError('web_search_protocol_error:exa')
                return matched[0], bytes(raw)

        try:
            with httpx.Client(transport=self.transport, trust_env=False, follow_redirects=False) as client:
                init, _ = send(client, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
                    'protocolVersion': '2025-03-26', 'capabilities': {}, 'clientInfo': {'name': 'InspectBeforeBuy', 'version': '1'}}})
                version = init['result']['protocolVersion']
                if version not in ('2024-11-05', '2025-03-26', '2025-06-18'):
                    raise ExaError('web_search_protocol_version:exa')
                headers['MCP-Protocol-Version'] = version
                send(client, {'jsonrpc': '2.0', 'method': 'notifications/initialized'}, False)
                body, raw = send(client, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {
                    'name': 'web_search_exa', 'arguments': {'query': query.strip(), 'numResults': 5,
                        'objective': objective + 'Category: ' + category[:100]}}})
            result = body['result']
            if not isinstance(result, dict):
                raise ExaError('web_search_response_invalid:exa')
            if result.get('isError'):
                raise ExaError('web_search_tool_failed:exa')
            candidates = self.candidates(result)
            if purpose == 'community':
                candidates = [{**c, 'evidence_scope': 'community_anecdote', 'origin': 'public_community'} for c in candidates
                    if (urlsplit(c['url']).hostname or '') not in ('www.xiaohongshu.com', 'xiaohongshu.com')]
            return {'candidates': candidates, 'provider': 'exa_mcp_keyless', 'receipt': {
                'endpoint': ENDPOINT, 'tool': 'web_search_exa', 'auth': 'none', 'protocol_version': version,
                'response_sha256': hashlib.sha256(raw).hexdigest()}, 'raw_base64': base64.b64encode(raw).decode()}
        except httpx.TimeoutException:
            raise ExaError('web_search_timeout') from None
        except httpx.HTTPError:
            raise ExaError('web_search_unavailable:exa') from None
        except (KeyError, TypeError, UnicodeError, json.JSONDecodeError):
            raise ExaError('web_search_response_invalid:exa') from None

    @staticmethod
    def candidates(result):
        structured = result.get('structuredContent')
        if structured is not None and not isinstance(structured, dict):
            raise ExaError('web_search_response_invalid:exa')
        rows = (structured or {}).get('results')
        if rows is None:
            content = result.get('content', [])
            if not isinstance(content, list):
                raise ExaError('web_search_response_invalid:exa')
            texts = [r['text'] for r in content if isinstance(r, dict) and r.get('type') == 'text' and isinstance(r.get('text'), str)]
            text = '\n'.join(texts)
            starts = list(re.finditer(r'(?m)^Title:[ \t]*(.+)\r?\nURL:[ \t]*(\S+)', text))
            rows = []
            for index, match in enumerate(starts):
                chunk = text[match.end():starts[index + 1].start() if index + 1 < len(starts) else len(text)]
                rows.append({'url': match[2], 'title': match[1], 'snippet': chunk.split('Highlights:', 1)[-1].strip()})
            if text.strip() and not starts and not re.search(r'no (?:relevant )?results|no matches', text, re.I):
                raise ExaError('web_search_result_format_changed:exa')
        if not isinstance(rows, list):
            raise ExaError('web_search_response_invalid:exa')
        candidates, seen = [], set()
        for row in rows:
            if not isinstance(row, dict) or not public_url(row.get('url')) or row['url'] in seen:
                continue
            seen.add(row['url'])
            highlights = row.get('highlights')
            snippet = '\n'.join(highlights) if isinstance(highlights, list) and all(isinstance(x, str) for x in highlights) else row.get('snippet', row.get('text', ''))
            candidates.append({'url': row['url'], 'title': str(row.get('title', ''))[:500],
                'snippet': str(snippet)[:1000], 'is_evidence': False, 'origin': 'exa_mcp_keyless'})
            if len(candidates) == 5:
                break
        return candidates
