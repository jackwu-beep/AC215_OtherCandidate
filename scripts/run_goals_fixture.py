import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

import uvicorn

from inspectbeforebuy_api.goals_app import create_goal_app
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--port', type=int, default=18090)
    args = parser.parse_args()
    store = Store(args.root)
    market = MarketFixture()
    app = create_goal_app(store, worker_factory=lambda: GoalWorker(store, goal_model=GoalFixture(),
        planner_model=StagingModel(), reviewer_model=StagingModel(), market=market, sources=FixtureSources([])), background_workers=2)
    uvicorn.run(app, host='127.0.0.1', port=args.port, access_log=False)
