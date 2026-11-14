import copy
import json
import os

from .agent.tools import digest
from .ebay import normalize_item
from .goals_app import create_goal_app
from .llm import Completion
from .purchase_goal_worker import GoalWorker
from .research_sources import SourceBackend
from .staging import StagingModel
from .tracking_store import Store, now


class DemoGoalModel:
    settings = StagingModel.settings

    def complete(self, messages):
        state = json.loads(messages[-1]['content'])
        request = state['request']
        phone = 'iphone' in request.lower() or 'phone' in request.lower()
        return Completion({'schema_version': 'purchase-goal-plan-v1',
            'title': request[:120], 'category': 'phone' if phone else state.get('category', 'unknown'),
            'queries': [request[:200]], 'requirements': [],
            'model_options': ['iPhone 13'] if phone else [],
            'model_basis_source_ids': [row['source_id'] for row in state.get('model_guidance', [])],
            'clarifications': [], 'rationale': 'Local demo catalogue with fixed listings and planning responses.'},
            'fixture', 'local-demo-goal')


class DemoMarket:
    source_mode = 'synthetic'

    def __init__(self):
        self.items = {}
        for index, price in enumerate((160, 190)):
            identity = f'v1|{123456789010 + index}|0'
            raw = {'itemId': identity, 'title': f'Apple iPhone 13 128GB Unlocked · Demo {index + 1}',
                'seller': {'username': 'local-demo-seller'}, 'price': {'value': str(price), 'currency': 'USD'},
                'buyingOptions': ['FIXED_PRICE'],
                'shippingOptions': [{'shippingCostType': 'FIXED', 'shippingCost': {'value': '0.00', 'currency': 'USD'}}],
                'description': 'Synthetic local listing. Physical condition requires supplied evidence.', 'localizedAspects': []}
            self.items[identity] = {'item': normalize_item(raw), 'raw': raw, 'sha256': digest(raw), 'fetched_at': now()}

    def search(self, query, **kwargs):
        supported = 'iphone' in query.lower() or 'phone' in query.lower()
        return {'query': query, 'items': [{'itemId': key, 'title': row['item']['title']}
                for key, row in self.items.items()] if supported else [],
            'fetched_at': now(), 'sha256': digest(query), 'raw': {'fixture': True}}

    def detail(self, identity):
        result = copy.deepcopy(self.items[identity])
        result['fetched_at'] = now()
        return result


def create_local_app():
    if os.getenv('IBB_LOCAL_DEMO') != '1' or os.getenv('LLM_PROVIDER') != 'offline':
        raise ValueError('local_demo_requires_explicit_offline_mode')
    store = Store(os.environ['TRACKING_ROOT'])
    market = DemoMarket()
    sources = SourceBackend(rag_url=os.environ['RAG_URL'])
    def worker():
        return GoalWorker(store, goal_model=DemoGoalModel(), planner_model=StagingModel(),
            reviewer_model=StagingModel(), market=market, sources=sources)
    return create_goal_app(store, worker_factory=worker, background_workers=2)
