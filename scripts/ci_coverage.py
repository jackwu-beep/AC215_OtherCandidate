"""Publish all coverage formats, verify the complete API denominator, then enforce 50%."""
import io
import json
from pathlib import Path
import subprocess
import sys

import coverage

ROOT = Path(__file__).resolve().parents[1]
MINIMUM = 50.0


def publish(root=ROOT):
    root = Path(root).resolve()
    output = root / 'test/output/ci/api'
    output.mkdir(parents=True, exist_ok=True)
    receipt = {'minimum_percent': MINIMUM, 'successful': False, 'errors': []}
    previous = Path.cwd()
    try:
        import os
        os.chdir(root)
        cov = coverage.Coverage(config_file=str(root / '.coveragerc'))
        sources = cov.get_option('run:source')
        if sources != ['services/api/src'] or cov.get_option('run:omit') or cov.get_option('report:omit'):
            raise ValueError('coverage must include all services/api/src without omitted modules')
        if cov.get_option('report:fail_under') < MINIMUM:
            raise ValueError('coverage threshold must be at least 50 percent')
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
        expected = {p.relative_to(root).as_posix() for p in (root / 'services/api/src').rglob('*.py')}
        reported = {Path(name).resolve().relative_to(root).as_posix() for name in report['files']}
        missing = sorted(expected - reported)
        if missing:
            receipt['errors'].append('API source files missing from coverage report')
        receipt.update(percent_covered=percent, expected_source_files=len(expected),
                       reported_source_files=len(reported), missing_source_files=missing,
                       totals=report['totals'], threshold_passed=percent >= MINIMUM,
                       inventory_complete=not missing,
                       revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip())
        receipt['successful'] = percent >= MINIMUM and not receipt['errors']
    except Exception as error:
        receipt['errors'].append(type(error).__name__ + ': ' + str(error))
    finally:
        import os
        os.chdir(previous)
        (output / 'coverage-verification.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt, indent=2))
    return 0 if receipt['successful'] else 1


if __name__ == '__main__':
    sys.exit(publish())
