import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/vision/src'))

from inspectbeforebuy_vision.dataset import install


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=('install', 'audit'))
    args = parser.parse_args()
    try:
        source = json.loads((ROOT / 'data/manifests/vision_source_v1.json').read_text())
        report = install(ROOT, source)
        if args.command == 'audit':
            from inspectbeforebuy_vision.data_audit import audit
            report = audit(ROOT, source)
        output = ROOT / 'test/output' / f'vision_data_{args.command}.json'
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2) + '\n')
        keys = ('status', 'dataset_version', 'archive_sha256', 'files', 'cached', 'valid_images',
                'class_counts', 'cross_split_exact_groups', 'training_ready', 'pillow_version')
        print(json.dumps({k: report[k] for k in keys if k in report}, indent=2))
        print(f'Report: {output.relative_to(ROOT)}')
        return 0 if report['status'] == 'passed' else 1
    except (OSError, ValueError, ImportError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
