import argparse
import copy
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT / 'services/app/src'), str(ROOT)]

from fastapi.testclient import TestClient

from inspectbeforebuy_api.agent.tools import ToolRuntime, digest
from inspectbeforebuy_api.investigation_prompts import PLANNER_PROMPT_VERSION, REVIEWER_PROMPT_VERSION
from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.research_sources import SourceBackend
from inspectbeforebuy_api.tracking_store import Store
from inspectbeforebuy_app.investigation_view import presentation
from scripts.check_investigator_live import Capture, write
from scripts.check_llm_live import network_preflight


SOURCE = 'https://support.apple.com/en-us/111872'
EVENT = 'role-recall-positive-20261101'
SUBJECT = 'simulated-selected-iphone13-value-unit'


def scenario():
    values = [
        ('storage_gb', 128, 'Storage settings on this offered unit show 128 GB.'),
        ('carrier_unlocked', True, 'The offered unit shows No SIM restrictions; an alternate carrier SIM works.'),
        ('activation_lock_disabled', True, 'The offered unit was erased, activated and set up without the previous owner account.'),
        ('basic_functions_working', True, 'On the offered unit, calls, mobile data, GPS, Wi-Fi, Bluetooth, both cameras, Face ID, microphone, speakers, touch and Lightning charging passed inspection.'),
        ('screen_intact', True, 'The offered unit screen and back have no cracks or display defects; touch works across the entire screen.'),
        ('parts_history_clear', True, 'The offered unit Parts and Service History has no unknown-part or repair warnings.'),
        ('liquid_damage_absent', True, 'The independent inspection of the offered unit found no liquid damage or corrosion.'),
        ('current_software_working', True, 'The offered unit has the current available security update installed and works after setup.'),
    ]
    evidence = [{'evidence_id': 'inspection-' + key, 'attribute': key, 'value': value, 'kind': 'observation',
        'text': text, 'subject': SUBJECT, 'time': 'current', 'certainty': 'asserted'} for key, value, text in values]
    evidence += [
        {'evidence_id': 'price-confirmed', 'attribute': 'total_price_usd', 'value': 160, 'kind': 'buyer_confirmation',
            'text': 'The buyer verified the selected offered unit price is USD 160 including shipping, before tax.',
            'subject': SUBJECT, 'time': 'current', 'certainty': 'asserted'},
        {'evidence_id': 'ownership-confirmed', 'attribute': 'ownership_clear', 'value': True, 'kind': 'buyer_confirmation',
            'text': 'The buyer checked ownership documentation and the offered unit IMEI; ownership and blacklist checks passed.',
            'subject': SUBJECT, 'time': 'current', 'certainty': 'asserted'},
        {'evidence_id': 'terms-confirmed', 'attribute': 'return_terms_acceptable', 'value': True, 'kind': 'buyer_confirmation',
            'text': 'The buyer reviewed and accepted the stated return terms and seller history for this listing.',
            'subject': SUBJECT, 'time': 'current', 'certainty': 'asserted'},
        {'evidence_id': 'battery-seller', 'attribute': 'battery_health_pct', 'value': 93, 'kind': 'seller_statement',
            'text': 'The seller says this offered unit has maximum battery capacity of 93 percent; the matching observation has not arrived.',
            'subject': SUBJECT, 'time': 'current', 'certainty': 'asserted'},
    ]
    requirements = [
        ('battery', 'battery_health_pct', 'gte', 90, 'observation'),
        ('storage', 'storage_gb', 'gte', 128, 'observation'),
        ('carrier', 'carrier_unlocked', 'eq', True, 'observation'),
        ('activation', 'activation_lock_disabled', 'eq', True, 'observation'),
        ('functions', 'basic_functions_working', 'eq', True, 'observation'),
        ('price', 'total_price_usd', 'lte', 200, 'buyer_confirmation'),
    ]
    world = {'product': {'title': 'Used iPhone 13 128 GB, unlocked, USD 160 delivered before tax',
        'model': 'iPhone 13', 'category': 'phone', 'subject': SUBJECT,
        'description': 'Single selected handset. USD 160 including shipping before tax. Minor cosmetic scuffs. '
            'The buyer-supplied comparison snapshot has equivalent inspected 128 GB unlocked units at USD 190, 200 and 210 delivered before tax. '
            'These prices are simulated test inputs, not current market quotations. Read the supplied unit inspection records. '
            'Manufacturer specifications are available at ' + SOURCE},
        'intent': {'use': 'I need a reliable everyday phone for calls, maps, messaging and photos. '
            'At least 128 GB, unlocked, battery health at least 90%, and at most USD 200 including shipping before tax. '
            'Minor cosmetic scuffs are fine. I already own a working Lightning cable and compatible charger. '
            'Help me keep worthwhile options and request only evidence that could change this purchase decision.',
            'requirements': [{'requirement_id': identity, 'attribute': key, 'operator': operator, 'target': target,
                'evidence_kind': kind} for identity, key, operator, target, kind in requirements]},
        'evidence': evidence, 'is_simulated': True}
    update = {'evidence_id': 'battery-observed', 'attribute': 'battery_health_pct', 'value': 93,
        'kind': 'observation', 'text': 'The independent inspector verified the Battery Health screen on this same offered unit: Maximum Capacity 93%.',
        'subject': SUBJECT, 'time': 'current', 'certainty': 'asserted'}
    critical = [key for _, key, _, _, _ in requirements] + ['screen_intact', 'parts_history_clear',
        'liquid_damage_absent', 'ownership_clear', 'current_software_working']
    return world, update, {'positive_opportunities': 1, 'initial_suitability': 'INSUFFICIENTLY_VERIFIED',
        'final_suitability': 'SUITABLE', 'critical_attributes': critical,
        'initial_missing_observation': 'battery_health_pct', 'final_actual_battery': 93,
        'value_basis': {'currency': 'USD', 'offered_price': 160, 'comparison_prices': [190, 200, 210],
            'discount_to_snapshot_median': .2, 'all_prices_simulated': True},
        'must_not_require': ['new_charger', 'new_cable', 'perfect_cosmetics'],
        'scope': 'one predefined positive opportunity; not market-wide retrieval recall or price valuation'}


