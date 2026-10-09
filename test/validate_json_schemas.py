import json
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    validators = {}
    for path in sorted((ROOT / 'contracts').glob('*.schema.json')):
        schema = json.loads(path.read_text())
        Draft202012Validator.check_schema(schema)
        validators[path.name.removesuffix('.schema.json')] = Draft202012Validator(schema)
    cases = json.loads((ROOT / 'test/fixtures/golden_v1/expected_assertions.json').read_text())['cases']
    for case in cases:
        bundle = json.loads((ROOT / 'test/fixtures/golden_v1' / f'{case}.json').read_text())
        validators['EvidenceBundle'].validate(bundle)
        for model, field in (('CanonicalListing', 'listing'), ('BuyerRequirements', 'buyer_requirements')):
            validators[model].validate(bundle[field])
        for model, field in (('SellerClaim', 'seller_claims'), ('TextEvidence', 'text_evidence'),
                             ('VisualEvidence', 'visual_evidence'), ('GuidelinePassage', 'guidelines'),
                             ('RequirementResult', 'results'), ('SellerReply', 'replies'), ('ErrorDetail', 'errors')):
            for item in bundle[field]:
                validators[model].validate(item)
    validators['ErrorDetail'].validate({'code': 'invalid_model_output', 'message': 'Battery value is out of range',
                                       'field_path': 'battery_capacity_pct', 'retryable': False})
    print(f'{len(validators)} Draft 2020-12 schemas and {len(cases)} golden bundles: PASS')


if __name__ == '__main__':
    main()
