from pathlib import Path
import unittest
from unittest.mock import patch

import streamlit as st
from streamlit.testing.v1 import AppTest


class LiveSearchPageTests(unittest.TestCase):
    def test_guest_has_instant_examples_and_can_switch_to_live_search(self):
        requests = []
        def call(method, path, body=None):
            requests.append(path)
            if path == '/v1/me':
                return {'owner_id':'guest','goal_model':{'provider':'offline'},'discovery_first':True,
                        'marketplace_configured':True,'transcription_enabled':False,'seller_send_enabled':False}
            if path in ('/v1/goals', '/v1/preferences', '/v1/notifications'):
                return []
            self.fail(path)
        file = Path(__file__).resolve().parents[1]/'src/inspectbeforebuy_app/views/goals.py'
        with patch('inspectbeforebuy_app.goal_client.call', side_effect=call):
            app = AppTest.from_file(str(file))
            app.session_state['goal_access_token'] = 'showcase:00000000:' + 'a' * 32
            app.run()
            self.assertFalse(app.exception)
            self.assertIn('iPhone 15 Pro · 512 GB · Battery ≥ 90%', app.subheader[0].value)
            self.assertIn('Phone A', app.success[0].value)
            app.toggle[0].set_value(True).run()
            self.assertIn('Phone B', app.success[0].value)
            app.radio[1].set_value('iPhone 18').run()
            self.assertIn('iPhone 18', app.subheader[0].value)
            self.assertIn('Phone A', app.success[0].value)
            self.assertEqual(set(requests), {'/v1/me'})
            app.radio[0].set_value('New live search').run()
            self.assertFalse(app.exception)
            self.assertIn('Start search', [w.label for w in app.button])

    def test_actual_page_renders_editable_search_phrase_and_start_button(self):
        commits = []
        def call(method,path,body=None):
            if path == '/v1/me':
                return {'owner_id':'alice','goal_model':{'provider':'offline'},'discovery_first':True,
                    'marketplace_configured':True,'transcription_enabled':False,'seller_send_enabled':False}
            if path in ('/v1/goals','/v1/preferences','/v1/notifications'):
                return []
            if path == '/v1/input/preview':
                return {**body,'operation':'create_goal','request':body['request'],'ready':True,'requirements':[],
                    'clarifications':[],'draft_id':'gd_'+'a'*32,'deadline_at':None}
            if path == '/v1/input/commit':
                commits.append(body)
                return {'kind':'goal','goal_id':'demo-goal'}
            self.fail('unexpected_request_' + path)
        file = Path(__file__).resolve().parents[1]/'src/inspectbeforebuy_app/views/goals.py'
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=call), \
                patch('inspectbeforebuy_app.goal_refresh.load',side_effect=lambda identity: st.stop()) as load:
            app = AppTest.from_file(str(file))
            app.session_state['goal_access_token']='1'
            app.run()
            self.assertFalse(app.exception)
            next(w for w in app.text_area if w.label=='What do you want to buy, and what matters?').set_value('Nikon Z6 II for travel').run()
            query = next(w for w in app.text_input if w.label=='eBay search phrase')
            self.assertEqual(query.value,'Nikon Z6 II')
            next(w for w in app.button if w.label=='Start search').click().run()
            self.assertFalse(app.exception)
            load.assert_called_once_with('demo-goal')
            self.assertEqual(commits,[{'draft_id':'gd_'+'a'*32,'event_id':'gd_'+'a'*32}])
