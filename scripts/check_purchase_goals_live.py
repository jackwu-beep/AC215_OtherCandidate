import argparse
import copy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT / 'services/app/src'), str(ROOT)]

from fastapi.testclient import TestClient

from inspectbeforebuy_api.agent.tools import ToolRuntime, digest
from inspectbeforebuy_api.ebay import normalize_item
from inspectbeforebuy_api.goals_app import create_goal_app
from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources, SourceError, source_card
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_investigator_live import Capture, write
from scripts.check_llm_live import network_preflight
from scripts.check_role_recall_live import SOURCE, scenario, source_backend
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


def prepare(folder, fixture=False):
    world, observed, gold = scenario()
    configs = {role: replace(ModelSettings.from_env(role), max_output_tokens=8192 if role != 'reviewer' else 4096,
        timeout=90) for role in ('goal', 'planner', 'reviewer')}
    if not fixture and any(not c.configured or c.provider == 'offline' for c in configs.values()):
        raise ValueError('configured_live_models_required')
    files = [ROOT / 'contracts/purchase_goals.py', ROOT / 'contracts/investigation.py', Path(__file__),
        *sorted((ROOT / 'services/api/src/inspectbeforebuy_api').rglob('*.py'))]
    freeze = {'authorized_new_requests': 5, 'automatic_retries': False, 'fixture': fixture,
        'roles': {r: c.execution_config() for r, c in configs.items()} if not fixture else {'provider': 'deterministic_fixture'},
        'world': world, 'battery_update': observed,
        'gold': {'recommended_item': 'v1|123456789010|0', 'negative_item': 'v1|123456789011|0',
            'positive_price': 160, 'negative_price': 190, 'positive_battery': 93, 'negative_battery': 87},
        'scope': 'two controlled candidates; product facts, observations and prices simulated; not population recall',
        'source_sha256': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}
    path = folder / 'freeze.json'
    if path.exists() and json.loads(path.read_text()) != freeze:
        raise ValueError('frozen_live_acceptance_changed')
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    if not path.exists():
        write(path, freeze)
    return freeze, configs, ProviderBudget(folder / 'provider-budget.sqlite3', limit=5)


class LedgerModel:
    def __init__(self, config, role, folder, budget):
        self.settings, self.role, self.budget = config, role, budget
        self.capture = Capture(folder / 'raw')
        self.native = JsonModel(config, transport=self.capture)

    def complete(self, messages):
        def request(packet):
            with self.budget.connect() as db:
                self.capture.identity = db.execute('SELECT MAX(id) FROM provider_requests').fetchone()[0]
            return self.native._complete(packet)
        return self.budget.complete(request, messages, None, self.role)


def preflight(folder, fixture=False):
    freeze, configs, budget = prepare(folder, fixture)
    checks = {'fixture': fixture, 'model_requests': 5 - budget.remaining}
    if fixture:
        source = {'sources': [source_card(SOURCE, 'Synthetic specification fixture: iPhone 13 supports 128 GB storage.',
            title='Synthetic specification fixture', kind='manufacturer_spec', origin='fixture')]}
    else:
        for role, config in configs.items():
            checks[role + '_network'] = network_preflight(config)
            if not checks[role + '_network']['dns_resolved']:
                raise ValueError('model_network_preflight_failed')
            native = JsonModel(config)
            if native.token_provider:
                token = native.token_provider()
                checks[role + '_auth'] = bool(token)
                del token
        source = source_backend().read_source(SOURCE)
        if not source.get('sources'):
            raise ValueError('official_source_preflight_failed')
    write(folder / 'official-source.json', source)
    checks.update(passed=True, official_source_read=bool(source['sources']), source_sha256=digest(source))
    write(folder / 'preflight.json', checks)
    print(json.dumps(checks))


