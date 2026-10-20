"""Run with the locked vision environment, directly or through the Make targets."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/vision/src'))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['models', 'prepare', 'train', 'evaluate', 'predict', 'activate'])
    parser.add_argument('--run-id')
    parser.add_argument('--image', type=Path)
    parser.add_argument('--view-type', default='front_screen')
    args = parser.parse_args()
    if args.command == 'models':
        from inspectbeforebuy_vision.model import bootstrap
        result = bootstrap(ROOT)
    elif args.command == 'prepare':
        from inspectbeforebuy_vision.preparation import prepare
        result = prepare(ROOT)
    elif args.command == 'train':
        from inspectbeforebuy_vision.training import train
        result = train(ROOT, args.run_id)
    elif args.command == 'activate':
        from inspectbeforebuy_vision.training import activate
        result = activate(ROOT, args.run_id)
    elif args.command == 'evaluate':
        from inspectbeforebuy_vision.training import evaluate
        result = evaluate(ROOT, ROOT / 'artifacts/vision' / args.run_id if args.run_id else None)
    else:
        from inspectbeforebuy_vision.model import Predictor
        if not args.image:
            parser.error('predict requires --image')
        result = Predictor(ROOT).predict(args.image.read_bytes(), args.view_type, args.image.name)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
