import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.simulation.quality_capture import CaptureMarket, capture_case
from inspectbeforebuy_api.simulation.quality_bundle import validate_splits


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--specs', type=Path, required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--max-http-requests', type=int, default=44)
    args = parser.parse_args()
    if not 1 <= args.max_http_requests <= 2000:
        parser.error('max HTTP requests must be within 1..2000')
    args.root.mkdir(parents=True, exist_ok=True)
    specs = json.loads(args.specs.read_text())
    market = CaptureMarket(args.root, args.max_http_requests)
    cases, receipts = [], []
    for spec in specs:
        try:
            case, receipt = capture_case(args.root, spec, market)
            validate_splits(cases + [case])
            cases.append(case)
            receipts.append({'case_id': spec['case_id'], 'status': 'CAPTURED', **receipt})
        except Exception as error:
            receipts.append({'case_id': spec['case_id'], 'status': 'BLOCKED',
                'reason': getattr(error, 'code', None) or (str(error) if isinstance(error, ValueError) else type(error).__name__)})
            break
    if cases:
        (args.root / 'cases.json').write_text(json.dumps(cases, indent=2))
    report = {'cases_captured': len(cases), 'cases_requested': len(specs), 'real_model_requests': 0,
        'http_requests': len(market.state['requests']), 'http_limit': args.max_http_requests,
        'independently_annotated': False, 'results': receipts}
    (args.root / 'capture-report.json').write_text(json.dumps(report, indent=2))
    print(json.dumps(report))
    raise SystemExit(len(cases) != len(specs))
