import os

from inspectbeforebuy_api.goals_app import create_goal_app
from inspectbeforebuy_api.goal_worker_app import create_worker_app
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


def worker():
    if os.getenv('IBB_PREDEPLOY_FIXTURES')!='1' or os.getenv('LLM_PROVIDER')!='offline':
        raise ValueError('predeployment_runtime_requires_explicit_offline_fixtures')
    return GoalWorker(Store(os.getenv('TRACKING_ROOT','/app/runtime')),goal_model=GoalFixture(),
        planner_model=StagingModel(),reviewer_model=StagingModel(),market=MarketFixture(),sources=FixtureSources([]))


def api():
    instance=worker()
    return create_goal_app(instance.repo.store,worker_factory=worker,background_workers=0)


def internal_worker():
    return create_worker_app(worker())
