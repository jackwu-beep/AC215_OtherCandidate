import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.investigator import Investigator
from inspectbeforebuy_api.llm import Completion, ModelSettings
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.tracking_store import Store
from scripts.replay_semantic_verifier import receipts


class AdaptedReplay:
    settings = ModelSettings('deepseek', 'https://replay.invalid', 'adapted-semantic-replay', 'fixture')

    def __init__(self, row):
        self.row, self.count = row, 0

    def complete(self, messages):
        self.count += 1
        decision = {'schema_version': 'investigation-decision-v1', 'checks': [], 'assertions': [],
            'assumptions': [], 'actions': [], 'disposition': 'FINISH', 'reason': 'Adapted historical semantic response.', 'review': None}
        if 'REVIEW ONLY.' in messages[0]['content']:
            decision['review'] = {'coverage_complete': True, 'unsupported_claims': [], 'unresolved_conflicts': [],
                'unverified_assumptions': [], 'reasonable_actions': True, 'reason': 'Fixture review; no real investigation quality claim.'}
        else:
            decision['checks'] = [{'attribute': 'battery_capacity_pct', 'question': 'Does the battery meet the explicit requirement?',
                'why_material': 'The buyer explicitly requires at least 90 percent.', 'requirement_id': 'battery',
                'importance': 'required', 'applicability': 'APPLICABLE', 'origin': 'buyer', 'evidence_kind': 'observation'}]
            decision['assertions'] = [{'attribute': fact['field'], 'source_id': 'received-reply',
                **{k: fact[k] for k in ('quote', 'number_quote', 'value', 'support', 'unit', 'time', 'certainty')}}
                for fact in self.row['response']['facts']]
        return Completion(decision, 'adapted-historical-replay', 'fixture-review', {},
            'adapted:' + str(self.row['original_request_id']) if self.count == 1 else 'fixture-review')


def run(destination):
    if destination.exists():
        raise ValueError('existing_replay_evidence_preserved')
    destination.mkdir(parents=True)
    rows = receipts('repaired')
    cases = json.loads((ROOT / 'test/fixtures/semantic_challenge/v1/scenarios.json').read_text())['cases']
    results = []
    for checksum, row in rows.items():
        text = row['text']
        case_id = next((c['id'] for c in cases if any(e['message'] == text for e in c['world_state']['pre_events'])), 'additional-' + checksum[:12])
        store = Store(destination / case_id, database_url='')
        model = AdaptedReplay(row)
        engine = Investigator(store, model=model, sources=FixtureSources([]))
        data = {'product': {'title': 'iPhone 13', 'model': 'iPhone 13', 'subject': 'replay-unit'},
            'intent': {'use': 'Battery health at least 90 percent, requiring observation evidence.',
                'requirements': [{'requirement_id': 'battery', 'attribute': 'battery_capacity_pct', 'operator': 'gte',
                    'target': 90, 'unit': 'percent', 'evidence_kind': 'observation'}]},
            'evidence': [{'evidence_id': 'received-reply', 'attribute': 'seller_reply', 'kind': 'seller_statement',
                'text': text, 'subject': 'replay-unit'}], 'is_simulated': True}
        record = engine.repo.create(data, 'adapted-' + case_id)
        engine.run_once()
        current = engine.repo.get(record['case_id'])
        expected = sorted((f['field'], f['value']) for f in row['response']['facts'] if f['support'] == 'SUPPORTED'
            and f['unit'] == 'offered' and f['time'] == 'current' and f['certainty'] == 'asserted')
        actual = sorted((f['attribute'], f['value']) for f in current['assertions'])
        result = {'case': case_id, 'fact_writeback_correct': actual == expected, 'valid_response_accepted': current['last_error'] is None,
            'expected_applied_facts': expected, 'actual_applied_facts': actual,
            'status': current['status'], 'error': current['last_error'], 'source_database': row['source_database'],
            'source_call_id': row['source_call_id'], 'original_request_id': row['original_request_id'],
            'adapted_historical_completions': 1, 'fixture_reviews': max(0, model.count - 1), 'provider_requests': 0}
        results.append(result)
        (store.root / 'observed.json').write_text(json.dumps({'state': current, 'trace': engine.repo.trace(record['case_id']),
            'result': result}, ensure_ascii=False, indent=2) + '\n')
    report = {'scope': 'new_engine_fact_ingestion_only_not_new_planning_or_action_quality', 'provider_requests': 0,
        'passed': sum(r['fact_writeback_correct'] and r['valid_response_accepted'] for r in results), 'cases': len(results), 'results': results}
    (destination / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({k: v for k, v in report.items() if k != 'results'}))
    return int(report['passed'] != report['cases'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    raise SystemExit(run(parser.parse_args().root))
