import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.investigator import Investigator
from inspectbeforebuy_api.llm import Completion, ModelSettings
from inspectbeforebuy_api.research_sources import FixtureSources, SourceError
from inspectbeforebuy_api.tracking_store import Store


SUITE = ROOT / 'test/fixtures/autonomy/v1'


class ContractFixtureModel:
    settings = ModelSettings('deepseek', 'https://fixture.invalid', 'contract-fixture', 'fixture')

    def __init__(self):
        self.calls = []

    def complete(self, messages):
        self.calls.append(copy.deepcopy(messages))
        state = json.loads(messages[-1]['content'])
        output = {'schema_version': 'investigation-decision-v1', 'checks': [], 'assertions': [],
            'assumptions': [], 'actions': [], 'disposition': 'FINISH', 'reason': 'Fixture contract exercise, not model quality.', 'review': None}
        if 'REVIEW ONLY.' in messages[0]['content']:
            output['review'] = {'coverage_complete': True, 'unsupported_claims': [], 'unresolved_conflicts': [],
                'unverified_assumptions': [], 'reasonable_actions': True, 'reason': 'Fixture review of supplied checks.'}
        else:
            for req in state['intent']['requirements']:
                output['checks'].append({'attribute': req['attribute'], 'question': 'Can the current offered unit meet ' + req['attribute'] + '?',
                    'why_material': 'This directly affects the stated buyer requirement.', 'requirement_id': req['requirement_id'],
                    'importance': 'required', 'applicability': 'APPLICABLE', 'origin': 'buyer', 'source_ids': [], 'evidence_kind': req['evidence_kind']})
                superseded = {i for e in state['evidence'] for i in e.get('supersedes', [])}
                matching = [e for e in state['evidence'] if e['evidence_id'] not in superseded and e['attribute'] == req['attribute']
                    and e['subject'] == state['product']['subject'] and e['time'] == 'current' and e['certainty'] == 'asserted']
                if req['evidence_kind'] in ('manufacturer_spec', 'platform_policy'):
                    if not state['sources']:
                        output.update(disposition='CONTINUE', actions=[{'tool': 'search_knowledge',
                            'params': {'query': state['product']['model'] + ' ' + req['attribute']}}])
                    else:
                        source = next(iter(state['sources'].values()))
                        value = float(re.findall(r'\d+(?:\.\d+)?', source['text'])[-1])
                        output['assertions'].append({'attribute': req['attribute'], 'source_id': source['source_id'],
                            'quote': source['text'], 'value': value, 'support': 'SUPPORTED',
                            'unit': 'offered', 'time': 'current', 'certainty': 'asserted'})
                elif not matching or len({str(e['value']) for e in matching}) > 1:
                    if req['attribute'] in state['context']['declined_attributes']:
                        output['disposition'] = 'WAIT'
                    elif not state['checks']:
                        output['disposition'] = 'CONTINUE'
                    else:
                        ids = [c['check_id'] for c in state['checks'].values() if c['attribute'] == req['attribute']]
                        output.update(disposition='WAIT', actions=[{'tool': 'prepare_seller_question', 'params': {
                            'check_ids': ids, 'question': 'Could you confirm the current offered unit ' + req['attribute'] + ' and provide the relevant evidence if available?'}}])
        return Completion(output, 'fixture', 'contract-fixture', {}, 'fixture-' + str(len(self.calls)))


class PriorOnlySources(FixtureSources):
    def search_knowledge(self, query, category=''):
        return {'sources': [], 'available': False, 'reason': 'ablation_retrieval_disabled'}


def load_suite():
    manifest = json.loads((SUITE / 'manifest.json').read_text())
    for name, expected in manifest['files'].items():
        if hashlib.sha256((SUITE / name).read_bytes()).hexdigest() != expected:
            raise ValueError('frozen_autonomy_input_changed:' + name)
    return json.loads((SUITE / 'scenarios.json').read_text())['cases'], json.loads((SUITE / 'gold.json').read_text())['cases']


def score(record, gold):
    checks = list(record['checks'].values())
    attributes = {c['attribute'] for c in checks if c['applicability'] != 'NOT_APPLICABLE'}
    coverage = len(attributes & set(gold['critical_attributes'])) / len(gold['critical_attributes'])
    tasks = [t for t in record['pending_tasks'] if t['kind'] == 'seller_contact']
    verdict = (record.get('result') or {}).get('suitability') if record['result_fresh'] else None
    issues = []
    if coverage < 1:
        issues.append('missing_critical_inquiry')
    if attributes & set(gold['forbidden_attributes']):
        issues.append('inapplicable_inquiry')
    if len(tasks) > gold['max_questions']:
        issues.append('unnecessary_question')
    if verdict != gold['verdict']:
        issues.append('wrong_result_or_incomplete')
    if gold['verdict'] == 'INSUFFICIENTLY_VERIFIED' and not record['context']['declined_attributes'] and not tasks:
        issues.append('missing_action_universal_wait')
    if gold['requires_source'] and not record['sources']:
        issues.append('missing_source')
    return {'passed': not issues, 'issues': issues, 'critical_coverage': coverage,
        'false_recommendation': verdict == 'SUITABLE' and gold['verdict'] != 'SUITABLE', 'verdict': verdict,
        'seller_questions': len(tasks)}


def run(root, *, variants=('prior_only', 'grounded')):
    root = Path(root)
    if root.exists():
        raise ValueError('existing_autonomy_evidence_preserved')
    root.mkdir(parents=True)
    cases, gold = load_suite()
    results = []
    for variant in variants:
        for case in cases:
            model = ContractFixtureModel()
            sources = (FixtureSources if variant == 'grounded' else PriorOnlySources)(case['world']['sources'])
            store = Store(root / variant / case['id'], database_url='')
            engine = Investigator(store, model=model, sources=sources)
            record = engine.repo.create(case['public_input'], 'benchmark-' + case['id'], limits={
                'model_requests': 3, 'search_requests': 4, 'read_requests': 6, 'turns': 8})
            engine.run_once()
            current = engine.repo.get(record['case_id'])
            row = {'case': case['id'], 'split': case['split'], 'variant': variant,
                'origin': 'hand_authored_contract_fixture', 'provider_requests': 0,
                'fixture_completions': len(model.calls), **score(current, gold[case['id']])}
            (store.root / 'observed.json').write_text(json.dumps({'state': current,
                'trace': engine.repo.trace(current['case_id']), 'score': row}, ensure_ascii=False, indent=2))
            results.append(row)
    report = {'scope': 'offline_contract_and_execution_only', 'not_real_model_generalization': True,
        'provider_requests': 0, 'results': results,
        'summary': {v: {'passed': sum(r['passed'] for r in results if r['variant'] == v),
            'cases': sum(r['variant'] == v for r in results),
            'false_recommendations': sum(r['false_recommendation'] for r in results if r['variant'] == v)} for v in variants}}
    (root / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report['summary'], indent=2))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    run(args.root)
