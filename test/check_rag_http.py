import argparse
import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def check(api_url: str, rag_url: str) -> dict:
    ready = json.load(urllib.request.urlopen(rag_url + '/ready', timeout=30))
    assert ready['ready']
    results = []
    for enabled in (False, True):
        request = urllib.request.Request(api_url + '/retrieve',
            json.dumps({'query': 'How do I check carrier lock?', 'rerank': enabled}).encode(),
            {'Content-Type': 'application/json'})
        response = json.load(urllib.request.urlopen(request, timeout=30))
        assert response['evidence_scope'] == 'general_guidance_only'
        assert response['index_hash'] == ready['index_hash']
        assert len(response['results']) == 3
        assert any('carrier' in r['section_id'] for r in response['results'])
        assert all((r['rerank_score'] is not None) == enabled for r in response['results'])
        results.append(response)
    request = urllib.request.Request(api_url + '/retrieve', json.dumps({
        'query': 'Very Good Refurbished battery life minimum and OEM parts?',
        'scope': {'publisher': 'ebay', 'marketplace': 'US', 'category': 'cellphones',
                  'program': 'ebay_refurbished', 'condition_grade': 'very_good'}}).encode(),
        {'Content-Type': 'application/json'})
    response = json.load(urllib.request.urlopen(request, timeout=30))
    assert response['index_hash'] == ready['index_hash']
    assert response['evidence_scope'] == 'general_guidance_only'
    graded = [r for r in response['results'] if r.get('battery_life_minimum_pct') is not None]
    assert len(graded) == 1 and graded[0]['battery_life_minimum_pct'] == 85
    assert graded[0]['condition_grade'] == 'very_good' and graded[0]['page'] == 5
    results.append(response)
    for body in ({'query': ' '}, {'query': 'phone', 'top_k': 99}, {'query': 'phone ' * 300},
                 {'query': 'battery', 'scope': {'marketplace': 'UK'}},
                 {'query': 'battery', 'scope': {'condition_grade': 'good'}}):
        request = urllib.request.Request(api_url + '/retrieve', json.dumps(body).encode(), {'Content-Type': 'application/json'})
        try:
            urllib.request.urlopen(request, timeout=30)
            raise AssertionError('invalid query was accepted')
        except urllib.error.HTTPError as error:
            assert error.code == 422, error.code
    return {'checked_at': datetime.now(timezone.utc).isoformat(), 'status': 'passed',
            'backend': ready['backend'], 'ready': ready, 'results': results}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--api', default='http://127.0.0.1:18000')
    parser.add_argument('--rag', default='http://127.0.0.1:18001')
    parser.add_argument('--output', default='test/output/rag-http.json')
    parser.add_argument('--expected-backend', choices=('qdrant_local', 'qdrant_server'))
    args = parser.parse_args()
    result = check(args.api, args.rag)
    if args.expected_backend:
        assert result['backend'] == args.expected_backend
    output = ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({'status': result['status'], 'backend': result['backend'], 'report': str(output)}))


if __name__ == '__main__':
    main()
