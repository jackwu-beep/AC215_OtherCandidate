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
from inspectbeforebuy_app.assessment_view import assessment_rows

API = os.getenv('API_URL', 'http://127.0.0.1:8000').rstrip('/')
ROOT = Path(__file__).resolve().parent
DEMO_ROOT = ROOT / 'demo_assets'
DEMO_LISTINGS = json.loads((DEMO_ROOT/'listings.json').read_text())
DEMO_REPLIES = json.loads((DEMO_ROOT/'replies.json').read_text())
PAGES = {'listings':('views/listings.py','Tracked listings'), 'add':('views/add.py','Add listing'),
         'progress':('views/progress.py','Inspection progress'), 'review':('views/review.py','Review listing'),
         'workspace':('views/workspace.py','Listing workspace'), 'preferences':('views/preferences.py','Buyer preferences'),
         'investigate':('views/investigate.py','Product investigation')}
if os.getenv('IBB_GOALS_UI') == '1':
    PAGES = {'goals': ('views/goals.py', 'Investigate')}


def call(method, path, body=None):
    with httpx.Client(timeout=60, trust_env=False) as c:
        r = c.request(method, API+path, json=body)
        r.raise_for_status()
        return r.json()


def go(page, **ids):
    # Only stable identifiers go into URLs, never credentials, descriptions or image bytes.
    if page=='progress':
        st.session_state['last_inspection_run']=ids.get('run_id')
        st.session_state['active_review']={'run_id':ids['run_id']}
    elif page=='review' and ids:
        st.session_state['active_review']={k:str(v) for k,v in ids.items() if v is not None}
    elif page=='workspace' and ids.get('tracker_id'):
        st.session_state['active_review']={'tracker_id':ids['tracker_id']}
    if st.session_state.get('notice'): st.session_state['notice_page']=page
    st.session_state['_navigation'] = {'page':page,'ids':{k:str(v) for k,v in ids.items() if v is not None}}
    st.switch_page(PAGES[page][0], query_params={k:str(v) for k,v in ids.items() if v is not None})


def action(record, **values):
    return {'event_id':uuid4().hex, 'expected_revision':record['revision'], **values}


