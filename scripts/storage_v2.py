"""Run storage migration/comparison or an object reconciliation report."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.storage_migration import compare, migrate
from inspectbeforebuy_api.tracking_store import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['migrate', 'compare', 'reconcile', 'recover-orphan'])
    parser.add_argument('--source-root', type=Path)
    parser.add_argument('--target-root', type=Path, required=True)
    parser.add_argument('--sha256')
    args = parser.parse_args()
    try:
        target = Store(args.target_root)
        if args.command in ('migrate', 'compare'):
            if args.source_root is None:
                parser.error('--source-root is required')
            if args.source_root.resolve() == args.target_root.resolve():
                raise ValueError('source_and_target_roots_must_differ')
            report = (migrate if args.command == 'migrate' else compare)(args.source_root, target)
        elif args.command == 'recover-orphan':
            if not args.sha256:
                parser.error('--sha256 is required')
            report = target.artifacts.recover_orphan(args.sha256)
        else:
            report = target.artifacts.reconcile()
        print(json.dumps(report, indent=2))
        return 1 if report.get('matches') is False else 0
    except (OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
