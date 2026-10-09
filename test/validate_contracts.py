import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from contracts.models import EvidenceBundle
from contracts.validation import check_sources
from scripts.export_schemas import export

FIXTURES = ROOT / 'test/fixtures/golden_v1'


def validate() -> dict:
    if export(check=True):
        raise ValueError('generated schemas do not match model definitions')
    expected = json.loads((FIXTURES / 'expected_assertions.json').read_text())['cases']
    bundles = {}
    for case, assertion in expected.items():
        path = FIXTURES / f'{case}.json'
        try:
            bundle = EvidenceBundle.model_validate_json(path.read_text())
            check_sources(bundle, ROOT)
            battery = next(r for r in bundle.results if r.field == 'battery_capacity_pct')
            actual = [battery.evidence_status, battery.requirement_status,
                      None if battery.observed is None else battery.observed.value]
            if actual != assertion:
                raise ValueError(f'expected battery contract {assertion}, found {actual}')
        except (ValidationError, ValueError, OSError, KeyError, StopIteration) as exc:
            raise ValueError(f'{path.name}: {exc}') from exc
        bundles[bundle.bundle_id] = bundle
        print(f'{case}: schema, sources and expected contract PASS')
    for bundle in bundles.values():
        if bundle.parent_bundle_id is None:
            continue
        parent = bundles.get(bundle.parent_bundle_id)
        if parent is None or parent.revision + 1 != bundle.revision:
            raise ValueError('parent bundle missing or revision is not consecutive')
        for field in ('listing_id', 'snapshot_version', 'source_id', 'title', 'description', 'asking_price'):
            if getattr(parent.listing, field) != getattr(bundle.listing, field):
                raise ValueError(f'{bundle.bundle_id}: reply changed listing snapshot {field}')
        if bundle.listing.images[:len(parent.listing.images)] != parent.listing.images:
            raise ValueError('reply overwrote initial images')
        for field in ('seller_claims', 'text_evidence', 'visual_evidence', 'guidelines', 'sources'):
            old, new = getattr(parent, field), getattr(bundle, field)
            if new[:len(old)] != old:
                raise ValueError(f'{bundle.bundle_id}: prior {field} were changed')
    return {'status': 'passed', 'scope': 'contract validation only; OCR and verifier not executed',
            'cases': list(expected), 'source_count': len(next(iter(bundles.values())).sources)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    try:
        report = validate()
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, indent=2) + '\n')
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