def guarded(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        try:
            if st.session_state.get('notice') and st.session_state.get('notice_page',st.session_state.get('current_page'))==st.session_state.get('current_page'):
                st.success(st.session_state.pop('notice'))
                st.session_state.pop('notice_page',None)
            fn(*args, **kwargs)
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
    from .theme import apply_theme
    apply_theme()
    st.session_state['current_page'] = current
    if os.getenv('IBB_GOALS_UI') == '1':
        with st.sidebar:
            st.markdown('<div class="buy-brand">Inspect<span>BeforeBuy</span></div>', unsafe_allow_html=True)
        return
    with st.container(key='app_navigation'):
        brand, listings, add, settings = st.columns([4, 1.3, 1.3, 1])
        brand.markdown('### InspectBeforeBuy')
        if listings.button('My listings', key='nav_listings', width='stretch'): go('listings')
        if add.button('Add listing', key='nav_add', width='stretch'): go('investigate')
        with settings.popover('Settings', width='stretch'):
            if st.button('Buyer preferences', key='nav_preferences'): go('preferences')
            if st.button('Check API connection'):
                try: st.json(call('GET','/health'))
                except httpx.HTTPError: st.error('API unavailable')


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
    # A profile can be removed in another page/session while this draft survives.
    fallback = options[0] if default is None else default
    drafts = st.session_state.setdefault('drafts', {})
    if key in drafts and drafts[key] not in options:
        drafts[key] = fallback
    widget_key = '_draft_' + key
    if widget_key in st.session_state and st.session_state[widget_key] not in options:
        st.session_state[widget_key] = fallback
    return draft_widget('selectbox', label, key, options[0] if default is None else default, options=options, **kwargs)


def check(label, key, value=False):
    return draft_widget('checkbox', label, key, value)


def reference_input(reference):
    """Convert a saved reference to the existing preview/import request fields."""
    body={k:reference[k] for k in ('goals','context') if reference.get(k)}
    profile=reference.get('profile')
    if profile: body.update(buyer_profile_id=profile['profile_id'],buyer_profile_revision=profile['revision'])
    return body


def show_requirement_reference(reference, purpose='Inspection reference'):
    reference=reference or {}
    profile=reference.get('profile')
    st.subheader(purpose)
    if profile:
        st.write('Buyer profile:',profile['name'],'· Revision',profile['revision'])
        st.caption('Profile ID: '+profile['profile_id'])
    elif reference.get('mode')=='manual':
        st.write('Manual requirements · no reusable buyer profile selected')
    else:
        st.info('No buyer requirement reference was saved for this inspection. A new inspection records the current profile or manual requirements.')
        return
    with st.expander(purpose+' criteria'):
        if profile:
            st.dataframe([{'Criterion':field.replace('_',' '),'Importance':v['importance'],'Target':str(v.get('target'))}
                for field,v in profile['requirements'].items() if isinstance(v,dict) and 'importance' in v],hide_index=True,width='stretch')
        goals=reference.get('goals') or {}
        active={k:v for k,v in goals.items() if v is not None and v is not False and v!='any'}
        if active: st.write('Additional checks and evidence policy' if profile else 'Requirements and evidence policy',active)


def requirements(prefix, defaults=None):
    defaults=defaults or {}
    initial_goals=defaults.get('goals') or {}
    initial_context=defaults.get('context') or {}
    profiles=call('GET','/buyer-profiles')
    ids=[None]+[p['profile_id'] for p in profiles]
    initial_profile=defaults.get('buyer_profile_id')
    if initial_profile not in ids:
        if initial_profile: st.warning('The previously selected buyer profile is no longer available. Choose another profile or set manual requirements before confirming.')
        initial_profile=None
    pid = choice('Buyer profile', ids, prefix+'profile',initial_profile,
        format_func=lambda v: 'Use requirements below' if v is None else next(p['name'] for p in profiles if p['profile_id']==v))
    body = {}
    if pid:
        history = call('GET',f'/buyer-profiles/{pid}/history')
        versions=[p['revision'] for p in reversed(history)]
        initial_revision=defaults.get('buyer_profile_revision') if pid==defaults.get('buyer_profile_id') else None
        if initial_revision not in versions: initial_revision=None
        revision = choice('Buyer profile revision', versions, prefix+pid+'revision',initial_revision)
        selected=next(p for p in history if p['revision']==revision)
        st.caption('Inspection and assessment profile: '+selected['name']+' · Revision '+str(revision))
        with st.expander('Selected buyer criteria'): st.json(selected['requirements'])
        body.update(buyer_profile_id=pid, buyer_profile_revision=revision)
    use_battery = check('Require minimum battery capacity', prefix+'battery', initial_goals.get('minimum_battery') is not None if 'minimum_battery' in initial_goals else True) if not pid else False
    minimum = draft_widget('number_input','Minimum capacity (%)',prefix+'minimum',float(initial_goals['minimum_battery'] if initial_goals.get('minimum_battery') is not None else 90.0),min_value=0.0,max_value=100.0) if use_battery else None
    goals = {'minimum_battery':minimum}
    for field,label in [('carrier_unlocked','Require carrier unlocked'),('no_cracks','Require no visible cracks')]:
        goals[field] = check(label, prefix+field,initial_goals.get(field,False)) if not pid else False
    for field,label in [('account_unlocked','Require account lock off'),('fully_working','Require fully working')]: goals[field]=check(label,prefix+field,initial_goals.get(field,False))
    goals['parts'] = choice('Replacement-parts preference',['any','known_history','OEM'],prefix+'parts',initial_goals.get('parts','any'))
    goals['evidence'] = choice('Acceptable information',['observable_artifact','seller_statement'],prefix+'evidence',initial_goals.get('evidence','observable_artifact'))
    body['goals'] = goals
    with st.expander('Seller access and inventory'):
        body['context'] = {k:choice(label,opts,prefix+k,initial_context.get(k,'unknown')) for k,label,opts in [
            ('inventory','Inventory',['unknown','single','batch']),('access','Seller access to actual phone',['unknown','available','unavailable']),
            ('power','Phone can power on',['unknown','available','unavailable'])]}
        body['context']['sealed'] = check('Sealed; do not ask to open it',prefix+'sealed',initial_context.get('sealed',False))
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
    go('review',preview_id=preview['preview_id'])


def open_created(record):
    go('workspace',tracker_id=record['tracker_id'],section='Overview')


def get_tracker():
    tid=st.query_params.get('tracker_id')
    if not tid:
        st.session_state['notice']='Choose a listing to open its workspace.'
        go('listings')
    try:
        record=call('GET','/trackers/'+tid)
        st.session_state['active_review']={'tracker_id':tid}
        return record
    except httpx.HTTPStatusError as e:
        if e.response.status_code != 404: raise
        if st.session_state.get('active_review',{}).get('tracker_id')==tid: st.session_state.pop('active_review',None)
        st.session_state['notice']='This listing was removed or is no longer available.'
        go('listings')


def assessment(record):
    st.write('Decision:',record['analysis']['decision'].replace('_',' ').capitalize())
    st.dataframe(assessment_rows(record),hide_index=True,width='stretch')
    st.caption('Extracted readings appear as soon as inspection completes. Requirement outcomes use qualified evidence and your selected buyer requirements.')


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
