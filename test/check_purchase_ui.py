"""Headless purchase panel acceptance against a real HTTP API and worker."""
import argparse
import json
import os
from pathlib import Path
import time
from uuid import uuid4

import httpx
from streamlit.testing.v1 import AppTest


def check(api, output):
    os.environ['API_URL'] = api
    with httpx.Client(base_url=api, timeout=20, trust_env=False) as client:
        def request(method, path, body=None):
            response = client.request(method, path, json=body)
            response.raise_for_status()
            return response.json()

        record = request('POST', '/trackers', {'listing_id': 'ui-' + uuid4().hex, 'seller': 'synthetic',
            'title': 'iPhone 13', 'description': 'Battery health 92%', 'is_simulated': True,
            'goals': {'minimum_battery': 90},
            'context': {'inventory': 'single', 'access': 'available', 'power': 'available'}})
        tracker_path = '/trackers/' + record['tracker_id']
        run_path = '/agent/runs/' + request('GET', '/agent/trackers/' + record['tracker_id'])['run_id']

        def wait_for(predicate):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                run = request('GET', run_path)
                if predicate(run):
                    return run
                time.sleep(.1)
            raise AssertionError('worker_did_not_complete_ui_action')

        wait_for(lambda run: run['result_fresh'])
        script = ('from inspectbeforebuy_app.agent_panel import purchase_panel, call\n'
                  f'purchase_panel(call("GET", "{tracker_path}"))')
        at = AppTest.from_string(script, default_timeout=30).run()

        def clean():
            assert not at.exception, [row.value for row in at.exception]

        def button(label):
            return next(row for row in at.button if row.label == label)

        clean()
        button('Record simulated send').click().run()
        wait_for(lambda run: run['result_fresh'] and any(t['kind'] == 'seller_reply' for t in run['pending_tasks']))
        at.run()
        clean()
        next(row for row in at.text_area if row.label == 'Seller message').input('87%')
        button('Save evidence and update assessment').click().run()
        wait_for(lambda run: run['result_fresh'] and run['current_result']['suitability'] == 'UNSUITABLE')
        at.run()
        clean()
        assert any('falls short' in row.value for row in at.warning)
        next(row for row in at.selectbox if row.label == 'Your decision').select('declined').run()
        button('Record decision and close task').click().run()
        clean()
        assert request('GET', run_path)['lifecycle'] == 'DECLINED'
        assert any('declined' in row.value for row in at.success)
        button('Reopen this purchase task').click().run()
        run = wait_for(lambda run: run['lifecycle'] == 'OPEN' and run['result_fresh'])
        at.run()
        clean()
        trace = request('GET', run_path + '/trace')
        button('Load saved execution trace').click().run()
        clean()
        at.run()
        clean()
        assert request('GET', run_path + '/trace') == trace
        assert run['model_calls'] == 0
        report = {'status': 'passed', 'transport': 'real_http_tcp', 'ui': 'Streamlit AppTest',
                  'checks': {'record_send': True, 'seller_bare_87_auto_reassessment': True,
                             'decline_and_close': True, 'reopen_same_task': True,
                             'load_audit': True, 'ui_reads_schedule_no_work': True,
                             'zero_model_calls': True, 'no_ui_exceptions': True}}
        output.write_text(json.dumps(report, indent=2) + '\n')
        return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(check(args.api, args.output)))
