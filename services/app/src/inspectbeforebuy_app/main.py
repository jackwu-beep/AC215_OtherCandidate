import base64
import copy
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import streamlit as st

st.set_page_config(page_title='InspectBeforeBuy', layout='wide')
st.title('InspectBeforeBuy')
st.caption('Track sellers, request useful information, and review replies')
API = os.getenv('API_URL', 'http://127.0.0.1:8000').rstrip('/')
DEMO_ROOT = Path(__file__).resolve().parent / 'demo_assets'
DEMO_LISTINGS = json.loads((DEMO_ROOT / 'listings.json').read_text())
DEMO_REPLIES = json.loads((DEMO_ROOT / 'replies.json').read_text())


def call(method, path, body=None):
    with httpx.Client(timeout=50, trust_env=False) as client:
        response = client.request(method, API + path, json=body)
        response.raise_for_status()
        return response.json()


def action(record, **values):
    return {'event_id': uuid4().hex, 'expected_revision': record['revision'], **values}


def bundled_images(body):
    body = copy.deepcopy(body)
    for image in body['images']:
        image['data_base64'] = base64.b64encode((DEMO_ROOT / image.pop('file')).read_bytes()).decode()
    return body


def demo_payload(sample):
    body = bundled_images(sample['listing'])
    body['listing_id'] = 'demo-' + sample['id'] + '-' + uuid4().hex
    body['is_simulated'], body['use_llm'] = True, False
    return body


def add_demo(sample):
    body = demo_payload(sample)
    if sample.get('buyer_requirements'):
        profile = call('POST', '/buyer-profiles', {'name': sample['label'], 'requirements': sample['buyer_requirements']})
        body.update(buyer_profile_id=profile['profile_id'], buyer_profile_revision=profile['revision'])
    added = call('POST', '/trackers', body)
    st.session_state['new_demo_selection'] = added['tracker_id']
    st.rerun()


def shown_value(finding, singular, plural):
    value = finding.get(singular)
    if value is None:
        value = finding.get(plural) or None
    return '' if value is None else json.dumps(value) if isinstance(value, (dict, list)) else str(value)


def image_entries(files, view, association, relevance=None, coverage=None):
    entries = []
    for i, file in enumerate(files):
        entry = {'data_base64': base64.b64encode(file.getvalue()).decode(),
                 'view': view[i] if isinstance(view, list) else view,
                 'association': association[i] if isinstance(association, list) else association}
        for key, values in (('relevance', relevance), ('coverage', coverage)):
            if values is not None and values[i] != 'unknown':
                entry[key] = values[i]
        entries.append(entry)
    return entries


def front_metadata(prefix):
    relevance = st.selectbox('Front-screen relevance', ['unknown', 'phone_front', 'unrelated'], key=prefix+'_relevance',
        format_func=lambda value: {'unknown':'Not established', 'phone_front':'Phone front is shown', 'unrelated':'Unrelated image'}[value])
    coverage = st.selectbox('Front-screen coverage', ['unknown', 'full', 'partial'], key=prefix+'_coverage',
        format_func=lambda value: {'unknown':'Not established', 'full':'Whole front visible', 'partial':'Partial or obscured front'}[value])
    return relevance, coverage


try:
    caps = call('GET', '/capabilities')
    records = call('GET', '/trackers')
except (httpx.HTTPError, ValueError) as error:
    st.error('API unavailable. Start the API before adding or reviewing listings.')
    if st.button('Check API connection'):
        try:
            st.json(call('GET', '/health'))
        except httpx.HTTPError:
            st.error('API connection failed')
    st.stop()

new_selection = st.session_state.pop('new_demo_selection', None)
if new_selection:
    st.session_state['tracked_listing_selection'] = new_selection
    st.session_state['tracking_status_filter'] = []
notice = st.session_state.pop('demo_notice', None)
if notice:
    st.success(notice)

if st.button('Check API connection'):
    st.json(call('GET', '/health'))