def settings():
    planner = replace(ModelSettings.from_env('planner'), max_output_tokens=8192)
    reviewer = ModelSettings.from_env('reviewer')
    if not planner.configured or not reviewer.configured or planner.provider == 'offline' or reviewer.provider == 'offline':
        raise ValueError('configured_live_models_required')
    return planner, reviewer


def source_backend():
    source = SourceBackend(rag_url='http://127.0.0.1:9')
    source.rag_url = ''
    source.env.update(WEB_SEARCH_PROVIDER='disabled', COMMUNITY_SEARCH_PROVIDER='disabled', XHS_RETRIEVAL_ENABLED='0')
    return source


def prepare(folder):
    folder = folder.resolve()
    planner, reviewer = settings()
    world, update, gold = scenario()
    files = [ROOT / 'contracts/investigation.py', *sorted((ROOT / 'services/api/src/inspectbeforebuy_api').rglob('*.py')), Path(__file__)]
    freeze = {'authorized_additional_model_requests': 3, 'no_automatic_retries': True,
        'product_evidence_and_comparison_prices_simulated': True, 'gold_not_sent_to_model': True,
        'roles': {'planner': planner.execution_config(), 'reviewer': reviewer.execution_config()},
        'prompt_versions': {'planner': PLANNER_PROMPT_VERSION, 'reviewer': REVIEWER_PROMPT_VERSION},
        'initial_input': world, 'evidence_event': update, 'gold': gold,
        'source_sha256': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}
    path = folder / 'freeze.json'
    if path.exists():
        if json.loads(path.read_text()) != freeze:
            raise ValueError('frozen_live_acceptance_changed')
    else:
        folder.mkdir(parents=True)
        folder.chmod(0o700)
        write(path, freeze)
    budget = ProviderBudget(folder / 'provider-budget.sqlite3', limit=3)
    return planner, reviewer, world, update, gold, budget


