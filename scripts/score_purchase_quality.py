import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from contracts.purchase_quality import QualityCase, QualityGold, QualityTrace
from inspectbeforebuy_api.simulation.quality import evaluate


def read(path, contract):
    return [contract.model_validate(value).model_dump() for value in json.loads(path.read_text())]


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--cases', type=Path, required=True)
    parser.add_argument('--gold', type=Path, required=True)
    parser.add_argument('--traces', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--require-native', action='store_true')
    args = parser.parse_args()
    report = evaluate(read(args.cases, QualityCase), read(args.gold, QualityGold), read(args.traces, QualityTrace), require_native=args.require_native)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2))
    print(json.dumps({'passed': report['passed'], 'gates': report['gates'], 'summary': report['summary']}))
    raise SystemExit(not report['passed'])