with st.expander('Quick demo listings', expanded=not records):
    st.caption('Add a ready-to-test example with one click. All examples are labelled demo data and language extraction is off.')
    sample_id = st.selectbox('Demo listing', [sample['id'] for sample in DEMO_LISTINGS], key='quick_demo_preset',
        format_func=lambda value: next(sample['label'] for sample in DEMO_LISTINGS if sample['id'] == value))
    sample = next(sample for sample in DEMO_LISTINGS if sample['id'] == sample_id)
    st.write(sample['description'])
    if st.button('Add demo listing'):
        try:
            add_demo(sample)
        except (httpx.HTTPError, OSError) as error:
            st.error(f'Could not add demo listing: {error}')

with st.expander('Screen crack model preview'):
    st.caption('Image-level baseline. Scores are uncalibrated; a photo does not verify the offered device or its overall condition.')
    if not caps.get('vision_model'):
        st.info('Vision checkpoint unavailable. Run make train, then restart the vision service.')
    preview = st.file_uploader('Screen photo to inspect', type=['png', 'jpg', 'jpeg'], key='vision_preview')
    preview_view = st.selectbox('Photo view', ['front_screen', 'back', 'other'], key='vision_preview_view')
    if preview:
        st.image(preview, width=260)
    if st.button('Run screen crack model', disabled=not preview or not caps.get('vision_model')):
        if len(preview.getvalue()) > 5 * 1024 * 1024:
            st.error('Choose an image smaller than 5 MiB.')
        else:
            try:
                result = call('POST', '/vision/predict', {'data_base64': base64.b64encode(preview.getvalue()).decode(),
                    'view_type': preview_view, 'image_id': preview.name})
                st.write('Finding:', result['finding'])
                if result['model_score'] is not None:
                    st.write(f"Model score (uncalibrated): {result['model_score']:.3f}")
                if result['reason']:
                    st.info(result['reason'])
                st.json(result)
            except httpx.HTTPError as error:
                st.error(f'Vision prediction failed: {error}')

with st.expander('Add a listing', expanded=not records):
    initial_images = st.file_uploader('Existing listing images (up to four)', type=['png', 'jpg', 'jpeg'], accept_multiple_files=True)
    with st.form('add_listing'):
        a, b = st.columns(2)
        with a:
            listing_id = st.text_input('Listing ID')
            seller = st.text_input('Seller')
            title = st.text_input('Title')
            description = st.text_area('Description / item specifics')
            url = st.text_input('Listing URL (reference only)')
            variant = st.text_input('Selected option / variant')
        with b:
            battery_required = st.checkbox('Require minimum battery capacity', value=True)
            minimum_battery = st.number_input('Minimum capacity (%)', 0.0, 100.0, 90.0)
            carrier_unlocked = st.checkbox('Require carrier unlocked')
            account_unlocked = st.checkbox('Require account lock off')
            fully_working = st.checkbox('Require fully working')
            no_cracks = st.checkbox('Require no visible cracks')
            parts = st.selectbox('Replacement-parts preference', ['any', 'known_history', 'OEM'])
            evidence = st.selectbox('Acceptable information', ['observable_artifact', 'seller_statement'],
                                    format_func=lambda v: 'Seek relevant image support' if v == 'observable_artifact' else 'Accept seller statements, clearly labelled')
        c, d, e = st.columns(3)
        inventory = c.selectbox('Inventory', ['unknown', 'single', 'batch'])
        access = d.selectbox('Seller access to actual phone', ['unknown', 'available', 'unavailable'])
        power = e.selectbox('Phone can power on', ['unknown', 'available', 'unavailable'])
        sealed = st.checkbox('Sealed; do not ask to open it')
        initial_view, initial_association, initial_relevance, initial_coverage = [], [], [], []
        for i, image in enumerate(initial_images):
            st.caption(image.name)
            initial_view.append(st.selectbox('Existing image type', ['other', 'battery_settings', 'device_info', 'account_settings', 'parts_settings', 'exterior', 'front_screen', 'back'], key=f'initial_view_{i}'))
            initial_association.append(st.selectbox('Existing image relation', ['unknown', 'seller_asserted_unit', 'sample'], key=f'initial_association_{i}',
                format_func=lambda v: {'unknown':'Not established', 'seller_asserted_unit':'Seller presents this as the offered unit', 'sample':'Sample / inventory image'}[v]))
            relevant, covered = front_metadata(f'initial_{i}')
            initial_relevance.append(relevant); initial_coverage.append(covered)
        demo = st.checkbox('This is simulated/demo data')
        use_llm = st.checkbox('Use language extraction', value=caps['llm_configured'], disabled=not caps['llm_configured'])
        submit = st.form_submit_button('Analyze and track')
    if submit:
        if not listing_id.strip() or not seller.strip() or not title.strip() or len(initial_images) > 4:
            st.error('Provide listing ID, seller and title; at most four existing images.')
        else:
            try:
                record = call('POST', '/trackers', {'listing_id': listing_id, 'seller': seller, 'title': title,
                    'description': description, 'url': url, 'variant': variant,
                    'goals': {'minimum_battery': minimum_battery if battery_required else None, 'carrier_unlocked': carrier_unlocked,
                              'account_unlocked': account_unlocked, 'fully_working': fully_working, 'no_cracks': no_cracks,
                              'parts': parts, 'evidence': evidence},
                    'context': {'inventory': inventory, 'access': access, 'power': power, 'sealed': sealed},
                    'images': image_entries(initial_images, initial_view, initial_association, initial_relevance, initial_coverage),
                    'is_simulated': demo, 'use_llm': use_llm})
                st.session_state['tracked_listing_selection'] = record['tracker_id']
                st.rerun()
            except httpx.HTTPError as error:
                st.error(f'Could not save listing: {error}')