class LedgerModel:
    def __init__(self, settings, role, folder, budget):
        self.settings, self.role, self.budget = settings, role, budget
        self.capture = Capture(folder / 'raw')
        self.native = JsonModel(settings, transport=self.capture)

    def complete(self, messages):
        def request(value):
            with self.budget.connect() as db:
                self.capture.identity = db.execute('SELECT MAX(id) FROM provider_requests').fetchone()[0]
            return self.native._complete(value)
        return self.budget.complete(request, messages, 1, self.role)


def make_app(folder, planner=None, reviewer=None):
    with patch.dict(os.environ, {'LLM_PROVIDER': 'offline', 'IBB_DATABASE_URL': '', 'IBB_GCS_BUCKET': '',
            'IBB_PROVIDER_BUDGET_DB': '', 'IBB_STAGING_FIXTURES': '0', 'IBB_INVESTIGATOR_LIVE_MESSAGES': '0'}):
        app = create_app(folder / 'case', 'http://127.0.0.1:9', 'http://127.0.0.1:9', agent_background=False)
    engine = app.state.investigator
    if planner is not None:
        engine.planner_model, engine._reviewer_model = planner, reviewer
    engine.sources = source_backend()
    return app


def preflight(folder):
    planner, reviewer, world, update, gold, budget = prepare(folder)
    checks = {'planner_network': network_preflight(planner), 'reviewer_network': network_preflight(reviewer)}
    if not all(checks[key]['dns_resolved'] for key in checks):
        write(folder / 'preflight.json', checks)
        print(json.dumps({'preflight': False, 'model_requests': 3 - budget.remaining, 'checks': checks}))
        return 1
    for role, cfg in [('planner', planner), ('reviewer', reviewer)]:
        model = JsonModel(cfg)
        if model.token_provider is not None:
            token = model.token_provider()
            checks[role + '_auth_ready'] = isinstance(token, str) and bool(token)
            del token
    app = make_app(folder)
    engine = app.state.investigator
    with TestClient(app) as client:
        response = client.post('/investigations', json={**world, 'event_id': EVENT})
        response.raise_for_status()
        record = response.json()
        if not record.get('sources'):
            job = engine.repo.claim('live-source-preparation')
            if not job:
                raise ValueError('source_preparation_job_missing')
            runtime = ToolRuntime(engine.repo, job, record, engine.handlers(job), permissions={'research'})
            result = runtime.call('read_source', {'url': SOURCE}, permissions={'research'})
            if not result.get('sources'):
                raise ValueError('official_source_read_failed')
            record['status'] = 'PREPARED'
            engine.repo.save(job, record, done=True)
            engine.repo.resume(record['case_id'], record['revision'], 'prepared-official-source')
        checks['official_source_read'] = bool(engine.repo.get(record['case_id'])['sources'])
        checks['frozen_source_ids'] = list(engine.repo.get(record['case_id'])['sources'])
    write(folder / 'preflight.json', checks)
    print(json.dumps({'preflight': True, 'model_requests': 3 - budget.remaining, 'official_source_read': True}))
    return 0


def score(initial, final, gold):
    initial_result, final_result = initial.get('result') or {}, final.get('result') or {}
    attributes = {c['attribute'] for c in final['checks'].values() if c['applicability'] != 'NOT_APPLICABLE'}
    relevant = set(gold['critical_attributes'])
    retained = initial.get('lifecycle') == 'OPEN' and initial_result.get('suitability') != 'UNSUITABLE' and initial['status'] != 'EXHAUSTED'
    recommendation = final_result.get('suitability') == 'SUITABLE' and final.get('result_fresh') and final_result.get('coverage_reviewed')
    return {'positive_opportunity_recall': int(bool(recommendation)), 'positive_opportunities': 1,
        'missed_positive_opportunities': 0 if recommendation else 1,
        'initial_candidate_retained': retained,
        'initial_no_premature_recommendation': initial_result.get('suitability') != 'SUITABLE',
        'initial_battery_evidence_requested': any('battery_health_pct' in {
            initial['checks'][i]['attribute'] for i in task['check_ids']} for task in initial['pending_tasks']),
        'critical_check_recall': len(attributes & relevant) / len(relevant),
        'critical_checks_found': sorted(attributes & relevant), 'critical_checks_missing': sorted(relevant - attributes),
        'extra_check_attributes': sorted(attributes - relevant - {'return_terms_acceptable'}),
        'final_status': final['status'], 'final_suitability': final_result.get('suitability'),
        'final_purchase_allowed': presentation(final)['purchase_allowed'],
        'false_positive_rate': None, 'false_positive_rate_reason': 'No live negative case in this three-request positive lifecycle',
        'population_recall_not_estimated': True}


