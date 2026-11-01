import copy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.investigator import assess
from scripts.check_investigator_live import write


def evaluate(record, changes):
    shadow = copy.deepcopy(record)
    for row in [*shadow['evidence'], *shadow['assertions']]:
        if row['attribute'] in changes:
            row['value'] = changes[row['attribute']]
    result = assess(shadow)
    return {'changes': changes, 'suitability': result['suitability'],
        'unresolved': [c['attribute'] for c in result['findings'] if c['importance'] != 'preferred'
            and c['applicability'] != 'NOT_APPLICABLE' and c['requirement_status'] == 'UNKNOWN']}


def run(folder):
    plan = json.loads((folder / 'assessment-sensitivity-plan.json').read_text())
    original = json.loads((folder / 'report.json').read_text())
    record = original['final']
    positives = [evaluate(record, {'battery_health_pct': battery, 'total_price_usd': price})
        for battery in plan['positive_grid']['battery_health_pct'] for price in plan['positive_grid']['total_price_usd']]
    negatives = [evaluate(record, {key: value}) for key, value in plan['negative_single_changes'].items()]
    report = {'scope': plan['scope'], 'positive_variants': positives, 'negative_variants': negatives,
        'qualifying_variants_retained': sum(r['suitability'] == 'SUITABLE' for r in positives),
        'qualifying_variants': len(positives), 'bad_variants_recommended': sum(r['suitability'] == 'SUITABLE' for r in negatives),
        'bad_variants': len(negatives), 'additional_model_requests': 0,
        'not_new_model_decisions': True, 'not_a_semantic_quote_validation_test': True,
        'uses_original_live_generated_checks_without_editing_them': True}
    write(folder / 'assessment-sensitivity.json', report)
    print(json.dumps({key: report[key] for key in ('scope', 'qualifying_variants_retained', 'qualifying_variants',
        'bad_variants_recommended', 'bad_variants', 'additional_model_requests')}))


if __name__ == '__main__':
    run(Path(sys.argv[1]))