st.subheader('Seller tracking list')
if st.button('Refresh tracking list'):
    st.rerun()
state_filter = st.multiselect('Show statuses', sorted({r['status'] for r in records}), key='tracking_status_filter')
visible = [r for r in records if not state_filter or r['status'] in state_filter]
st.dataframe([{'Seller': r['seller'], 'Listing': r['title'], 'Option': r['variant'], 'Status': r['status'],
               'Outstanding gaps': len(r['analysis']['gaps']), 'Last activity': r['updated_at'],
               'Deadline': next((q['deadline'] for q in reversed(r['requests']) if q['status'] in ('AWAITING_REPLY', 'NO_REPLY')), None),
               'Data': 'Demo' if r['is_simulated'] else 'User supplied', 'ID': r['tracker_id']} for r in visible],
             hide_index=True, width='stretch')
if not visible:
    st.info('No listings in this view. Add listings to track several sellers at once.')
    st.stop()
ids = [r['tracker_id'] for r in visible]
if st.session_state.get('tracked_listing_selection') not in ids:
    st.session_state['tracked_listing_selection'] = ids[0]
selected = st.selectbox('Open a tracked listing', ids, key='tracked_listing_selection',
                        format_func=lambda tid: next(r['seller'] + ' · ' + r['title'] + ' · ' + r['listing_id'] + ' · ' + tid[-6:]
                                                    for r in visible if r['tracker_id'] == tid))
