"""Exercise screen upload and explicit human review in the isolated Streamlit app.

The injected upload is an explicitly synthetic geometric PNG. Streamlit calls
the actual isolated API and frozen Vision service; inference execution is tested,
not classifier accuracy on real phones. No original-stack or seller mutations
are permitted. Run with installed App dependencies and an isolated API URL.
"""

import argparse
import base64
import copy
import hashlib
import io
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]


def source_hashes(root):
    """Guard current development files and original manifests without Git writes."""
    values = {}
    for directory in ('services', 'contracts', 'config', 'test', 'docs', 'scripts', 'data/manifests', 'artifacts'):
        for path in (root / directory).rglob('*'):
            if not path.is_file() or any(part in ('.venv', '__pycache__', 'output') for part in path.parts):
                continue
            if path.suffix not in ('.py', '.toml', '.json', '.yaml', '.lock', '.md', '.pt') and path.name != 'Dockerfile':
                continue
            values[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    for name in ('compose.yaml', '.env.example', '.gitignore', '.uv-version'):
        path = root / name
        # Isolated containers expose selected read-only repository paths rather
        # than the repository root or any real environment/secrets file.
        if path.is_file():
            values[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return dict(sorted(values.items()))


def widget(items, *, label=None, key=None):
    matches = [item for item in items if (label is None or item.label == label)
               and (key is None or item.key == key)]
    assert len(matches) == 1, {'missing_or_duplicate_widget': label or key}
    return matches[0]


def clean(at):
    assert not at.exception, [item.value for item in at.exception]
    assert not at.error, [item.value for item in at.error]


def vision_rows(record):
    return [item for item in record['observations'] if item.get('method') == 'resnet18_classifier']


def screen_result(record):
    return next(item for item in record['analysis']['findings'] if item['field'] == 'visible_crack')


def run(args):
    sys.path.insert(0, str(args.root))
    from test.phase3_workflow_smoke import synthetic_front

    before = source_hashes(args.root)
    report = {
        'checked_at': datetime.now(timezone.utc).isoformat(),
        'scope': 'Isolated Streamlit front-screen upload, provisional display, and explicit human review',
        'data_origin': 'explicitly synthetic PNG and demo listing; no real seller contact',
        'accuracy_evaluated': False, 'external_api_cost': 0, 'llm_executed': False,
        'ebay_api_executed': False, 'checks': {},
    }
    raw = base64.b64decode(synthetic_front()['data_base64'], validate=True)
    upload = io.BytesIO(raw)
    upload.name = 'phase3-synthetic-front.png'

    def file_uploader(label, **kwargs):
        if label == 'Existing listing images (up to four)':
            return [upload]
        return [] if kwargs.get('accept_multiple_files') else None

    try:
        with httpx.Client(base_url=args.api, timeout=60, trust_env=False) as client:
            caps = client.get('/capabilities')
            caps.raise_for_status()
            assert caps.json().get('vision_integration') and caps.json()['vision_model']
            assert not caps.json()['llm_configured'] and caps.json()['ebay_send'] is False
            with patch.dict(os.environ, {'API_URL': args.api}), patch('streamlit.file_uploader', side_effect=file_uploader):
                at = AppTest.from_file(str(args.root / 'services/app/src/inspectbeforebuy_app/main.py'), default_timeout=60).run()
                clean(at)
                from test.guided_ui_smoke import page, clean as navigate, widget as find, wait_run
                listing_id = 'phase3-ui-' + str(time.time_ns())
                page(at,'add')
                find(at.selectbox,label='Listing source').set_value('Manual entry').run()
                for label,value in [('Listing ID',listing_id),('Seller','phase3-synthetic-ui-seller'),('Title','Synthetic screen image integration case')]:
                    find(at.text_input,label=label).set_value(value)
                find(at.checkbox,label='Require minimum battery capacity').uncheck()
                find(at.checkbox,label='Require no visible cracks').check()
                find(at.checkbox,label='This is simulated/demo data').check()
                find(at.button,label='Analyze and track').click().run();navigate(at)
                record=next(r for r in client.get('/trackers').json() if r['listing_id']==listing_id)
                rid=at.query_params.get('run_id')
                if rid:
                    wait_run(client,rid[0] if isinstance(rid,list) else rid);at.run();navigate(at)
                report['checks']['upload_and_initial_inspection_navigation']=True
                record=client.get('/trackers/'+record['tracker_id']).json()
                tid=record['tracker_id'];image=record['images'][0];iid=image['image_id'];prefix='_draft_'+tid+'_'+iid
                page(at,'workspace',tracker_id=tid,section='Evidence')
                for suffix,value in [('view','front_screen'),('association','seller_asserted_unit'),('relevance','phone_front'),('coverage','full')]:
                    find(at.selectbox,key=prefix+suffix).set_value(value)
                find(at.text_input,key=prefix+'reason').set_value('Synthetic fixture explicitly shows the complete offered phone front')
                find(at.button,key='metadata_'+iid).click().run();navigate(at)
                rid=at.query_params['run_id'];wait_run(client,rid[0] if isinstance(rid,list) else rid);at.run();navigate(at)
                record=client.get('/trackers/'+tid).json()
                observed=[o for o in record['images'][0]['observations'] if o.get('method')=='resnet18_classifier']
                assert len(observed)==1 and observed[0]['status'] in ('provisional','uncertain')
                assert observed[0]['model_provenance']['model_version']=='resnet18-head-v2'
                assert observed[0]['image_sha256']==hashlib.sha256(raw).hexdigest()
                assert not observed[0]['independent_device_verification']
                assert screen_result(record)['requirement_status']=='UNKNOWN'
                texts='\n'.join(str(i.value) for elements in (at.markdown,at.caption) for i in elements)
                assert 'Model score (uncalibrated)' in texts
                assert any(json.loads(j.value)==observed for j in at.json)
                report['checks']['provisional_model_score_and_provenance_after_photo_correction']=True
                assert find(at.button,key='human_'+iid).disabled
                find(at.checkbox,key='_draft_'+tid+'_'+iid+'front').check().run()
                find(at.checkbox,key='_draft_'+tid+'_'+iid+'full').check().run()
                find(at.button,key='human_'+iid).click().run();navigate(at)
                reviewed=client.get('/trackers/'+tid).json()
                assert screen_result(reviewed)['requirement_status']=='MET'
                assert vision_rows(reviewed)==vision_rows(record)
                assert reviewed['snapshot_sha256']==record['snapshot_sha256']
                assert len(client.get('/trackers/'+tid+'/history').json())==reviewed['revision']
                report['checks']['explicit_front_review_resolves_requirement_preserving_history']=True
                second_body=copy.deepcopy(record['snapshot']);second_body.update(listing_id=listing_id+'-same-photo',images=[synthetic_front()])
                second=client.post('/trackers',json=second_body).json()
                page(at,'workspace',tracker_id=second['tracker_id'],section='Evidence')
                other='_draft_'+second['tracker_id']+'_'+iid
                assert not find(at.checkbox,key=other+'front').value
                assert not find(at.checkbox,key=other+'full').value
                assert find(at.button,key='human_'+iid).disabled
                report['checks']['same_photo_other_tracker_has_separate_review_confirmation']=True
                report.update(tracker_id=tid,second_tracker_with_same_photo=second['tracker_id'],vision_observation=observed[0])

        assert source_hashes(args.root) == before, 'UI test changed source/configuration/manifest hashes'
        report['checks']['development_sources_frozen_assets_and_original_manifests_preserved'] = True
        report['source_sha256'] = before
        report['status'] = 'passed'
    except Exception as error:
        report.update(status='failed', error=str(error))
        raise
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps({'status': report['status'], 'checks': len(report['checks']), 'output': str(args.output)}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--api', default='http://api:8000')
    parser.add_argument('--allow-isolated-mutations', action='store_true')
    parser.add_argument('--output', type=Path, default=ROOT / 'test/output/phase3/ui-smoke.json')
    args = parser.parse_args()
    target = urlsplit(args.api)
    if (not args.allow_isolated_mutations or target.scheme != 'http' or target.username or target.password
            or target.query or target.fragment or target.path not in ('', '/')
            or (target.hostname, target.port) not in {('api', 8000), ('127.0.0.1', 18000), ('localhost', 18000)}):
        parser.error('Require --allow-isolated-mutations and the isolated api:8000 or localhost:18000 endpoint')
    run(args)


if __name__ == '__main__':
    main()
