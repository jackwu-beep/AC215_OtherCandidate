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
from inspectbeforebuy_api.research_sources import FixtureSources, SourceError
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_investigator_live import write
from scripts.check_llm_live import network_preflight
from scripts.check_purchase_goals_live import LedgerModel
from scripts.check_role_recall_live import SOURCE, scenario, source_backend
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


def prepare(folder, fixture=False):
    world, battery, _ = scenario()
    world['evidence'].append(battery)
    world['evidence'].append({**copy.deepcopy(battery), 'evidence_id': 'fresh-positive-inspection',
        'text': 'A new independent inspection of the same offered unit Battery Health screen shows Maximum Capacity 93%.',
        'supersedes': ['battery-observed']})
    configs = {role: replace(ModelSettings.from_env(role), max_output_tokens=8192 if role == 'planner' else 4096,
        timeout=90) for role in ('planner', 'reviewer')}
    if not fixture and any(not c.configured or c.provider == 'offline' for c in configs.values()):
        raise ValueError('configured_live_models_required')
    files = [Path(__file__), ROOT / 'contracts/purchase_goals.py', ROOT / 'contracts/investigation.py',
        *sorted((ROOT / 'services/api/src/inspectbeforebuy_api').rglob('*.py'))]
    freeze = {'authorized_new_requests': 2, 'automatic_retries': False, 'fixture': fixture,
        'scope': 'native candidate planner and reviewer on one predefined positive with a superseding same-unit inspection; simulated listing, prices and observations',
        'roles': {r: c.execution_config() for r, c in configs.items()} if not fixture else {'provider': 'deterministic_fixture'},
        'world': world, 'gold': {'recommendation_expected': True, 'battery': 93, 'price_usd_before_tax': 160},
        'source_sha256': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}
    path = folder / 'freeze.json'
    if path.exists() and json.loads(path.read_text()) != freeze:
        raise ValueError('frozen_acceptance_changed')
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    if not path.exists():
        write(path, freeze)
    return freeze, configs, ProviderBudget(folder / 'provider-budget.sqlite3', limit=2)


def preflight(folder, fixture=False):
    freeze, configs, budget = prepare(folder, fixture)
    checks = {'fixture': fixture, 'requests_spent': 2 - budget.remaining}
    if fixture:
        source = {'sources': []}
    else:
        for role, cfg in configs.items():
            checks[role + '_network'] = network_preflight(cfg)
            if not checks[role + '_network']['dns_resolved']:
                raise ValueError('model_network_preflight_failed')
            native = JsonModel(cfg)
            if native.token_provider:
                token = native.token_provider()
                checks[role + '_auth'] = bool(token)
                del token
        source = source_backend().read_source(SOURCE)
        if not source.get('sources'):
            raise ValueError('official_source_preflight_failed')
    write(folder / 'official-source.json', source)
    checks['passed'] = True
    write(folder / 'preflight.json', checks)
    print(json.dumps(checks))


