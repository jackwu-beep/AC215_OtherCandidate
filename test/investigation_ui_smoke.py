import copy
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.research_sources import FixtureSources
from scripts.benchmark_autonomy import ContractFixtureModel
from test.test_investigator import ScriptModel, payload, proposal, reviewed


ROOT = Path(__file__).resolve().parents[1]
VIEW = ROOT / 'services/app/src/inspectbeforebuy_app/views/investigate.py'


def run(destination):
    results = {}
    with tempfile.TemporaryDirectory() as temporary, patch.dict('os.environ', {'LLM_PROVIDER': 'offline',
            'LLM_AUTH_MODE': 'api_key', 'IBB_DATABASE_URL': '', 'IBB_GCS_BUCKET': '', 'IBB_PROVIDER_BUDGET_DB': ''}):
        app = create_app(Path(temporary), 'http://127.0.0.1:9', 'http://127.0.0.1:9', agent_background=False)
        engine = app.state.investigator
        engine.model, engine.sources = ContractFixtureModel(), FixtureSources([])
        client = TestClient(app)
        def call(method, path, body=None):
            response = client.request(method, path, json=body)
            response.raise_for_status()
            if method == 'POST' and path.endswith('/evidence'):
                engine.run_once()
            return response.json()
        with patch('inspectbeforebuy_app.ui.call', side_effect=call):
            def page(record):
                at = AppTest.from_file(str(VIEW), default_timeout=30)
                at.query_params['case_id'] = record['case_id']
                return at.run()
            def clean(at):
                assert not at.exception, [str(e.value) for e in at.exception]
                assert not at.error, [e.value for e in at.error]
            def button(at, label):
                return next(b for b in at.button if b.label == label)
            bought = engine.repo.create(payload(), 'ui-purchase')
            engine.run_once()
            at = page(bought)
            clean(at)
            assert any('Meets the reviewed requirements' in x.value for x in at.subheader)
            button(at, 'Mark as purchased').click().run()
            clean(at)
            assert engine.repo.get(bought['case_id'])['lifecycle'] == 'PURCHASED'
            results['purchase_record_only'] = True
            data = payload()
            data['evidence'][0].update(value=5, text='The offered unit recorded for 5 minutes.')
            rejected = engine.repo.create(data, 'ui-decline')
            engine.run_once()
            at = page(rejected)
            clean(at)
            assert not any(b.label == 'Mark as purchased' for b in at.button)
            button(at, 'Stop considering this product').click().run()
            clean(at)
            assert engine.repo.get(rejected['case_id'])['lifecycle'] == 'DECLINED'
            results['decline'] = True
            data = payload()
            data['evidence'].append({**data['evidence'][0], 'evidence_id': 'seller-old', 'kind': 'seller_statement',
                'value': 10, 'text': 'The current offered unit records for 10 minutes.'})
            conflicting = engine.repo.create(data, 'ui-conflict')
            engine.run_once()
            def answer(messages):
                state = json.loads(messages[-1]['content'])
                evidence = next(e for e in state['evidence'] if e['evidence_id'].startswith('note_'))
                return proposal(assertions=[{'attribute': 'recording_minutes', 'source_id': evidence['evidence_id'],
                    'quote': evidence['text'], 'value': 45, 'support': 'SUPPORTED', 'unit': 'offered',
                    'time': 'current', 'certainty': 'asserted'}])
            engine.model = ScriptModel([answer, reviewed()])
            at = page(conflicting)
            clean(at)
            assert any('conflicts' in w.value for w in at.warning)
            assert any('unsent draft' in c.value for c in at.caption)
            next(t for t in at.text_area if t.label == 'Seller reply or evidence note').set_value(
                'I checked again: the current offered unit records for 45 minutes.')
            button(at, 'Save and investigate again').click().run()
            clean(at)
            current = engine.repo.get(conflicting['case_id'])
            assert current['result']['suitability'] == 'SUITABLE', json.dumps(current)
            assert any(b.label == 'Mark as purchased' for b in at.button)
            results['conflict_clarification_and_continue'] = True
            count = len(engine.model.calls)
            at.run()
            clean(at)
            assert len(engine.model.calls) == count
            results['refresh_makes_no_model_requests'] = True
            engine.model.settings = copy.copy(ContractFixtureModel.settings)
            from inspectbeforebuy_api.llm import ModelSettings
            engine.model.settings = ModelSettings()
            pending = engine.repo.create(payload(), 'ui-offline')
            engine.run_once()
            at = page(pending)
            clean(at)
            assert any('not completed' in s.value for s in at.subheader)
            assert not any(b.label == 'Mark as purchased' for b in at.button)
            results['offline_not_presented_as_success'] = True
    report = {'origin': 'Streamlit_AppTest_with_isolated_API_and_scripted_model',
        'provider_requests': 0, 'real_platform_sends': 0, 'checks': results, 'passed': all(results.values())}
    Path(destination).write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    run(parser.parse_args().output)
