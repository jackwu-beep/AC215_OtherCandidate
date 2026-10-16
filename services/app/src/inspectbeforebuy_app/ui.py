"""Presentation helpers; workflow state lives outside ephemeral widget keys."""
import base64
import copy
import json
import os
from functools import wraps
from pathlib import Path
from uuid import uuid4
import httpx
import streamlit as st

API = os.getenv('API_URL', 'http://127.0.0.1:8000').rstrip('/')
ROOT = Path(__file__).resolve().parent
DEMO_ROOT = ROOT / 'demo_assets'
DEMO_LISTINGS = json.loads((DEMO_ROOT/'listings.json').read_text())
DEMO_REPLIES = json.loads((DEMO_ROOT/'replies.json').read_text())
PAGES = {'listings':('pages/listings.py','Tracked listings'), 'add':('pages/add.py','Add listing'),
         'progress':('pages/progress.py','Inspection progress'), 'review':('pages/review.py','Review listing'),
         'workspace':('pages/workspace.py','Listing workspace'), 'preferences':('pages/preferences.py','Buyer preferences')}


def call(method, path, body=None):
    with httpx.Client(timeout=60, trust_env=False) as c:
        r = c.request(method, API+path, json=body)
        r.raise_for_status()
        return r.json()


def go(page, **ids):
    # Only stable identifiers go into URLs, never credentials, descriptions or image bytes.
    if page=='progress': st.session_state['last_inspection_run']=ids.get('run_id')
    if st.session_state.get('notice'): st.session_state['notice_page']=page
    st.session_state['_navigation'] = {'page':page,'ids':{k:str(v) for k,v in ids.items() if v is not None}}
    st.switch_page(PAGES[page][0], query_params={k:str(v) for k,v in ids.items() if v is not None})


def action(record, **values):
    return {'event_id':uuid4().hex, 'expected_revision':record['revision'], **values}


def guarded(fn):
    @wraps(fn)
    def run():
        try:
            if st.session_state.get('notice') and st.session_state.get('notice_page',st.session_state.get('current_page'))==st.session_state.get('current_page'):
                st.success(st.session_state.pop('notice'))
                st.session_state.pop('notice_page',None)
            fn()
        except httpx.HTTPStatusError as e:
            try: detail = e.response.json().get('detail', 'Request rejected')
            except ValueError: detail = 'Request rejected'
            st.error(str(detail))
            if e.response.status_code == 409:
                st.info('This record changed. Refresh this page before submitting again.')
        except httpx.HTTPError:
            st.error('The API could not be reached. Your inputs are preserved; retry when it is available.')
    return run


def shell(current):
    st.title('InspectBeforeBuy')
    st.caption('Add listing → Inspect photos → Review → Track and reassess')
    st.session_state['current_page'] = current
    with st.sidebar:
        for page in ('listings','add','preferences'):
            if st.button(PAGES[page][1], key='nav_'+page, width='stretch'): go(page)
        if st.button('Check API connection'):
            try: st.json(call('GET','/health'))
            except httpx.HTTPError: st.error('API unavailable')
    if current != 'listings' and st.button('Back to listings'): go('listings')


def draft_widget(kind, label, key, default=None, **kwargs):
    drafts = st.session_state.setdefault('drafts', {})
    widget_key = '_draft_' + key
    if widget_key not in st.session_state:
        st.session_state[widget_key] = drafts.get(key, default)
    def save(): drafts[key] = st.session_state[widget_key]
    return getattr(st, kind)(label, key=widget_key, on_change=save, **kwargs)


def text(label, key, value='', area=False):
    return draft_widget('text_area' if area else 'text_input', label, key, value)


def choice(label, options, key, default=None, **kwargs):
    return draft_widget('selectbox', label, key, options[0] if default is None else default, options=options, **kwargs)


def check(label, key, value=False):
    return draft_widget('checkbox', label, key, value)


