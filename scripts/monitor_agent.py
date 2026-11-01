import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]
from inspectbeforebuy_api.monitoring import summarize


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Read-only Agent monitoring; missing usage remains unknown')
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--budget', type=Path)
    parser.add_argument('--case-id')
    args = parser.parse_args()
    print(json.dumps(summarize(args.root, budget_path=args.budget, case_id=args.case_id), indent=2))
