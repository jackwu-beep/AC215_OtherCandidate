"""Run real Vision training and evaluation with opt-in W&B experiment tracking."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/vision/src'))

from inspectbeforebuy_vision.wandb_tracking import run_experiment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True, help='New immutable model/experiment name')
    parser.add_argument('--entity', help='Your W&B workspace/team name; or set WANDB_ENTITY')
    parser.add_argument('--project', default='inspectbeforebuy-ms3')
    parser.add_argument('--mode', choices=['online', 'offline'], default='online')
    parser.add_argument('--tracking-root', type=Path, default=ROOT / 'test/output/experiment-tracking')
    args = parser.parse_args()
    result = run_experiment(ROOT, args.run_id, entity=args.entity, project=args.project,
                            mode=args.mode, tracking_root=args.tracking_root)
    print(json.dumps(result, indent=2))
    print('Dashboard: ' + (result['wandb_url'] or 'offline only; not uploaded to W&B'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