record = next(r for r in records if r['tracker_id'] == selected)
outstanding = next((q for q in reversed(record['requests']) if q['status'] in ('DRAFT', 'AWAITING_REPLY', 'NO_REPLY')), None)
st.caption(f"Revision {record['revision']} · {record['status']}")
if record['is_simulated']:
    st.info('Demo listing and replies; these are not real seller API interactions.')
    with st.expander('Demo workflow walkthrough', expanded=True):
        st.write('1. Inspect the initial listing and buyer requirements.')
        st.caption(record['snapshot']['description'])
        st.write('2. Review the request below and record a simulated send.')
        st.caption('Sent requests: ' + str(sum(q['sent_at'] is not None for q in record['requests'])))
        st.write('3. Choose a sample seller reply after the send, or enter your own reply.')
        st.caption('Recorded seller replies: ' + str(len(record['replies'])))
        st.write('4. Compare the actual before/after findings. Review screen photos separately.')
        st.caption('Claims, usable image evidence, conflicts and refusals affect the result differently. A model score alone does not establish screen condition.')
        preset = next((s for s in DEMO_LISTINGS if record['listing_id'].startswith('demo-' + s['id'] + '-')), None)
        if preset:
            if st.button('Start a fresh copy to try another reply', key='restart_demo_' + selected):
                try:
                    add_demo(preset)
                except (httpx.HTTPError, OSError) as error:
                    st.error(f'Could not start another example: {error}')
        else:
            st.caption('Add the battery conversation example above to compare reply branches from the same starting point.')
        if not outstanding:
            st.caption('There is no outstanding request. This example already has evidence, or outreach has stopped. Use a fresh battery conversation to test seller replies.')
        if record.get('last_change', {}).get('reply_id'):
            change = record['last_change']
            latest_reply = next(r for r in record['replies'] if r['reply_id'] == change['reply_id'])
            st.write('Seller reply recorded')
            st.code(latest_reply['message'], language=None)
            reply_claims = [c for c in record['claims'] if c.get('source_id') == change['reply_id']]
            if reply_claims:
                st.write('Claims extracted from this reply')
                st.dataframe([{'Field': c['field'], 'Seller wording': c['quote'], 'Value': c['value']}
                    for c in reply_claims], hide_index=True, width='stretch')
            else:
                st.caption('No supported claim wording was extracted from this reply.')
            for image in record['images']:
                if image['image_id'] in latest_reply['image_ids'] and image['view'] == 'battery_settings':
                    st.write('Battery screenshot OCR · ' + image['association'])
                    st.code(image['ocr_text'] or 'No readable setting text', language=None)
            before = {f['field']: f for f in change['before']}
            st.write('What changed after the latest seller reply')
            st.dataframe([{
                'Field': after['label'],
                'Requirement before': before.get(after['field'], {}).get('requirement_status', 'Not evaluated'),
                'Requirement after': after['requirement_status'],
                'Evidence before': before.get(after['field'], {}).get('evidence_status', 'Not evaluated'),
                'Evidence after': after['evidence_status'],
                'Seller claim now': after['declared_value'],
                'Eligible observation now': after['observed_value'],
                'Basis now': after['basis'],
            } for after in change['after']], hide_index=True, width='stretch')
            st.caption('This compares the findings immediately before and after the latest reply. The current assessment below also reflects any later image review.')
    with st.expander('Possible seller replies and their effects'):
        fields = {f['field'] for f in record['analysis']['findings']}
        possibilities = [r for r in DEMO_REPLIES if set(r['fields']).issubset(fields)]
        if possibilities:
            st.caption('These are expected branches on a fresh example with a 90% battery minimum and image-support policy. Your actual result is computed from the recorded evidence and current requirements.')
            st.dataframe([{'Reply option': r['label'], 'Seller could say': r['reply']['message'],
                'Expected effect': r['expected']} for r in possibilities], hide_index=True, width='stretch')
        else:
            st.caption('Use the battery conversation example to try bundled seller replies.')
    with st.expander('Remove this demo listing'):
        st.caption('Remove this test record and its saved tracker history. Reusable buyer profiles and shared image files are retained.')
        confirmed_remove = st.checkbox('Remove this demo and its history', key='remove_confirm_' + selected)
        if not caps.get('demo_removal'):
            st.info('Restart the updated API to enable demo removal.')
        if st.button('Remove demo listing', key='remove_demo_' + selected,
                     disabled=not confirmed_remove or not caps.get('demo_removal')):
            try:
                call('DELETE', '/trackers/' + selected, {'expected_revision': record['revision'], 'confirmation': True})
                st.session_state['demo_notice'] = 'Demo listing removed. You can add another example or start a fresh test.'
                st.rerun()
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 404:
                    st.session_state['demo_notice'] = 'This demo listing was already removed.'
                    st.rerun()
                elif error.response.status_code == 409:
                    st.error('This demo changed since it was loaded. Refresh the tracking list and try again.')
                else:
                    st.error(f'Could not remove demo listing: {error}')
            except httpx.HTTPError as error:
                st.error(f'Could not remove demo listing: {error}')
st.write('Device facts are not independently verified. Image findings retain their association and scope.')
st.dataframe([{'Field': f['label'], 'Target': shown_value(f, 'target', ''),
               'Seller claim': shown_value(f, 'declared_value', 'declared_values'),
               'Observation': shown_value(f, 'observed_value', 'observed_values'),
               'Requirement': f['requirement_status'], 'Evidence': f['evidence_status'], 'Basis': f['basis']} for f in record['analysis']['findings']],
             hide_index=True, width='stretch')
st.write('Decision:', record['analysis']['decision'])
for finding in record['analysis']['findings']:
    if finding.get('declared_failure') or finding['evidence_status'] == 'CONFLICTING' and finding['requirement_status'] != 'UNKNOWN':
        st.caption(finding['label'] + ': ' + finding['reason'])
