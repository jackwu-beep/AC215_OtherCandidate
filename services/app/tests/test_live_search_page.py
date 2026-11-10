from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


class LiveSearchPageTests(unittest.TestCase):
    def test_actual_page_renders_editable_search_phrase_and_start_button(self):
        def call(method,path,body=None):
            if path == '/v1/me':
                return {'owner_id':'alice','goal_model':{'provider':'offline'},'discovery_first':True,
                    'marketplace_configured':True,'transcription_enabled':False,'seller_send_enabled':False}
            if path in ('/v1/goals','/v1/preferences','/v1/notifications'):
                return []
            if path == '/v1/input/preview':
                return {**body,'operation':'create_goal','request':body['request'],'ready':True,'requirements':[],
                    'clarifications':[],'draft_id':'gd_'+'a'*32,'deadline_at':None}
            self.fail('unexpected_request_' + path)
        file = Path(__file__).resolve().parents[1]/'src/inspectbeforebuy_app/views/goals.py'
        with patch('inspectbeforebuy_app.goal_client.call',side_effect=call):
            app = AppTest.from_file(str(file))
            app.session_state['goal_access_token']='1'
            app.run()
            self.assertFalse(app.exception)
            next(w for w in app.text_area if w.label=='What do you want to buy, and what matters?').set_value('Nikon Z6 II for travel').run()
            query = next(w for w in app.text_input if w.label=='eBay search phrase')
            self.assertEqual(query.value,'Nikon Z6 II')
            next(w for w in app.button if w.label=='Review requirements').click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any(w.label=='Start searching eBay' and not w.disabled for w in app.button))
