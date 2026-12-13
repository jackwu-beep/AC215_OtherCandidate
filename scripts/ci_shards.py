"""Partition the complete API module inventory and verify every shard before merging."""
import argparse
import ast
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def api_modules(root):
    root = Path(root)
    names = ['test.' + p.stem for p in sorted((root / 'test').glob('test_*.py'))
             if p.stem not in {'test_cloud_training', 'test_vertex_pipeline'}]
    names.extend('services.api.tests.' + '.'.join(p.relative_to(root / 'services/api/tests').with_suffix('').parts)
                 for p in sorted((root / 'services/api/tests').rglob('test_*.py')))
    return names


def plan(root=ROOT, count=6, timings=None):
    if not 1 <= count <= 32:
        raise ValueError('shard count must be between 1 and 32')
    root = Path(root)
    names = api_modules(root)
    if len(names) < count:
        raise ValueError('not enough test modules for the requested shards')
    measured = timings or {}
    weighted = []
    for name in names:
        path = root.joinpath(*name.split('.')).with_suffix('.py')
        methods = sum(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith('test_')
                      for node in ast.walk(ast.parse(path.read_text())))
        weight = float(measured.get(name, max(1, methods)))
        if not math.isfinite(weight) or weight <= 0:
            raise ValueError('module weights must be positive finite numbers')
        weighted.append((name, weight))
    shards = [{'index': i, 'modules': [], 'weight': 0.0} for i in range(count)]
    for name, weight in sorted(weighted, key=lambda item: (-item[1], item[0])):
        target = min(shards, key=lambda shard: (shard['weight'], shard['index']))
        target['modules'].append(name)
        target['weight'] += weight
    for shard in shards:
        shard['modules'].sort()
    result = {'schema': 'ibb-api-shards-v1', 'count': count, 'modules': names, 'shards': shards,
              'balancing': 'measured module seconds when supplied; otherwise static test-method counts'}
    result['plan_id'] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result


def collect(root=ROOT, count=6, revision=None):
    root = Path(root).resolve()
    expected = plan(root, count)
    revision = revision or subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    output = root / 'test/output/ci/api'
    output.mkdir(parents=True, exist_ok=True)
    errors, reports, collected, skipped, timings = [], [], [], [], {}
    for shard in expected['shards']:
        index = shard['index']
        directory = output / 'shards' / str(index)
        try:
            summary = json.loads((directory / 'summary.json').read_text())
            inventory = json.loads((directory / 'discovery.json').read_text())
            if (summary.get('revision') != revision or summary.get('plan_id') != expected['plan_id']
                    or inventory.get('plan_id') != expected['plan_id']
                    or summary.get('shard_index') != index or summary.get('shard_count') != count
                    or inventory.get('shard_index') != index or inventory.get('shard_count') != count):
                raise ValueError('revision or shard identity mismatch')
            if inventory.get('modules') != shard['modules'] or summary.get('modules') != shard['modules']:
                raise ValueError('missing, duplicate or unexpected module assignment')
            tests = inventory.get('tests', [])
            if not tests or inventory.get('count') != len(tests) or summary.get('collected') != len(tests):
                raise ValueError('invalid collected-test inventory')
            if summary.get('tests') != len(tests):
                raise ValueError('not every collected test ran')
            if not summary.get('successful') or summary.get('failures') or summary.get('errors'):
                errors.append(f'shard {index}: tests failed')
            collected.extend(tests)
            skipped.extend(summary.get('skipped', []))
            timings.update(summary.get('module_timings_seconds', {}))
            reports.append(summary)
        except (OSError, ValueError, TypeError, KeyError) as error:
            errors.append(f'shard {index}: {error}')
    # A TestCase imported by two original modules may have the same unittest ID.
    # Preserve those original occurrences; module assignments themselves are disjoint.
    report = {'suite': 'api', 'revision': revision, 'shard_count': count, 'plan_id': expected['plan_id'],
              'tests': sum(row['tests'] for row in reports), 'collected': len(collected),
              'failures': sum(row.get('failures', 0) for row in reports),
              'errors': sum(row.get('errors', 0) for row in reports), 'skipped': skipped,
              'successful': len(reports) == count and not errors, 'validation_errors': errors,
              'module_count': len(expected['modules']), 'shards': reports,
              'slowest_shard_seconds': max((row.get('duration_seconds', 0) for row in reports), default=0)}
    (output / 'summary.json').write_text(json.dumps(report, indent=2) + '\n')
    (output / 'discovery.json').write_text(json.dumps({'suite': 'api', 'modules': expected['modules'],
        'tests': collected, 'count': len(collected), 'plan_id': expected['plan_id']}, indent=2) + '\n')
    (output / 'module-timings.json').write_text(json.dumps(timings, indent=2, sort_keys=True) + '\n')
    rows = ['## API shard execution', '', '| Shard | Tests | Seconds | Result |', '| --- | ---: | ---: | --- |']
    for row in reports:
        rows.append(f'| {row["shard_index"]} | {row["tests"]} | {row.get("duration_seconds", 0)} | '
                    + ('passed' if row['successful'] else 'failed') + ' |')
    rows.extend(['', *errors])
    (output / 'shards.md').write_text('\n'.join(rows) + '\n')
    print(json.dumps({key: value for key, value in report.items() if key != 'shards'}, indent=2))
    return report


def combine_coverage(root=ROOT, count=6):
    import coverage
    if not 1 <= count <= 32:
        raise ValueError('invalid shard count')
    root = Path(root).resolve()
    paths = [root / 'test/output/ci/api/shards' / str(i) / '.coverage' for i in range(count)]
    missing = [str(p.relative_to(root)) for p in paths if not p.is_file()]
    if missing:
        raise ValueError('missing shard coverage: ' + ', '.join(missing))
    previous = Path.cwd()
    try:
        os.chdir(root)
        for path in paths:
            data = coverage.CoverageData(basename=str(path))
            data.read()
            if not data.measured_files() or not any(data.lines(name) for name in data.measured_files()):
                raise ValueError('empty shard coverage: ' + str(path.relative_to(root)))
        cov = coverage.Coverage(config_file=str(root / '.coveragerc'))
        cov.combine(data_paths=[str(p) for p in paths], strict=True, keep=True)
        cov.save()
    finally:
        os.chdir(previous)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('plan', 'collect', 'combine'))
    parser.add_argument('--count', type=int, default=6)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.command == 'plan':
        result = plan(count=args.count)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps(result, indent=2))
    elif args.command == 'collect':
        return 0 if collect(count=args.count)['successful'] else 1
    else:
        combine_coverage(count=args.count)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
