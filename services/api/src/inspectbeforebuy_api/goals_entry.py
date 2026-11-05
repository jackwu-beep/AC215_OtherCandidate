import os

from .goals_app import create_goal_app


app = create_goal_app(background_workers=int(os.getenv('IBB_GOAL_LOCAL_WORKERS', '0')))
