"""Publish complete backend coverage and untested functions before enforcing 70%."""
import argparse
import ast
import io
import json
from pathlib import Path
import subprocess
import sys

import coverage

ROOT = Path(__file__).resolve().parents[1]
MINIMUM = 70.0
SUITES = ('api', 'rag', 'vision')


def gap_report(root, report, output):
    """Describe executable body lines; a covered def line alone is not a tested function."""
    modules = []
    for name, data in sorted(report['files'].items()):
        if not data['missing_lines']:
            continue
        missing = set(data['missing_lines'])
        executed = set(data['executed_lines'])
        functions = []
        class Visitor(ast.NodeVisitor):
            def __init__(self):
                self.scope = []

            def visit_ClassDef(self, node):
                self.scope.append(node.name)
                self.generic_visit(node)
                self.scope.pop()

            def visit_FunctionDef(self, node):
                self.scope.append(node.name)
                body = set(range(node.body[0].lineno, node.end_lineno + 1))
                uncovered = sorted(body & missing)
                if uncovered:
                    functions.append({'function': '.'.join(self.scope), 'line': node.lineno,
                                      'status': 'partial' if body & executed else 'unexecuted',
                                      'missing_lines': uncovered})
                self.generic_visit(node)
                self.scope.pop()

            visit_AsyncFunctionDef = visit_FunctionDef
        Visitor().visit(ast.parse((root / name).read_text()))
        modules.append({'module': name, 'percent_covered': data['summary']['percent_covered'],
                        'missing_lines': sorted(missing), 'functions': functions})
    (output / 'coverage-gaps.json').write_text(json.dumps({'modules': modules,
        'scope': 'Line coverage; partial functions can lack branches. Function ranges can overlap.'}, indent=2) + '\n')
    rows = ['## Backend testing gaps', '',
            'Every source module is measured. These functions contain uncovered executable body lines;',
            '`unexecuted` means no executable body line ran. Line coverage does not prove branch coverage.', '']
    for module in modules:
        rows.extend([f"### `{module['module']}` — {module['percent_covered']:.2f}%", '',
                     'Missing lines: ' + ', '.join(map(str, module['missing_lines'])), ''])
        rows.extend(f"- `{f['function']}` (line {f['line']}): **{f['status']}**; missing "
                    + ', '.join(map(str, f['missing_lines'])) for f in module['functions'])
        rows.append('')
    (output / 'coverage-gaps.md').write_text('\n'.join(rows) + '\n')


def publish(root=ROOT, suite='api'):
    if suite not in SUITES:
        raise ValueError('unknown backend coverage suite')
    root = Path(root).resolve()
    source = f'services/{suite}/src'
    output = root / 'test/output/ci' / suite
    output.mkdir(parents=True, exist_ok=True)
    receipt = {'suite': suite, 'minimum_percent': MINIMUM, 'successful': False, 'errors': []}
    previous = Path.cwd()
    try:
        import os
        os.chdir(root)
        config = '.coveragerc' if suite == 'api' else f'config/coverage-{suite}.ini'
        cov = coverage.Coverage(config_file=str(root / config))
        sources = cov.get_option('run:source')
        if sources != [source] or cov.get_option('run:omit') or cov.get_option('report:omit'):
            raise ValueError(f'coverage must include all {source} without omitted modules')
        threshold = cov.get_option('report:fail_under')
        if threshold < MINIMUM:
            raise ValueError('coverage threshold must be at least 70 percent')
        receipt['minimum_percent'] = threshold
        cov.load()
        if not cov.get_data().measured_files():
            raise ValueError('no measured coverage data; tests did not produce a usable report')
        # Export every format independently. A failed exporter must not hide the others.
        for name, export in (('xml', cov.xml_report), ('json', cov.json_report), ('html', cov.html_report)):
            try:
                export()
            except Exception as error:
                receipt['errors'].append(name + ': ' + str(error))
        buffer = io.StringIO()
        percent = cov.report(file=buffer, output_format='markdown')
        text = buffer.getvalue()
        (output / 'coverage.md').write_text(text)
        summary = os.environ.get('GITHUB_STEP_SUMMARY')
        if summary:
            with open(summary, 'a') as stream:
                stream.write(text)
        report = json.loads((output / 'coverage.json').read_text())
        gap_report(root, report, output)
        expected = {p.relative_to(root).as_posix() for p in (root / source).rglob('*.py')}
        reported = {Path(name).resolve().relative_to(root).as_posix() for name in report['files']}
        missing = sorted(expected - reported)
        if missing:
            receipt['errors'].append('backend source files missing from coverage report')
        unexpected = sorted(reported - expected)
        if unexpected:
            receipt['errors'].append('unexpected source files dilute the backend coverage denominator')
        receipt.update(percent_covered=percent, expected_source_files=len(expected),
                       reported_source_files=len(reported), missing_source_files=missing,
                       totals=report['totals'], threshold_passed=percent >= threshold,
                       unexpected_source_files=unexpected,
                       inventory_complete=not missing,
                       revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip())
        receipt['successful'] = percent >= threshold and not receipt['errors']
    except Exception as error:
        receipt['errors'].append(type(error).__name__ + ': ' + str(error))
    finally:
        import os
        os.chdir(previous)
        (output / 'coverage-verification.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt, indent=2))
    return 0 if receipt['successful'] else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('suite', choices=SUITES, nargs='?', default='api')
    sys.exit(publish(suite=parser.parse_args().suite))
