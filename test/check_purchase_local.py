"""Socket-free acceptance: real local models, ASGI services, SQLite and AppTest.

Requires the four service dependencies and frozen local model/data assets.
This does not validate TCP networking or Docker. No external API is contacted.
"""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def asgi_network(clients):
    """Preserve service request/response contracts while using memory transport."""
    original_sync = httpx.Client.__init__
    original_async = httpx.AsyncClient.__init__
    def dispatch(request):
        client = clients.get(request.url.host)
        if client is None:
            raise httpx.ConnectError('External network disabled in local acceptance', request=request)
        response = client.request(request.method, request.url.raw_path.decode(),
                                  content=request.content, headers=request.headers)
        # Recent Starlette may use httpx2 internally; normalize the transport
        # response into the API's httpx type without changing the wire payload.
        return httpx.Response(response.status_code, content=response.content,
                              headers=response.headers, request=request)
    def sync(self, *args, **kwargs):
        kwargs.setdefault('transport', httpx.MockTransport(dispatch))
        original_sync(self, *args, **kwargs)
    def asynchronous(self, *args, **kwargs):
        kwargs.setdefault('transport', httpx.MockTransport(dispatch))
        original_async(self, *args, **kwargs)
    with patch.object(httpx.Client, '__init__', sync), patch.object(httpx.AsyncClient, '__init__', asynchronous):
        yield


def check(root=ROOT):
    from inspectbeforebuy_api.main import create_app
    from inspectbeforebuy_rag.main import create_app as rag_app
    from inspectbeforebuy_vision.main import create_app as vision_app
    from test.demo_ui_smoke import run as demo_ui
    from test.phase2_workflow_smoke import run_workflow as profiles, resume as profiles_resume
    from test.phase3_workflow_smoke import run_workflow as vision, resume as vision_resume

    report = {'transport': 'in_process_asgi', 'tcp_tested': False, 'docker_tested': False,
              'llm_executed': False, 'checks': {}}
    output = root / 'test/output/purchase-local.json'
    with tempfile.TemporaryDirectory(prefix='ibb-local-acceptance-') as directory, ExitStack() as stack:
        temporary = Path(directory)
        stack.enter_context(patch.dict(os.environ, {'LLM_PROVIDER': 'offline',
            'QDRANT_LOCAL_PATH': str(root / 'test/output/qdrant_rag'),
            'RAG_ROOT': str(root), 'VISION_ROOT': str(root), 'API_URL': 'http://purchase.test',
            'RAG_URL': 'http://retrieval.test', 'VISION_URL': 'http://vision.test'}))
        clients = {}
        stack.enter_context(asgi_network(clients))
        clients['retrieval.test'] = stack.enter_context(TestClient(rag_app(root)))
        clients['vision.test'] = stack.enter_context(TestClient(vision_app(root)))
        assert clients['retrieval.test'].get('/ready').status_code == 200
        assert clients['vision.test'].get('/ready').status_code == 200
        app = create_app(temporary, 'http://retrieval.test', 'http://vision.test', agent_background=False)
        client = stack.enter_context(TestClient(app))
        clients['purchase.test'] = client
        report['checks']['bundled_demo_ui'] = demo_ui('http://purchase.test', temporary / 'demo.json')['checks']
        profile_state = profiles(client, root)
        vision_state = vision(client, root)
        report['checks']['profile_workflows'] = profile_state['checks']
        report['checks']['vision_ocr_workflows'] = vision_state['checks']
        client.close()
        restarted = create_app(temporary, 'http://retrieval.test', 'http://vision.test', agent_background=False)
        client = stack.enter_context(TestClient(restarted))
        clients['purchase.test'] = client
        profiles_resume(client, profile_state)
        vision_resume(client, vision_state)
        report['checks']['api_restart_history_images_profiles'] = True

        # Exercise the actual dashboard purchase panel and domain endpoints.
        record = client.post('/trackers', json={'listing_id': 'agent-ui-acceptance',
            'seller': 'simulated-seller', 'title': 'iPhone 13', 'description': 'Battery health 92%',
            'is_simulated': True, 'goals': {'minimum_battery': 90},
            'context': {'inventory': 'single', 'access': 'available', 'power': 'available'}}).json()
        tracker_id = record['tracker_id']
        worker = restarted.state.purchase_agent
        for _ in range(100):
            if not worker.run_once():
                break
        run = client.get('/agent/trackers/' + tracker_id).json()
        assert run['result_fresh'] and run['model_calls'] == 0
        script = ('from inspectbeforebuy_app.agent_panel import purchase_panel, call\n'
                  f'purchase_panel(call("GET", "/trackers/{tracker_id}"))')
        at = AppTest.from_string(script, default_timeout=60).run()
        def button(label):
            return next(item for item in at.button if item.label == label)
        def clean():
            assert not at.exception, [item.value for item in at.exception]
        clean()
        button('Record simulated send').click().run()
        assert worker.run_once()
        at.run()
        clean()
        next(item for item in at.text_area if item.label == 'Seller message').input(
            'I double checked. The battery health is 87 percent.')
        button('Save evidence and update assessment').click().run()
        assert worker.run_once()
        at.run()
        clean()
        assert any('falls short' in item.value for item in at.warning)
        run = client.get('/agent/trackers/' + tracker_id).json()
        assert run['current_result']['suitability'] == 'UNSUITABLE'
        assert run['lifecycle'] == 'OPEN' and run['model_calls'] == 0
        next(item for item in at.selectbox if item.label == 'Your decision').select('declined').run()
        button('Record decision and close task').click().run()
        clean()
        assert any('declined' in item.value for item in at.success)
        button('Reopen this purchase task').click().run()
        assert worker.run_once()
        at.run()
        clean()
        run = client.get('/agent/trackers/' + tracker_id).json()
        assert run['lifecycle'] == 'OPEN' and run['result_fresh'] and run['model_calls'] == 0
        assert not worker.run_once()
        report['checks']['purchase_ui_send_reply_reassess_close_reopen'] = True
        report['status'] = 'passed'
    output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'status': report['status'], 'report': str(output)}))
    return report


if __name__ == '__main__':
    check()
