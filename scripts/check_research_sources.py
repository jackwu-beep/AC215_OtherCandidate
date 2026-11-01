import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.research_sources import SourceBackend, SourceError, stamp


def run(output, rag_url, url):
    if output.exists():
        raise ValueError('prior_source_evidence_preserved')
    backend = SourceBackend(rag_url=rag_url)
    report = {'at': stamp(), 'provider_requests': 0, 'capabilities': backend.capabilities(), 'checks': {}}
    for name, operation in [('knowledge', lambda: backend.search_knowledge('iPhone 13 battery health evidence', 'phone')),
            ('source_read', lambda: backend.read_source(url))]:
        try:
            result = operation()
            report['checks'][name] = {'status': 'passed' if result.get('sources') else 'empty', 'receipt': result}
        except SourceError as error:
            report['checks'][name] = {'status': 'failed', 'reason': str(error)}
    report['checks']['web_search'] = {'status': 'blocked', 'reason': 'web_search_disabled_or_unconfigured'}
    if backend.capabilities()['search_web']:
        try:
            report['checks']['web_search'] = {'status': 'passed', 'receipt': backend.search_web('site:support.apple.com iPhone 13 specifications')}
        except SourceError as error:
            report['checks']['web_search'] = {'status': 'failed', 'reason': str(error)}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({k: {f: v for f, v in row.items() if f != 'receipt'} for k, row in report['checks'].items()}, indent=2))
    return int(any(row['status'] == 'failed' for row in report['checks'].values()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--rag-url', default='http://127.0.0.1:8000')
    parser.add_argument('--url', default='https://support.apple.com/en-us/111872')
    args = parser.parse_args()
    raise SystemExit(run(args.output, args.rag_url, args.url))
