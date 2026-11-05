import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from contracts.buyer_profiles import SCHEMA_MODELS as PROFILE_SCHEMA_MODELS
from contracts.evidence_assessment import SCHEMA_MODELS as ASSESSMENT_SCHEMA_MODELS
from contracts.models import SCHEMA_MODELS as LEGACY_SCHEMA_MODELS
from contracts.vision_evidence import SCHEMA_MODELS as VISION_SCHEMA_MODELS
from contracts.investigation import SCHEMA_MODELS as INVESTIGATION_SCHEMA_MODELS
from contracts.purchase_goals import SCHEMA_MODELS as GOAL_SCHEMA_MODELS

SCHEMA_MODELS = LEGACY_SCHEMA_MODELS + PROFILE_SCHEMA_MODELS + ASSESSMENT_SCHEMA_MODELS + VISION_SCHEMA_MODELS + INVESTIGATION_SCHEMA_MODELS + GOAL_SCHEMA_MODELS


def export(check: bool = False) -> int:
    failed = False
    for model in SCHEMA_MODELS:
        schema = model.model_json_schema()
        schema['$schema'] = 'https://json-schema.org/draft/2020-12/schema'
        text = json.dumps(schema, indent=2, sort_keys=True) + '\n'
        path = ROOT / 'contracts' / f'{model.__name__}.schema.json'
        if check:
            if not path.is_file() or path.read_text() != text:
                print(f'{path.name}: missing or out of date', file=sys.stderr)
                failed = True
        else:
            path.write_text(text)
    if not failed:
        print(f'{len(SCHEMA_MODELS)} schemas: {"current" if check else "exported"}')
    return int(failed)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    raise SystemExit(export(parser.parse_args().check))