if record.get('buyer_profile'):
    st.caption('This listing uses a pinned buyer profile. Legacy battery-goal controls do not change its profile requirements.')
with st.expander('Information gaps and why we ask / stop'):
    st.dataframe([{'Field': g['field'], 'Missing information': g['gap_type'], 'Why it matters': g['decision_impact'],
                   'Feasibility': g['capability'], 'Suggested question': g['question'], 'Deferred / stopped': g['suppression_reason']}
                  for g in record['analysis']['gaps']], hide_index=True, width='stretch')
with st.expander('Applicable reference material'):
    for group in record['guidelines']:
        for passage in group['passages']:
            st.markdown(f"[{passage['document_title']}]({passage['source_url']})")
            st.write(passage['text'])
    if record['guidance_status'] == 'unavailable':
        st.warning('Reference retrieval unavailable; no standard was inferred.')

if outstanding:
    st.subheader('Request to seller')
    st.code(outstanding['text'], language=None)
    if outstanding['status'] == 'DRAFT' and record['status'] == 'DRAFT_READY':
        st.caption('Copy the draft into eBay yourself. This app currently does not send messages through eBay.')
        confirmed = st.checkbox('I sent this exact request to this seller for this listing' if not record['is_simulated'] else 'Record a simulated send for this demo')
        if st.button('Record sent', disabled=not confirmed):
            call('POST', f'/trackers/{selected}/sent', action(record, request_id=outstanding['request_id'],
                mode='simulation' if record['is_simulated'] else 'manual', confirmation=True))
            st.rerun()
    elif outstanding['status'] in ('AWAITING_REPLY', 'NO_REPLY'):
        if record['is_simulated'] and record['use_llm'] is False:
            examples = [r for r in DEMO_REPLIES if set(r['fields']).issubset(outstanding['fields'])]
            if examples:
                with st.expander('Try a sample seller reply', expanded=True):
                    reply_id = st.selectbox('Example seller reply', [r['id'] for r in examples],
                        key='demo_reply_' + selected + '_' + outstanding['request_id'],
                        format_func=lambda value: next(r['label'] for r in examples if r['id'] == value))
                    example = next(r for r in examples if r['id'] == reply_id)
                    st.code(example['reply']['message'], language=None)
                    for image in example['reply']['images']:
                        st.image(str(DEMO_ROOT / image['file']), caption='Demo attachment · ' + image['association'], width=240)
                    st.caption('Expected on a fresh example with the 90% minimum and image-support policy: ' + example['expected'])
                    st.caption('This records a staged reply through the same assessment path as your own text and uploads. It does not send a seller message.')
                    if st.button('Record sample reply and reassess', key='apply_demo_reply_' + selected):
                        try:
                            call('POST', f'/trackers/{selected}/reply', action(record,
                                request_id=outstanding['request_id'], **bundled_images(example['reply'])))
                            st.rerun()
                        except (httpx.HTTPError, OSError) as error:
                            st.error(f'Sample reply rejected; refresh if the listing changed: {error}')
        uploads = st.file_uploader('Reply images (up to two)', type=['png','jpg','jpeg'], accept_multiple_files=True, key='uploads_'+selected)
        with st.form('seller_reply'):
            message = st.text_area('Seller reply text')
            view, association, relevance, coverage = [], [], [], []
            for i, image in enumerate(uploads):
                st.caption(image.name)
                view.append(st.selectbox('Reply image type', ['other', 'battery_settings','device_info','account_settings','parts_settings','exterior','front_screen','back'], key=f'reply_view_{selected}_{i}'))
                association.append(st.selectbox('Reply image relation', ['unknown','seller_asserted_unit','sample'], key=f'reply_association_{selected}_{i}',
                    format_func=lambda v: {'unknown':'Not established', 'seller_asserted_unit':'Seller states it shows the offered unit', 'sample':'Sample / inventory image'}[v]))
                relevant, covered = front_metadata(f'reply_{selected}_{i}')
                relevance.append(relevant); coverage.append(covered)
            associated = st.multiselect('Seller explicitly confirmed these existing images show the offered unit',
                [i['image_id'] for i in record['images'] if i['association'] == 'unknown'])
            declined = st.multiselect('Seller explicitly declined these evidence requests', outstanding['fields'])
            received = st.form_submit_button('Record reply and reassess')
        if received:
            try:
                call('POST', f'/trackers/{selected}/reply', action(record, request_id=outstanding['request_id'],
                    message=message, images=image_entries(uploads,view,association,relevance,coverage), declined_fields=declined, associated_image_ids=associated))
                st.rerun()
            except httpx.HTTPError as error:
                st.error(f'Reply rejected; refresh if the listing changed: {error}')
        if record['status'] == 'NO_REPLY' and st.button('Prepare one follow-up'):
            call('POST', f'/trackers/{selected}/follow-up', action(record))
            st.rerun()

