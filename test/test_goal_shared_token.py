import json
from contextlib import nullcontext
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from inspectbeforebuy_api.goal_auth import GoalAuth
from inspectbeforebuy_api.goals_app import create_goal_app
from test import test_purchase_goal_api as fixtures


class SharedTokenTests(unittest.TestCase):
    def auth(self, tokens, short='0'):
        with patch.dict('os.environ',{'IBB_GOAL_AUTH_MODE':'token','IBB_GOAL_USER_TOKENS':json.dumps(tokens),'IBB_GOAL_ALLOW_SHORT_TEST_TOKENS':short}):
            return GoalAuth()

    def request(self, token):
        return SimpleNamespace(headers={'authorization':'Bearer '+token})

    def test_short_token_is_opt_in_and_never_a_master_token(self):
        with self.assertRaises(ValueError):
            self.auth({'reviewer':'1'})
        auth=self.auth({'reviewer':'1'},'1')
        for token in ['2','11','']:
            with self.assertRaises(HTTPException):
                auth(self.request(token))
        normal=self.auth({'reviewer':'a'*40},'1')
        with self.assertRaises(HTTPException):
            normal(self.request('1'))
        for tokens in [{'reviewer':''},{'reviewer':' '},{'alice':'1','bob':'1'}]:
            with self.assertRaises(ValueError):
                self.auth(tokens,'1')

    def test_rotating_to_one_preserves_existing_owner(self):
        original=self.auth({'reviewer':'a'*40})(self.request('a'*40))
        shared=self.auth({'reviewer':'1'},'1')(self.request('1'))
        self.assertEqual(original,shared)

    def test_cloud_deploy_defaults_stay_strict_and_test_flag_reaches_api_and_worker(self):
        from scripts.deploy_purchase_goals import deploy
        with tempfile.TemporaryDirectory() as folder:
            for enabled in [False,True]:
                args=SimpleNamespace(project='fixture-project',region='us-central1',sql_instance='fixture-sql',database_secret='fixture-db',users_secret='fixture-users',
                    bucket='fixture-bucket',model='fixture-model',api_image='fixture/api:test',app_image='fixture/app:test',runtime_account='runtime@example.test',
                    ui_account='ui@example.test',task_account='tasks@example.test',queue='fixture-queue',rag_url='',vision_url='',apply=False,allow_short_test_tokens=enabled)
                with patch('scripts.deploy_purchase_goals.tempfile.TemporaryDirectory',return_value=nullcontext(folder)),patch('builtins.print'),patch('scripts.deploy_purchase_goals.subprocess.run') as run:
                    deploy(args)
                    run.assert_not_called()
                for name in ['api.json','worker.json']:
                    self.assertEqual(json.loads((Path(folder)/name).read_text())['IBB_GOAL_ALLOW_SHORT_TEST_TOKENS'],'1' if enabled else '0')

    def test_two_sessions_share_existing_records_and_other_owners_remain_private(self):
        base=fixtures.GoalAPITests()
        base.setUp()
        try:
            goal=base.create()
            with patch.dict('os.environ',{'IBB_GOAL_AUTH_MODE':'token','IBB_GOAL_USER_TOKENS':json.dumps({'alice':'1','bob':'b'*40}),'IBB_GOAL_ALLOW_SHORT_TEST_TOKENS':'1'}):
                app=create_goal_app(base.store,worker_factory=base.factory)
            with TestClient(app) as first, TestClient(app) as second:
                first.headers['Authorization']=second.headers['Authorization']='Bearer 1'
                record=first.get('/v1/goals/'+goal['goal_id']).json()
                self.assertEqual(second.get('/v1/goals').json()[0]['goal_id'],goal['goal_id'])
                changed=first.post('/v1/goals/'+goal['goal_id']+'/actions',json={'event_id':'shared-pause','expected_revision':record['revision'],'action':'pause'})
                self.assertEqual(changed.status_code,200,changed.text)
                self.assertEqual(second.get('/v1/goals/'+goal['goal_id']).json()['lifecycle'],'PAUSED')
                self.assertEqual(second.get('/v1/goals',headers={'Authorization':'Bearer '+'b'*40}).json(),[])
                self.assertEqual(first.get('/v1/goals',headers={'Authorization':'Bearer '+'a'*40}).status_code,401)
        finally:
            base.tearDown()
