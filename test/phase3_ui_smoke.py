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
                listing_id = 'phase3-ui-' + str(time.time_ns())
                widget(at.text_input, label='Listing ID').set_value(listing_id)
                widget(at.text_input, label='Seller').set_value('phase3-synthetic-ui-seller')
                widget(at.text_input, label='Title').set_value('Synthetic screen image integration case')
                widget(at.checkbox, label='Require minimum battery capacity').uncheck()
                widget(at.checkbox, label='Require no visible cracks').check()
                widget(at.checkbox, label='This is simulated/demo data').check()
                widget(at.selectbox, label='Inventory').set_value('single')
                widget(at.selectbox, label='Seller access to actual phone').set_value('available')
                widget(at.selectbox, label='Phone can power on').set_value('available')
                widget(at.selectbox, key='initial_view_0').set_value('front_screen')
                widget(at.selectbox, key='initial_association_0').set_value('seller_asserted_unit')
                widget(at.selectbox, key='initial_0_relevance').set_value('phone_front')
                widget(at.selectbox, key='initial_0_coverage').set_value('full')
                widget(at.button, label='Analyze and track').click().run()
                clean(at)
                report['checks']['front_upload_metadata_and_listing_form_submit_without_extra_rerun'] = True

                response = client.get('/trackers')
                response.raise_for_status()
                record = next(item for item in response.json() if item['listing_id'] == listing_id)
                assert record['is_simulated'] and record['goals']['no_cracks']
                assert screen_result(record)['requirement_status'] == 'UNKNOWN'
                observed = vision_rows(record)
                assert len(observed) == 1 and observed[0]['status'] in ('provisional', 'uncertain')
                assert observed[0]['model_provenance']['model_version'] == 'resnet18-head-v2'
                assert observed[0]['image_sha256'] == hashlib.sha256(raw).hexdigest()
                assert observed[0]['model_score'] is not None
                assert observed[0]['source_id'] == 'listing' and not observed[0]['independent_device_verification']
                assert widget(at.selectbox, label='Open a tracked listing').value == record['tracker_id']
                report['checks']['actual_api_prediction_persisted_and_new_listing_selected'] = True

                rendered = [json.loads(item.value) for item in at.json]
                displayed = next(value for value in rendered if isinstance(value, list)
                                 and value and value[0].get('method') == 'resnet18_classifier')
                assert displayed == observed
                texts = '\n'.join(str(item.value) for elements in (at.markdown, at.caption, at.text) for item in elements)
                assert 'Model score (uncalibrated)' in texts
                assert 'provisional image evidence' in texts
                assert 'Device facts are not independently verified' in texts
                report['checks']['ui_shows_provisional_scores_full_provenance_and_verification_limit'] = True

                image_id = observed[0]['image_id']
                review_key = record['tracker_id'] + '_' + image_id
                review = widget(at.button, key='review_' + review_key)
                assert review.disabled, 'Front-screen review requires explicit front confirmation'
                widget(at.checkbox, key='front_' + review_key).check().run()
                clean(at)
                widget(at.checkbox, key='coverage_' + review_key).check().run()
                clean(at)
                assert not widget(at.checkbox, key='crack_' + review_key).value
                prior = copy.deepcopy(observed)
                widget(at.button, key='review_' + review_key).click().run()
                clean(at)
                refreshed = client.get('/trackers/' + record['tracker_id'])
                refreshed.raise_for_status()
                reviewed = refreshed.json()
                assert screen_result(reviewed)['requirement_status'] == 'MET'
                assert vision_rows(reviewed) == prior
                review_rows = [item for item in reviewed['observations'] if item.get('method') == 'buyer_image_review']
                assert len(review_rows) == 1 and review_rows[0]['sufficient_coverage'] is True
                assert review_rows[0]['front_screen_confirmed'] is True
                history = client.get('/trackers/' + record['tracker_id'] + '/history')
                history.raise_for_status()
                assert history.json()[0] == record and history.json()[-1] == reviewed
                assert len(at.dataframe) >= 2
                report['checks']['explicit_complete_front_review_resolves_screen_without_erasing_model_or_history'] = True
                report['synthetic_listing_id'] = listing_id
                report['tracker_id'] = record['tracker_id']
                report['vision_observation'] = prior[0]

                # Identical image bytes can occur in separate listings. Review
                # confirmation must belong to this tracker, not the image hash.
                second_body = copy.deepcopy(record['snapshot'])
                second_body['listing_id'] = listing_id + '-same-photo'
                second_body['images'] = [synthetic_front()]
                second_response = client.post('/trackers', json=second_body)
                second_response.raise_for_status()
                second = second_response.json()
                assert second['images'][0]['image_id'] == image_id
                assert screen_result(second)['requirement_status'] == 'UNKNOWN'
                widget(at.button, label='Refresh tracking list').click().run()
                clean(at)
                widget(at.selectbox, label='Open a tracked listing').set_value(second['tracker_id']).run()
                clean(at)
                second_key = second['tracker_id'] + '_' + image_id
                assert not widget(at.checkbox, key='front_' + second_key).value
                assert not widget(at.checkbox, key='coverage_' + second_key).value
                assert not widget(at.checkbox, key='crack_' + second_key).value
                assert widget(at.button, key='review_' + second_key).disabled
                report['checks']['same_photo_in_another_listing_does_not_inherit_review_confirmation'] = True
                report['second_tracker_with_same_photo'] = second['tracker_id']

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