def requirements(prefix):
    profiles = call('GET','/buyer-profiles')
    pid = choice('Buyer profile', [None]+[p['profile_id'] for p in profiles], prefix+'profile',
        format_func=lambda v: 'Use requirements below' if v is None else next(p['name'] for p in profiles if p['profile_id']==v))
    body = {}
    if pid:
        history = call('GET',f'/buyer-profiles/{pid}/history')
        revision = choice('Buyer profile revision', [p['revision'] for p in reversed(history)], prefix+pid+'revision')
        st.json(next(p['requirements'] for p in history if p['revision']==revision))
        body.update(buyer_profile_id=pid, buyer_profile_revision=revision)
    use_battery = check('Require minimum battery capacity', prefix+'battery', True) if not pid else False
    minimum = draft_widget('number_input','Minimum capacity (%)',prefix+'minimum',90.0,min_value=0.0,max_value=100.0) if use_battery else None
    goals = {'minimum_battery':minimum}
    for field,label in [('carrier_unlocked','Require carrier unlocked'),('no_cracks','Require no visible cracks')]:
        goals[field] = check(label, prefix+field) if not pid else False
    for field,label in [('account_unlocked','Require account lock off'),('fully_working','Require fully working')]: goals[field]=check(label,prefix+field)
    goals['parts'] = choice('Replacement-parts preference',['any','known_history','OEM'],prefix+'parts')
    goals['evidence'] = choice('Acceptable information',['observable_artifact','seller_statement'],prefix+'evidence')
    body['goals'] = goals
    with st.expander('Seller access and inventory'):
        body['context'] = {k:choice(label,opts,prefix+k) for k,label,opts in [
            ('inventory','Inventory',['unknown','single','batch']),('access','Seller access to actual phone',['unknown','available','unavailable']),
            ('power','Phone can power on',['unknown','available','unavailable'])]}
        body['context']['sealed'] = check('Sealed; do not ask to open it',prefix+'sealed')
    return body


def bundled_images(body):
    body = copy.deepcopy(body)
    for i in body['images']: i['data_base64']=base64.b64encode((DEMO_ROOT/i.pop('file')).read_bytes()).decode()
    return body


def add_demo(sample):
    body = bundled_images(sample['listing'])
    body.update(listing_id='demo-'+sample['id']+'-'+uuid4().hex,is_simulated=True,use_llm=False)
    if sample.get('buyer_requirements'):
        p=call('POST','/buyer-profiles',{'name':sample['label'],'requirements':sample['buyer_requirements']})
        body.update(buyer_profile_id=p['profile_id'],buyer_profile_revision=p['revision'])
    return call('POST','/trackers',body)


def start_preview(preview):
    if preview['requires_variant_selection']: go('review',preview_id=preview['preview_id'])
    run=call('POST','/inspections',{'event_id':'preview-initial','preview_id':preview['preview_id']})
    go('progress',run_id=run['run_id'])


def open_created(record):
    if record['images']:
        run=call('POST','/inspections',{'event_id':'initial','tracker_id':record['tracker_id'],'expected_revision':record['revision']})
        go('progress',run_id=run['run_id'])
    go('workspace',tracker_id=record['tracker_id'],section='Overview')


def get_tracker():
    tid=st.query_params.get('tracker_id')
    if not tid:
        st.session_state['notice']='Choose a listing to open its workspace.'
        go('listings')
    try: return call('GET','/trackers/'+tid)
    except httpx.HTTPStatusError as e:
        if e.response.status_code != 404: raise
        st.session_state['notice']='This listing was removed or is no longer available.'
        go('listings')


def assessment(record):
    st.write('Decision:',record['analysis']['decision'].replace('_',' ').capitalize())
    st.dataframe([{'Field':f['label'],'Target':str(f.get('target','')),'Seller claim':str(f.get('declared_value',f.get('declared_values',''))),
        'Qualified reading':str(f.get('observed_value',f.get('observed_values',''))),'Requirement':f['requirement_status'],
        'Evidence':f['evidence_status'],'Basis':f['basis']} for f in record['analysis']['findings']],hide_index=True,width='stretch')


def photo_readings(image):
    rows = image.get('findings') or [{'field':o['field'],'extracted_reading':o.get('value'),
        'evidence_qualification':'awaiting_association' if image['association']=='unknown' else 'sample_only' if image['association']=='sample' else 'qualified_image'}
        for o in image.get('observations',[])]
    if rows:
        for r in rows:
            st.write('Extracted reading:',r['field'].replace('_',' '), '→', str(r['extracted_reading']))
            st.caption('Evidence qualification: '+r['evidence_qualification'].replace('_',' '))
    else: st.caption('Extracted reading: unknown. Identify this photo or supply a clearer settings image.')
    if image.get('error'): st.caption(image['error'])
    if image['association']=='unknown': st.info('Confirm whether this shows the offered unit before relying on its reading.')