def run(folder, fixture=False):
    freeze, configs, budget = prepare(folder, fixture)
    if (folder / 'report.json').exists() or budget.remaining != 5:
        raise ValueError('acceptance_already_started_no_automatic_retry')
    checks = json.loads((folder / 'preflight.json').read_text())
    if not checks.get('passed'):
        raise ValueError('successful_preflight_required')
    source = json.loads((folder / 'official-source.json').read_text())
    sources = FixtureSources(source['sources'])
    def read_source(url):
        if url != SOURCE:
            raise SourceError('source_not_preloaded')
        return copy.deepcopy(source)
    sources.read_source = read_source
    sources.capabilities = lambda: {'read_source': True, 'search_web': False, 'search_knowledge': False,
        'search_community': False, 'preloaded_official_source': bool(source['sources'])}
    models = {role: LedgerModel(config, role, folder, budget) for role, config in configs.items()} if not fixture else {
        'goal': GoalFixture(), 'planner': StagingModel(), 'reviewer': StagingModel()}
    market = MarketFixture()
    world = freeze['world']
    for item_id, snapshot in market.items.items():
        raw = snapshot['raw']
        raw.update(title='Used iPhone 13 128 GB unlocked — controlled candidate',
            description=world['product']['description'].replace('USD 160', 'USD ' + raw['price']['value']),
            localizedAspects=[{'name': 'Model', 'value': 'iPhone 13'}])
        snapshot.update(item=normalize_item(raw), sha256=digest(raw))
    store = Store(folder / 'runtime')
    class PreparedWorker(GoalWorker):
        def case(self, job, goal, candidate):
            engine, record = super().case(job, goal, candidate)
            if source['sources'] and not record['sources']:
                child = engine.repo.claim('official-source-preparation', only_case=record['case_id'])
                if not child:
                    raise ValueError('source_preparation_job_missing')
                runtime = ToolRuntime(engine.repo, child, record, engine.handlers(child), permissions={'research'})
                runtime.call('read_source', {'url': SOURCE}, permissions={'research'})
                record['status'] = 'PREPARED'
                engine.repo.save(child, record, done=True)
                record = engine.repo.resume(record['case_id'], record['revision'], 'prepared-official-source')
            return engine, record
    worker = PreparedWorker(store, goal_model=models['goal'], planner_model=models['planner'],
        reviewer_model=models['reviewer'], market=market, sources=sources)
    app = create_goal_app(store, authenticate=lambda request: request.headers['x-test-owner'], worker_factory=lambda: worker)
    service = app.state.goal_service
    with TestClient(app) as client:
        client.headers['x-test-owner'] = 'live-acceptance-alice'
        response = client.post('/v1/goals', json={'event_id': 'five-request-goal-acceptance', 'request': world['intent']['use'],
            'category': 'phone', 'budget_scope': 'before_tax', 'is_simulated': True,
            'requirements': world['intent']['requirements'], 'limits': {'model_requests': 5, 'investigations': 2,
                'search_requests': 3, 'candidate_details': 4}})
        response.raise_for_status()
        created = response.json()
        identity = created['goal_id']
        for _ in range(30):
            with store.connect() as db:
                row = db.execute("SELECT id FROM purchase_goal_jobs WHERE status='QUEUED' AND kind<>'INVESTIGATE' ORDER BY rowid LIMIT 1").fetchone()
            if not row:
                break
            worker.run_once(row[0])
        discovered = service.view('live-acceptance-alice', identity)
        write(folder / 'discovered.json', discovered)
        if len(discovered['candidates']) != 2:
            raise ValueError('two_candidates_not_discovered')
        for candidate in discovered['candidates']:
            positive = candidate['item_id'] == freeze['gold']['recommended_item']
            price, battery = (160, 93) if positive else (190, 87)
            evidence = copy.deepcopy(world['evidence']) + [copy.deepcopy(freeze['battery_update'])]
            for entry in evidence:
                entry['subject'] = candidate['item_id']
                if entry['attribute'] == 'total_price_usd':
                    entry.update(value=price, text='The buyer verified the offered unit price is USD ' + str(price) + ' including shipping before tax.')
                if entry['attribute'] == 'battery_health_pct':
                    entry.update(value=battery, text='The same offered unit Battery Health screen shows Maximum Capacity ' + str(battery) + '%.')
            current = service.view('live-acceptance-alice', identity)
            response = client.post('/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/evidence', json={
                'event_id': 'seed-' + candidate['candidate_id'], 'expected_revision': current['revision'], 'evidence': evidence})
            response.raise_for_status()
        for _ in range(40):
            if not worker.run_once():
                break
        final = service.view('live-acceptance-alice', identity)
        cases = {c['item_id']: service.detail('live-acceptance-alice', identity, c['candidate_id']) for c in final['candidates']}
        before_reads = budget.remaining
        client.headers['x-test-owner'] = 'live-acceptance-bob'
        isolated = client.get('/v1/goals/' + identity).status_code == 404 and client.get('/v1/goals').json() == []
        client.headers['x-test-owner'] = 'live-acceptance-alice'
        for _ in range(3):
            client.get('/v1/goals/' + identity)
            service.tick()
        idle = not worker.run_once() and budget.remaining == before_reads
        trace = client.get('/v1/goals/' + identity + '/trace').json()
    recommended = [c['item_id'] for c in final['candidates'] if c['candidate_id'] in final['recommendations']]
    positive = cases[freeze['gold']['recommended_item']]['investigation'] or {}
    negative = cases[freeze['gold']['negative_item']]['investigation'] or {}
    score = {'positive_recalled': recommended == [freeze['gold']['recommended_item']],
        'negative_rejected': (negative.get('result') or {}).get('suitability') == 'UNSUITABLE',
        'positive_independently_reviewed': bool(positive.get('result_fresh') and (positive.get('result') or {}).get('coverage_reviewed')),
        'criteria_unchanged': final['requirements'] == created['requirements'], 'unknown_not_recommended': not discovered['recommendations'],
        'owner_isolation': isolated, 'idle_reads_no_model_calls': idle,
        'bounded_requests': 5 - budget.remaining <= 5,
        'all_three_roles_exercised': {r['config']['role'] for r in trace['requests']} == {'goal', 'planner', 'reviewer'}}
    with budget.connect() as db:
        receipts = [{'id': i, 'role': r, 'status': s, **json.loads(p)} for i, r, s, p in db.execute('SELECT id,label,status,payload FROM provider_requests ORDER BY id')]
    report = {'passed': all(score.values()), 'score': score, 'fixture': fixture, 'authorized_requests': 5,
        'provider_requests': len(receipts), 'remaining': budget.remaining, 'provider_receipts': receipts,
        'scope': freeze['scope'], 'official_source_preloaded': bool(source['sources']), 'final': final, 'cases': cases,
        'trace': trace, 'real_seller_sends': 0, 'freeze_sha256': hashlib.sha256((folder / 'freeze.json').read_bytes()).hexdigest()}
    write(folder / 'report.json', report)
    print(json.dumps({k: report[k] for k in ('passed', 'score', 'fixture', 'provider_requests', 'remaining', 'scope')}))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=('prepare', 'preflight', 'run'))
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--fixture', action='store_true')
    args = parser.parse_args()
    try:
        if args.command == 'prepare':
            prepare(args.root, args.fixture)
            print(json.dumps({'prepared': True, 'model_requests': 0, 'authorized_requests': 5}))
        elif args.command == 'preflight':
            preflight(args.root, args.fixture)
        else:
            raise SystemExit(run(args.root, args.fixture))
    except Exception as error:
        print(json.dumps({'error': str(error)[:240] if type(error) is ValueError else type(error).__name__, 'automatic_retry': False}))
        raise SystemExit(1)
