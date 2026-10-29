import base64
import hashlib
import json
import re
from urllib.parse import urlsplit

import httpx

from .research_sources import SourceError, source_card


def note_id(url):
    try:
        p = urlsplit(url)
        match = re.fullmatch(r'/(?:explore|search_result)/([A-Za-z0-9_-]+)', p.path)
        if p.scheme != 'https' or p.hostname not in ('www.xiaohongshu.com', 'xiaohongshu.com') or p.username or p.password or p.port not in (None, 443) or not match:
            raise ValueError('invalid note')
        return match[1]
    except (ValueError, TypeError):
        raise SourceError('community_note_url_invalid') from None


class CommunitySources:
    def __init__(self, env, transport=None):
        self.url = env.get('XHS_BRIDGE_URL', '').rstrip('/')
        self.token = env.get('XHS_BRIDGE_TOKEN', '')
        self.transport = transport
        if env.get('XHS_RETRIEVAL_ENABLED') != '1' or not self.token:
            raise SourceError('community_retrieval_disabled')
        p = urlsplit(self.url)
        if p.scheme != 'http' or p.hostname not in ('127.0.0.1', 'localhost', '::1', 'host.docker.internal') or p.username or p.password or p.path or p.query or p.fragment:
            raise SourceError('community_bridge_url_invalid')

    def call(self, action, value):
        if action not in ('search', 'read', 'comments'):
            raise SourceError('community_action_forbidden')
        if action == 'search':
            if not isinstance(value, str) or not 3 <= len(value) <= 500 or value.startswith('-'):
                raise SourceError('community_query_invalid')
        else:
            note_id(value)
        try:
            with httpx.Client(timeout=50, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                with client.stream('POST', self.url + '/' + action, json={'value': value},
                        headers={'Authorization': 'Bearer ' + self.token}) as response:
                    if response.status_code != 200:
                        raise SourceError('community_bridge_http_' + str(response.status_code))
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw) > 2 * 1024 * 1024:
                            raise SourceError('community_response_size_limit')
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get('ok') is not True:
                code = (data.get('error') or {}).get('code', 'unavailable') if isinstance(data, dict) else 'invalid'
                raise SourceError('community_' + str(code).lower())
            if data.get('channel') != 'xiaohongshu' or data.get('action') != action or not isinstance(data.get('items'), list):
                raise SourceError('community_response_binding_invalid')
            receipt = {'provider': 'agent_reach_xiaohongshu', 'action': action,
                'response_sha256': hashlib.sha256(raw).hexdigest(), 'evidence_scope': 'community_anecdote'}
            if action == 'search':
                candidates = []
                for item in data['items'][:5]:
                    identity = note_id(item.get('url'))
                    candidates.append({'url': item['url'], 'note_id': identity, 'title': str(item.get('title', ''))[:500],
                        'snippet': '', 'is_evidence': False, 'origin': 'xiaohongshu_community'})
                return {'candidates': candidates, 'provider': 'agent_reach_xiaohongshu', 'receipt': receipt,
                    'raw_base64': base64.b64encode(raw).decode()}
            identity = note_id(value)
            texts = []
            for item in data['items'][:100]:
                if not isinstance(item, dict):
                    raise SourceError('community_response_invalid')
                if note_id(item.get('url')) != identity:
                    raise SourceError('community_note_binding_invalid')
                text = item.get('text')
                if isinstance(text, str) and text.strip():
                    metadata = item.get('raw') or {}
                    if not isinstance(metadata, dict):
                        raise SourceError('community_response_invalid')
                    role = 'Reply' if metadata.get('is_reply') else 'Comment'
                    texts.append((role + ': ' if action == 'comments' else '') + text.strip())
            if not texts:
                if action == 'comments' and not data['items']:
                    return {'sources': [], 'empty_loaded_comments': True, 'exhaustive': False, 'receipt': receipt}
                raise SourceError('community_empty_body' if action == 'read' else 'community_no_loaded_comments')
            card = source_card('https://www.xiaohongshu.com/explore/' + identity, '\n\n'.join(texts),
                title=str(data['items'][0].get('title') or ('Loaded comments' if action == 'comments' else 'Community note')),
                kind='reference', origin='xiaohongshu_community', fresh=True)
            card.update(note_id=identity, evidence_scope='community_anecdote', is_unit_evidence=False,
                retrieval_url=value,
                content_scope='loaded_comments' if action == 'comments' else 'note_body', exhaustive=False if action == 'comments' else None,
                raw_sha256=receipt['response_sha256'], raw_base64=base64.b64encode(raw).decode())
            return {'sources': [card], 'provider': 'agent_reach_xiaohongshu', 'receipt': receipt}
        except httpx.HTTPError:
            raise SourceError('community_bridge_unavailable') from None
        except (KeyError, TypeError, json.JSONDecodeError):
            raise SourceError('community_response_invalid') from None
