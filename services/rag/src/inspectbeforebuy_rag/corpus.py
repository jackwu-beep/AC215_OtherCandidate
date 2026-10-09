import hashlib
import json
import re
import shutil
import ssl
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup

SCOPE_FIELDS = ('publisher', 'marketplace', 'category', 'program', 'condition_grade')


def sha256(path: Path) -> str:
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256')
    return digest.hexdigest()


def digest_json(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(path.suffix + '.tmp')
    pending.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')
    pending.replace(path)


def clean_document(html: str, document: dict) -> list:
    soup = BeautifulSoup(html, 'html.parser')
    body = soup.select_one('#sections')
    if body is None or body.find('h1') is None:
        raise ValueError(f"{document['document_id']}: Apple article body not found")
    title = body.find('h1').get_text(' ', strip=True)
    sections, headings, used = [], {}, {}

    def add_section(heading):
        slug = re.sub(r'[^a-z0-9]+', '-', heading.lower()).strip('-') or 'overview'
        used[slug] = used.get(slug, 0) + 1
        section_id = document['document_id'] + ':' + slug
        if used[slug] > 1:
            section_id += f'-{used[slug]}'
        sections.append({'section_id': section_id, 'document_id': document['document_id'],
                         'document_title': title, 'heading': heading, 'source_url': document['url'],
                         'raw_sha256': document['sha256'], 'paragraphs': []})

    add_section('Overview')
    for block in body.find_all(['h2', 'h3', 'h4', 'p', 'li', 'table']):
        if block.find_parent(['li', 'table']) is not None:
            continue
        text = re.sub(r'\s+', ' ', block.get_text(' ', strip=True)).strip()
        if not text:
            continue
        if text.startswith(('Published Date:', 'Helpful?')):
            break
        if text.startswith('* See:'):
            continue
        if block.name.startswith('h'):
            if text.lower() in ('need more help?', 'additional information'):
                break
            level = int(block.name[1])
            headings = {key: value for key, value in headings.items() if key < level}
            headings[level] = text
            add_section(' > '.join(headings[key] for key in sorted(headings)))
        else:
            sections[-1]['paragraphs'].append(text)
    result = []
    for section in sections:
        if section['paragraphs']:
            section['text'] = '\n\n'.join(section.pop('paragraphs'))
            section['text_sha256'] = hashlib.sha256(section['text'].encode()).hexdigest()
            result.append(section)
    if len(result) < 2:
        raise ValueError(f"{document['document_id']}: insufficient cleaned article sections")
    return result


def clean_source(data: bytes, document: dict) -> list:
    parser = document.get('parser', 'apple_html')
    if parser == 'apple_html':
        sections = clean_document(data.decode('utf-8-sig'), document)
    elif parser == 'reviewed_pdf':
        if not data.startswith(b'%PDF-') or hashlib.sha256(data).hexdigest() != document['reviewed_sha256']:
            raise ValueError('PDF differs from the visually reviewed edition; review before importing')
        sections = []
        for entry in document['reviewed_sections']:
            sections.append({**entry, 'section_id': document['document_id'] + ':' + entry['slug'],
                'heading': entry['heading'], 'extraction_method': 'visually_reviewed_pdf_cells'})
    elif parser == 'ebay_html':
        soup = BeautifulSoup(data, 'html.parser')
        title = soup.find('h1')
        if title is None or title.get_text(' ', strip=True) != document['title']:
            raise ValueError('eBay article missing or challenge page returned')
        blocks = [b for b in soup.find_all(['h2', 'h3', 'h4', 'p', 'li', 'table'])
                  if b.find_parent(['li', 'table']) is None]
        sections = []
        for selection in document['selections']:
            matches = [i for i, b in enumerate(blocks) if b.name.startswith('h')
                       and b.get_text(' ', strip=True) == selection['source_heading']]
            if len(matches) != 1:
                raise ValueError('eBay section heading missing or ambiguous')
            paragraphs = []
            for block in blocks[matches[0] + 1:]:
                if block.name.startswith('h'):
                    break
                text = re.sub(r'\s+', ' ', block.get_text(' ', strip=True)).strip()
                if text and (not selection.get('item_prefix') or text.startswith(selection['item_prefix'])):
                    paragraphs.append(text)
            if not paragraphs:
                raise ValueError('selected eBay section is empty')
            sections.append({**selection, 'section_id': document['document_id'] + ':' + selection['slug'],
                'text': '\n\n'.join(paragraphs), 'extraction_method': 'selected_html_sections'})
    else:
        raise ValueError(f'unknown article parser: {parser}')
    for section in sections:
        section.update({'document_id': document['document_id'], 'document_title': document.get('title', section.get('document_title')),
            'source_url': document['url'], 'raw_sha256': document['sha256'],
            'source_edition': document.get('source_edition', 'snapshot'),
            'fetched_at': document['fetched_at'] if 'fetched_at' in document else None,
            'evidence_scope': 'general_guidance_only'})
        for key in SCOPE_FIELDS:
            section.setdefault(key, document.get(key, 'any'))
        section['text_sha256'] = hashlib.sha256(section['text'].encode()).hexdigest()
        for key in ('slug', 'source_heading', 'item_prefix'):
            section.pop(key, None)
    return sections


def collect(root: Path) -> dict:
    config = json.loads((root / 'config/rag_sources.json').read_text())
    version = config['corpus_version']
    manifest_path = root / 'data/manifests' / f'{version}.json'
    old = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
    if old and old['source_config_sha256'] != sha256(root / 'config/rag_sources.json'):
        raise ValueError('source configuration changed; choose a new corpus version')
    previous = {d['document_id']: d for d in old['documents']} if old else {}
    context = ssl.create_default_context()
    if sys.platform == 'darwin' and ssl.get_default_verify_paths().cafile is None:
        context = ssl.create_default_context(cafile='/etc/ssl/cert.pem')

    def fetch(source):
        suffix = '.pdf' if source.get('parser') == 'reviewed_pdf' else '.html'
        path = root / 'data/corpus/raw' / version / (source['document_id'] + suffix)
        document = previous.get(source['document_id'])
        metadata = path.with_suffix('.metadata.json')
        if document is None and source.get('reuse_snapshot') and not path.exists():
            prior = json.loads((root / 'data/manifests' / (source['reuse_snapshot'] + '.json')).read_text())
            cached = next(d for d in prior['documents'] if d['document_id'] == source['document_id'])
            raw = root / cached['raw_path']
            if cached['url'] != source['url'] or sha256(raw) != cached['sha256']:
                raise ValueError('reused snapshot differs from the frozen source')
            document = {**cached, **source}
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(metadata, document)
            shutil.copyfile(raw, path)
        if document is None and metadata.exists():
            document = json.loads(metadata.read_text())
            if any(document.get(key) != source[key] for key in ('document_id', 'url')):
                raise ValueError('cached article metadata differs from configured source')
        if path.exists():
            if document is None or sha256(path) != document['sha256']:
                raise ValueError(f"unverified cached article: {source['document_id']}")
        else:
            request = urllib.request.Request(source['url'], headers={'User-Agent': 'InspectBeforeBuy/0.1 (academic corpus collection)'})
            with urllib.request.urlopen(request, timeout=45, context=context) as response:
                data = response.read(5 * 1024 * 1024 + 1)
                final_url = response.url
            if len(data) > 5 * 1024 * 1024:
                raise ValueError('article exceeds the collection size limit')
            observed = hashlib.sha256(data).hexdigest()
            if document and observed != document['sha256']:
                raise ValueError('live article differs from the frozen hash; use the saved snapshot or a new corpus version')
            document = document or {**source, 'sha256': observed,
                                    'fetched_at': datetime.now(timezone.utc).isoformat(),
                                    'resolved_url': final_url, 'size_bytes': len(data)}
            clean_source(data, document)
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(metadata, document)
            path.write_bytes(data)
        document = {**document, **source}
        sections = clean_source(path.read_bytes(), document)
        return {**document, 'raw_path': path.relative_to(root).as_posix(),
                'title': sections[0]['document_title']}, sections

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(fetch, config['documents']))
    documents = [item[0] for item in results]
    sections = [section for _, group in results for section in group]
    output = root / 'data/processed' / version / 'sections.jsonl'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(''.join(json.dumps(section, ensure_ascii=False) + '\n' for section in sections))
    manifest = {'corpus_version': version, 'source_config_sha256': sha256(root / 'config/rag_sources.json'),
                'documents': documents, 'sections': len(sections), 'sections_sha256': sha256(output),
                'sections_path': output.relative_to(root).as_posix(),
                'redistribution': 'snapshots and cleaned text are local; this manifest records provenance'}
    manifest['corpus_hash'] = digest_json({'documents': [(d['document_id'], d['sha256']) for d in documents],
                                          'sections_sha256': manifest['sections_sha256']})
    write_json(manifest_path, manifest)
    return manifest