def run(folder, fixture=False):
    freeze, configs, budget = prepare(folder, fixture)
    if (folder / 'report.json').exists() or budget.remaining != 2:
        raise ValueError('acceptance_already_started_no_automatic_retry')
    if not json.loads((folder / 'preflight.json').read_text()).get('passed'):
        raise ValueError('successful_preflight_required')
    source = json.loads((folder / 'official-source.json').read_text())
    sources = FixtureSources([])
    sources.capabilities = lambda: {'read_source': True, 'search_web': False, 'search_knowledge': False,
        'search_community': False, 'preloaded_official_source': bool(source['sources'])}
    def read_source(url):
        if url != SOURCE:
            raise SourceError('source_not_preloaded')
        return copy.deepcopy(source)
    sources.read_source = read_source
    models = {role: LedgerModel(cfg, role, folder, budget) for role, cfg in configs.items()} if not fixture else {
        'planner': StagingModel(), 'reviewer': StagingModel()}
    market = MarketFixture((160,))
    snapshot = next(iter(market.items.values()))
    snapshot['raw'].update(title=freeze['world']['product']['title'], description=freeze['world']['product']['description'],
        localizedAspects=[{'name': 'Model', 'value': 'iPhone 13'}])
    snapshot.update(item=normalize_item(snapshot['raw']), sha256=digest(snapshot['raw']))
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
    worker = PreparedWorker(store, goal_model=GoalFixture(), planner_model=models['planner'],
        reviewer_model=models['reviewer'], market=market, sources=sources)
    app = create_goal_app(store, authenticate=lambda request: 'acceptance-owner', worker_factory=lambda: worker)
    with TestClient(app) as client:
        response = client.post('/v1/goals', json={'event_id': 'final-two-request-review', 'request': freeze['world']['intent']['use'],
            'category': 'phone', 'budget_scope': 'before_tax', 'is_simulated': True,
            'requirements': freeze['world']['intent']['requirements'], 'limits': {'model_requests': 3, 'investigations': 1,
                'search_requests': 1, 'candidate_details': 2}})
        response.raise_for_status()
        created = response.json()
        identity = created['goal_id']
        for _ in range(20):
            with store.connect() as db:
                row = db.execute("SELECT id FROM purchase_goal_jobs WHERE status='QUEUED' AND kind<>'INVESTIGATE' ORDER BY rowid LIMIT 1").fetchone()
            if not row:
                break
            worker.run_once(row[0])
        current = client.get('/v1/goals/' + identity).json()
        candidate = current['candidates'][0]
        evidence = copy.deepcopy(freeze['world']['evidence'])
        for e in evidence:
            e['subject'] = candidate['item_id']
        response = client.post('/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/evidence', json={
            'event_id': 'current-inspections', 'expected_revision': current['revision'], 'evidence': evidence})
        response.raise_for_status()
        before = response.json()
        for _ in range(20):
            if not worker.run_once():
                break
        final = client.get('/v1/goals/' + identity).json()
        record = client.get('/v1/goals/' + identity + '/candidates/' + candidate['candidate_id']).json()['investigation']
        trace = client.get('/v1/goals/' + identity + '/trace').json()
        remaining = budget.remaining
        for _ in range(3):
            client.get('/v1/goals/' + identity)
            app.state.goal_service.tick()
        idle = not worker.run_once() and remaining == budget.remaining
    result = record.get('result') or {}
    score = {'no_premature_recommendation': not before['recommendations'],
        'positive_recommended': final['recommendations'] == [candidate['candidate_id']],
        'suitable': result.get('suitability') == 'SUITABLE', 'fresh_independent_review': bool(record['result_fresh'] and result.get('coverage_reviewed')),
        'superseded_inspection_not_current_support': 'battery-observed' not in [e for f in result.get('findings', []) for e in f.get('evidence_ids', [])],
        'criteria_unchanged': created['requirements'] == final['requirements'], 'idle_no_model_calls': idle}
    with budget.connect() as db:
        receipts = [{'id':i,'role':role,'status':status,**json.loads(payload)} for i,role,status,payload in db.execute('SELECT id,label,status,payload FROM provider_requests ORDER BY id')]
    score['two_request_cap'] = len(receipts) <= 2
    score['planner_and_reviewer_exercised'] = fixture or [r['role'] for r in receipts] == ['planner', 'reviewer']
    report = {'passed':all(score.values()),'score':score,'fixture':fixture,'authorized_requests':2,'provider_requests':len(receipts),
        'remaining':budget.remaining,'provider_receipts':receipts,'scope':freeze['scope'],'final':final,'investigation':record,'trace':trace,
        'real_seller_sends':0,'freeze_sha256':hashlib.sha256((folder/'freeze.json').read_bytes()).hexdigest()}
    write(folder/'report.json',report)
    print(json.dumps({k:report[k] for k in ('passed','score','fixture','provider_requests','remaining','scope')}))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('command',choices=('preflight','run'))
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--fixture',action='store_true')
    args=parser.parse_args()
    try:
        if args.command=='preflight':
            preflight(args.root,args.fixture)
        else:
            raise SystemExit(run(args.root,args.fixture))
    except Exception as error:
        print(json.dumps({'error':str(error)[:240] if type(error) is ValueError else type(error).__name__,'automatic_retry':False}))
        raise SystemExit(1)
