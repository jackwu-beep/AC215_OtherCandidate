from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from streamlit.testing.v1 import AppTest

from test import test_goal_shopping_controls as fixtures


class WorkspaceInteractionTests(unittest.TestCase):
    setUp = fixtures.ShoppingApiTests.setUp
    tearDown = fixtures.ShoppingApiTests.tearDown
    create = fixtures.ShoppingApiTests.create
    drain = fixtures.ShoppingApiTests.drain

    def test_board_uses_one_summary_and_opens_only_the_selected_investigation(self):
        identity = self.create()
        self.drain()
        calls = []
        api = self.client
        class Bridge:
            def request(self, method, url, **kwargs):
                calls.append((method,urlsplit(url).path))
                return api.request(method,url,**kwargs)
        file = Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
        with patch('inspectbeforebuy_app.goal_client.client',return_value=Bridge()), patch.dict('os.environ',{'API_URL':'http://testserver','IBB_GOAL_API_IAM':'0'}):
            app = AppTest.from_file(str(file),default_timeout=10)
            app.session_state['goal_access_token'] = 'test-only'
            app.query_params['goal_id'] = identity
            app.run()
            self.assertFalse(app.exception)
            details = lambda: [p for m,p in calls if m=='GET' and '/candidates/' in p]
            self.assertEqual(details(),[])
            app.session_state['goal_workspace_cache']['goal']['candidates'][0]['active_step'] = 'INVESTIGATE'
            before = len(calls)
            button = next(w for w in app.button if w.label=='Review investigation')
            self.assertFalse(button.proto.help)
            button.click().run()
            self.assertFalse(app.exception)
            self.assertEqual(len(details()),1)
            self.assertTrue(any(w.label=='Refresh findings' for w in app.button))
            self.assertTrue(any('Investigation is running in the background' in w.value for w in app.info))
            self.assertFalse(any(p.endswith('/navigation') or p.endswith('/notifications') for m,p in calls[before:]))
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual(len(details()),1)
            next(w for w in app.button if w.label=='Refresh findings').click().run()
            self.assertFalse(app.exception)
            self.assertEqual(len(details()),2)
            self.assertFalse(any('Investigation is running in the background' in w.value for w in app.info))

    def test_idle_poll_does_not_redraw_or_refetch_candidate_details(self):
        identity = self.create()
        self.drain()
        calls = []
        def call(method,path,body=None):
            calls.append((method,path))
            response = self.client.request(method,path,json=body)
            response.raise_for_status()
            return response.json()
        source = '''import streamlit as st
from inspectbeforebuy_app import goal_refresh
st.session_state['goal_owner']='alice'
if 'goal_workspace_cache' not in st.session_state:
    goal_refresh.remember(goal_refresh.goal_client.call('GET', '/v1/goals/GOAL'))
st.session_state['goal_workspace_cache']['checked_at']=0
st.session_state['renders']=st.session_state.get('renders',0)+1
goal_refresh.poll('GOAL')
st.write(st.session_state['renders'])
'''.replace('GOAL',identity)
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=call):
            app = AppTest.from_string(source,default_timeout=10).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state['renders'],1)
        self.assertEqual(calls,[('GET','/v1/goals/'+identity)]*2)

    def test_typed_512g_populates_the_real_storage_condition_control(self):
        def call(method,path,body=None):
            response = self.client.request(method,path,json=body)
            response.raise_for_status()
            return response.json()
        file = Path(__file__).resolve().parents[1]/'services/app/src/inspectbeforebuy_app/views/goals.py'
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=call):
            app = AppTest.from_file(str(file),default_timeout=10)
            app.session_state['goal_access_token']='test-only'
            app.run()
            next(w for w in app.text_area if w.label=='What do you want to buy, and what matters?').set_value('iPhone 15 Pro 512g, battery health 90% plus, carrier unlocked').run()
            self.assertFalse(app.exception)
            storage = next(w for w in app.number_input if w.label=='Storage value (GB)')
            self.assertEqual(storage.value,512)
            self.assertTrue(next(w for w in app.checkbox if w.label=='Storage').value)
            self.assertEqual(next(w for w in app.selectbox if w.label=='Storage comparison').value,'eq')