for image in record['images']:
    response = httpx.get(API + f"/trackers/{selected}/images/{image['image_id']}", timeout=10, trust_env=False)
    if response.status_code == 200:
        st.image(response.content, caption=image['view'] + ' · ' + image['association'], width=420)
    if image['error']:
        st.caption(image['error'])
    model_rows = [o for o in record.get('observations', []) if o.get('method') == 'resnet18_classifier'
                  and o.get('image_id') == image['image_id']]
    for model_row in model_rows:
        finding_label = {'crack':'Possible visible crack', 'no_crack':'No crack detected; review required',
                         'abstain':'No usable prediction'}.get(model_row.get('finding'), model_row['status'].replace('_', ' '))
        reason_label = {
            'machine_prediction_requires_human_review':'Review the photo before relying on its screen condition',
            'below_uncalibrated_integration_score_floor':'The model is uncertain; review the photo',
            'incomplete_or_unknown_front_screen_coverage':'Full front-screen coverage has not been established',
            'declared_phone_front_relevance_required':'Identify whether this photo shows the phone front',
            'vision_service_unavailable':'Screen analysis is unavailable; you can review the photo',
            'invalid_or_mismatched_vision_response':'Screen analysis could not be validated',
            'blank_or_uninformative_image':'Request a clearer image with usable detail',
        }.get(model_row['reason'], model_row['reason'].replace('_', ' '))
        st.write('Screen model signal:', finding_label)
        st.caption(reason_label + '; this is provisional image evidence.')
        if model_row.get('model_score') is not None:
            st.write(f"Model score (uncalibrated): {model_row['model_score']:.3f}")
    if model_rows:
        with st.expander('Screen model evidence and provenance'):
            st.json(model_rows)
    if image['view'] in ('exterior', 'front_screen'):
        review_key = selected + '_' + image['image_id']
        cracked = st.checkbox('I see a crack in this image', key='crack_'+review_key)
        confirmed_front = st.checkbox('I reviewed the phone front in this image', key='front_'+review_key)
        complete_front = st.checkbox('The whole front is visible and I reviewed all of it', key='coverage_'+review_key)
        st.caption('A no-crack finding needs adequate front coverage. Image review does not verify phone functions or the dispatched unit.')
        if st.button('Record my image review', key='review_'+review_key, disabled=image['view'] == 'front_screen' and not confirmed_front):
            call('POST', f'/trackers/{selected}/review-image', action(record,image_id=image['image_id'],visible_crack=cracked,
                 front_screen_confirmed=confirmed_front,sufficient_coverage=complete_front))
            st.rerun()
with st.expander('Update listing availability or buyer requirements'):
    availability = st.selectbox('Listing availability', ['active','sold','withdrawn'], index=['active','sold','withdrawn'].index(record['listing_status']))
    new_battery = st.number_input('Updated battery minimum', 0.0,100.0,float(record['goals']['minimum_battery'] or 0),
                                disabled=bool(record.get('buyer_profile')))
    changed_variant = st.text_input('Current selected option', value=record['variant'])
    if st.button('Save changes and invalidate old draft'):
        goals = dict(record['goals']);goals['minimum_battery']=new_battery if new_battery else None
        call('POST', f'/trackers/{selected}/update', action(record,status=availability,goals=goals,variant=changed_variant))
        st.rerun()
with st.expander('History and processing limitations'):
    st.dataframe([{'Time': e['at'], 'Revision': e['revision'], 'Action': e['action']} for e in record['timeline']],
                 hide_index=True, width='stretch')
    for error in record['errors']:
        st.caption(error)
    if record.get('last_change'):
        st.json(record['last_change'])