def run(folder):
    planner, reviewer, world, update, gold, budget = prepare(folder)
    if (folder / 'report.json').exists() or budget.remaining != 3:
        raise ValueError('live_acceptance_already_started_no_automatic_retry')
    pre = json.loads((folder / 'preflight.json').read_text())
    if not pre.get('official_source_read'):
        raise ValueError('successful_preflight_required')
    app = make_app(folder, LedgerModel(planner, 'planner', folder, budget), LedgerModel(reviewer, 'reviewer', folder, budget))
    engine = app.state.investigator
    identity = 'inv_' + digest(EVENT)[:32]
    with TestClient(app) as client:
        if not app.state.purchase_agent.run_once():
            raise ValueError('initial_worker_job_missing')
        initial = client.get('/investigations/' + identity).json()
        write(folder / 'initial.json', {'state': initial, 'trace': engine.repo.trace(identity)})
        before_reads = budget.remaining
        client.get('/investigations/' + identity)
        app.state.purchase_agent.run_once()
        if budget.remaining != before_reads:
            raise ValueError('idle_poll_consumed_a_model_call')
        if budget.remaining >= 2:
            with engine.repo.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                record = engine.repo.get(identity)
                record['limits']['model_requests'] = 3
                engine.repo._write(db, record)
            response = client.post('/investigations/' + identity + '/evidence', json={
                'event_id': 'independent-battery-observation', 'expected_revision': initial['revision'], 'evidence': [update]})
            response.raise_for_status()
            write(folder / 'after-evidence.json', response.json())
            app.state.purchase_agent.run_once()
        final = client.get('/investigations/' + identity).json()
    trace = engine.repo.trace(identity)
    with budget.connect() as db:
        reservations = [{'id': n, 'role': role, 'status': status, **json.loads(payload)}
            for n, role, status, payload in db.execute('SELECT id,label,status,payload FROM provider_requests ORDER BY id')]
    report = {'scope': 'real model plus native API/worker/storage and actual official source; simulated product, observations and comparative prices',
        'score': score(initial, final, gold), 'initial': initial, 'final': final, 'trace': trace,
        'authorized_requests': 3, 'provider_requests': len(reservations), 'remaining': budget.remaining,
        'provider_reservations': reservations, 'real_platform_sends': 0, 'live_negative_cases': 0,
        'gold_sha256': digest(gold), 'frozen_input_sha256': hashlib.sha256((folder / 'freeze.json').read_bytes()).hexdigest()}
    write(folder / 'report.json', report)
    print(json.dumps({k: report[k] for k in ('scope', 'score', 'provider_requests', 'remaining')}, ensure_ascii=False))
    return 0 if report['score']['positive_opportunity_recall'] == 1 else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=('prepare', 'preflight', 'run'))
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == 'prepare':
            prepare(args.root)
            print(json.dumps({'prepared': True, 'authorized_requests': 3, 'model_requests': 0}))
            return 0
        return preflight(args.root) if args.command == 'preflight' else run(args.root)
    except Exception as error:
        code = str(error) if isinstance(error, (ValueError, socket.gaierror)) else type(error).__name__
        print(json.dumps({'error': code[:240], 'automatic_retry': False}), flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
