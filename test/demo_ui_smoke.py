"""Demo conversations, reply reassessment and removal against an EMPTY isolated API.

Uses real OCR/Vision through the API. Never point this at the normal app's
storage: it refuses an API with existing trackers. This checks app behavior,
not model accuracy or real seller evidence.
"""

import argparse
import json
import os
from pathlib import Path
from unittest.mock import patch

import httpx
from streamlit.testing.v1 import AppTest

from test.phase3_ui_smoke import clean, screen_result, vision_rows, widget

ROOT = Path(__file__).resolve().parents[1]


def run(api, output):
    checks = {}
    with httpx.Client(base_url=api, timeout=60, trust_env=False) as client:
        records = client.get('/trackers')
        records.raise_for_status()
        assert records.json() == [], 'Use an empty, isolated test API; existing records were not changed.'
        caps = client.get('/capabilities').json()
        assert caps['demo_removal'] and caps['vision_model'] and not caps['llm_configured']
        with patch.dict(os.environ, {'API_URL': api}):
            at = AppTest.from_file(str(ROOT / 'services/app/src/inspectbeforebuy_app/main.py'), default_timeout=60).run()
            clean(at)
            catalog = json.loads((ROOT / 'services/app/src/inspectbeforebuy_app/demo_assets/listings.json').read_text())
            created = []
            for sample in catalog:
                widget(at.selectbox, key='quick_demo_preset').set_value(sample['id'])
                widget(at.button, label='Add demo listing').click().run()
                clean(at)
                selected = widget(at.selectbox, key='tracked_listing_selection').value
                record = client.get('/trackers/' + selected).json()
                assert selected not in created and record['is_simulated']
                assert record['use_llm'] is False
                assert record['listing_id'].startswith('demo-' + sample['id'] + '-')
                assert record['title'] == sample['listing']['title']
                assert len(record['images']) == len(sample['listing']['images'])
                if sample.get('buyer_requirements'):
                    assert record['buyer_profile']['profile']['requirements']['schema_version'] == '2.0'
                    assert widget(at.number_input, label='Updated battery minimum').disabled
                if sample['id'] == 'profile-battery-discrepancy':
                    finding = record['analysis']['findings'][0]
                    assert finding['requirement_status'] == 'MET' and finding['evidence_status'] == 'CONFLICTING'
                    assert not record['requests']
                    assert any('same threshold outcome' in caption.value for caption in at.caption)
                elif sample['id'] == 'profile-battery-disclosure':
                    assert record['status'] == 'DECLARED_UNSUITABLE'
                    assert record['analysis']['findings'][0]['requirement_status'] == 'UNKNOWN'
                    assert any('seller disclosure' in caption.value for caption in at.caption)
                elif sample['id'] == 'profile-sealed-identity':
                    assert record['analysis']['selected']
                    assert all(g['requested_artifact'] is None for g in record['analysis']['selected'])
                    assert 'About' not in record['analysis']['draft']
                assert widget(at.button, key='remove_demo_' + selected).disabled
                created.append(selected)
                if sample['id'] in ('battery-pass', 'battery-fail', 'battery-unreadable'):
                    finding = next(f for f in record['analysis']['findings'] if f['field'] == 'battery_capacity_pct')
                    expected = {'battery-pass': 'MET', 'battery-fail': 'UNMET', 'battery-unreadable': 'UNKNOWN'}
                    assert finding['requirement_status'] == expected[sample['id']], finding
                elif sample['id'].startswith('screen-'):
                    observations = vision_rows(record)
                    assert len(observations) == 1 and observations[0]['status'] == 'provisional', observations
                    assert observations[0]['finding'] == ('crack' if sample['id'] == 'screen-cracked' else 'no_crack')
                    assert not observations[0]['independent_device_verification']
                    assert screen_result(record)['requirement_status'] == 'UNKNOWN'
                elif not sample.get('buyer_requirements'):
                    assert all(f['requirement_status'] == 'UNKNOWN' for f in record['analysis']['findings'])
                checks[sample['id'] + '_one_click_and_expected_evidence'] = True

            # A previous status filter must not hide a newly added demo.
            missing_status = client.get('/trackers/' + created[0]).json()['status']
            other_statuses = sorted({r['status'] for r in client.get('/trackers').json()} - {missing_status})
            assert other_statuses
            widget(at.multiselect, key='tracking_status_filter').set_value(other_statuses).run()
            clean(at)
            widget(at.selectbox, key='quick_demo_preset').set_value('missing')
            widget(at.button, label='Add demo listing').click().run()
            clean(at)
            selected = widget(at.selectbox, key='tracked_listing_selection').value
            assert selected not in created
            assert client.get('/trackers/' + selected).json()['listing_id'].startswith('demo-missing-')
            assert widget(at.multiselect, key='tracking_status_filter').value == []
            created.append(selected)
            checks['new_demo_selected_despite_previous_status_filter'] = True

            # Remove every created demo through the UI, including the final row.
            for selected in reversed(created):
                widget(at.selectbox, key='tracked_listing_selection').set_value(selected).run()
                clean(at)
                widget(at.checkbox, key='remove_confirm_' + selected).check().run()
                clean(at)
                assert not widget(at.button, key='remove_demo_' + selected).disabled
                widget(at.button, key='remove_demo_' + selected).click().run()
                clean(at)
                assert client.get('/trackers/' + selected).status_code == 404
                assert client.get('/trackers/' + selected + '/history').status_code == 404
                assert any('Demo listing removed' in item.value for item in at.success)
            assert client.get('/trackers').json() == []
            assert not [w for w in at.selectbox if w.key == 'tracked_listing_selection']
            checks['confirmation_removal_selection_and_empty_board'] = True

            # Repeat the same shortcut; each test run must get its own identifier.
            widget(at.selectbox, key='quick_demo_preset').set_value('missing')
            widget(at.button, label='Add demo listing').click().run()
            clean(at)
            first = widget(at.selectbox, key='tracked_listing_selection').value
            first_listing = client.get('/trackers/' + first).json()['listing_id']
            widget(at.button, label='Add demo listing').click().run()
            clean(at)
            second = widget(at.selectbox, key='tracked_listing_selection').value
            assert second != first
            assert client.get('/trackers/' + second).json()['listing_id'] != first_listing
            checks['repeated_preset_creates_independent_tests'] = True

            # Follow the actual request/send/reply flow for every battery branch.
            widget(at.selectbox, key='quick_demo_preset').set_value('battery-workflow')
            widget(at.button, label='Add demo listing').click().run()
            clean(at)
            variants = json.loads((ROOT / 'services/app/src/inspectbeforebuy_app/demo_assets/replies.json').read_text())
            battery_variants = [v for v in variants if v['fields'] == ['battery_capacity_pct']]
            for index, variant in enumerate(battery_variants):
                if index:
                    widget(at.button, label='Start a fresh copy to try another reply').click().run()
                    clean(at)
                selected = widget(at.selectbox, key='tracked_listing_selection').value
                record = client.get('/trackers/' + selected).json()
                assert record['revision'] == 1 and record['status'] == 'DRAFT_READY'
                assert not [w for w in at.button if w.label == 'Record sample reply and reassess']
                assert any('Possible seller replies' in w.label for w in at.expander)
                widget(at.checkbox, label='Record a simulated send for this demo').check().run()
                clean(at)
                widget(at.button, label='Record sent').click().run()
                clean(at)
                sent = client.get('/trackers/' + selected).json()
                assert sent['revision'] == 2 and sent['status'] == 'AWAITING_REPLY'
                widget(at.selectbox, label='Example seller reply').set_value(variant['id']).run()
                clean(at)
                assert any(variant['reply']['message'] == item.value for item in at.code)
                widget(at.button, label='Record sample reply and reassess').click().run()
                clean(at)
                result = client.get('/trackers/' + selected).json()
                assert result['revision'] == 3 and result['replies'][0]['message'] == variant['reply']['message']
                expected = {'battery-pass': 'MET', 'battery-fail': 'UNMET'}.get(variant['id'], 'UNKNOWN')
                finding = result['analysis']['findings'][0]
                assert finding['requirement_status'] == expected, finding
                before_after = [d.value for d in at.dataframe if 'Requirement before' in d.value.columns]
                assert len(before_after) == 1
                assert before_after[0].iloc[0]['Requirement before'] == 'UNKNOWN'
                assert before_after[0].iloc[0]['Requirement after'] == expected
                if variant['id'] == 'battery-conflict':
                    assert before_after[0].iloc[0]['Evidence after'] == 'CONFLICTING'
                assert len(client.get('/trackers/' + selected + '/history').json()) == 3
                checks[variant['id'] + '_seller_reply_and_actual_before_after'] = True

            # Front-photo replies still require a separate explicit human review.
            for variant_id, expected_screen in (('screen-intact', 'MET'), ('screen-cracked', 'UNMET'), ('battery-and-screen', 'MET')):
                widget(at.selectbox, key='quick_demo_preset').set_value('missing')
                widget(at.button, label='Add demo listing').click().run()
                clean(at)
                selected = widget(at.selectbox, key='tracked_listing_selection').value
                widget(at.checkbox, label='Record a simulated send for this demo').check().run()
                widget(at.button, label='Record sent').click().run()
                clean(at)
                widget(at.selectbox, label='Example seller reply').set_value(variant_id).run()
                clean(at)
                widget(at.button, label='Record sample reply and reassess').click().run()
                clean(at)
                result = client.get('/trackers/' + selected).json()
                assert screen_result(result)['requirement_status'] == 'UNKNOWN'
                assert len(vision_rows(result)) == 1 and vision_rows(result)[0]['status'] == 'provisional'
                if variant_id == 'battery-and-screen':
                    assert next(f for f in result['analysis']['findings'] if f['field'] == 'battery_capacity_pct')['requirement_status'] == 'MET'
                image_id = next(i['image_id'] for i in result['images'] if i['view'] == 'front_screen')
                key = selected + '_' + image_id
                assert widget(at.button, key='review_' + key).disabled
                widget(at.checkbox, key='front_' + key).check()
                widget(at.checkbox, key='coverage_' + key).check()
                if variant_id == 'screen-cracked':
                    widget(at.checkbox, key='crack_' + key).check()
                at.run()
                clean(at)
                widget(at.button, key='review_' + key).click().run()
                clean(at)
                reviewed = client.get('/trackers/' + selected).json()
                assert screen_result(reviewed)['requirement_status'] == expected_screen
                # Reply comparison remains the reply snapshot, not the later review.
                table = next(d.value for d in at.dataframe if 'Requirement before' in d.value.columns)
                assert table[table['Field'] == screen_result(reviewed)['label']].iloc[0]['Requirement after'] == 'UNKNOWN'
                checks[variant_id + '_reply_then_explicit_screen_review'] = True

            response = client.post('/trackers', json={
                'listing_id': 'isolated-user-input', 'seller': 'isolated-test-seller',
                'title': 'Non-demo removal protection test', 'description': '',
                'goals': {}, 'is_simulated': False, 'use_llm': False})
            response.raise_for_status()
            real = response.json()
            at.run()
            widget(at.selectbox, key='tracked_listing_selection').set_value(real['tracker_id']).run()
            clean(at)
            assert not [w for w in at.button if w.label == 'Remove demo listing']
            checks['user_supplied_listing_has_no_remove_control'] = True

    report = {'scope': 'Isolated demo conversation, reply reassessment, human review and removal with real OCR and frozen Vision',
              'accuracy_evaluated': False, 'llm_executed': False, 'checks': checks}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api', required=True, help='Empty isolated API with real Vision, OCR and no LLM key')
    parser.add_argument('--output', type=Path, default=ROOT / 'test/output/demo-ui-report.json')
    args = parser.parse_args()
    run(args.api.rstrip('/'), args.output)
