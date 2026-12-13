import base64
from datetime import datetime, timedelta, timezone
import json
import html
import hashlib
import os
import re
import time
from decimal import Decimal
from zoneinfo import ZoneInfo
from uuid import uuid4

import httpx
import streamlit as st

from inspectbeforebuy_app.goal_client import call, headers
from inspectbeforebuy_app.goal_board import display_label, evidence_value, presentation, suggest_query
from inspectbeforebuy_app.goal_filters import render_conditions,condition_text,comparison_rows
from inspectbeforebuy_app import goal_design, goal_refresh
from inspectbeforebuy_app.photo_upload import PHOTO_UPLOAD_HINT, photo_upload
from inspectbeforebuy_app.ui import guarded


def act(goal, operation, candidate_id=None):
    updated=call('POST', '/v1/goals/' + goal['goal_id'] + '/actions', {'event_id': uuid4().hex,
        'expected_revision': goal['revision'], 'action': operation, 'candidate_id': candidate_id})
    goal_refresh.remember(updated)
    st.rerun()


@st.dialog('Stop this search?')
@guarded
def stop_search(goal):
    st.write('Your candidates and evidence will remain available. Automatic investigation will stop. You can pause instead if you may want to resume.')
    if st.button('Stop this search', type='primary', key='confirm_stop_' + goal['goal_id']):
        act(goal, 'cancel')


@st.dialog('Edit purchase conditions',width='large',on_dismiss=goal_refresh.close_editor)
@guarded
def edit_conditions(goal):
    st.session_state['goal_editing_conditions']=True
    version=goal['goal_id']+'_'+str(goal['requirements_revision'])
    query=st.text_input('Product or model',value=goal.get('search_query') or goal['request'][:300],max_chars=300,key='spec_product_'+version)
    category=goal['category']
    if category=='unknown':
        category=st.selectbox('Product category',['unknown','phone','camera','computer'],key='spec_category_'+version)
    definitions=st.session_state.get('goal_condition_schema',{}).get('categories',{}).get(category,[])
    st.caption('Saving updates this purchase. Existing results are checked against the new conditions.')
    existing=(goal.get('intent') or {}).get('requirements',goal.get('requirements',[]))
    if not existing:
        parsed=call('POST','/v1/input/analyze',{'request':goal['request'],'category':goal['category']})
        existing=parsed['requirements']
    parse_key=[goal['goal_id'],query,category]
    cached=st.session_state.get('goal_edit_condition_parse')
    if not cached or cached[0]!=parse_key:
        parsed=call('POST','/v1/input/analyze',{'request':query,'search_query':query,'category':category}) if len(query.strip())>=3 else {}
        cached=(parse_key,parsed.get('search_conditions',[]),parsed.get('clarifications',[]))
        st.session_state['goal_edit_condition_parse']=cached
    configuration=cached[1]
    indexed={r['attribute']:r for r in existing}
    for row in configuration:
        if row['attribute'] not in indexed or query.strip()!=(goal.get('search_query') or '').strip():
            indexed[row['attribute']]=row
    rows,errors=render_conditions(definitions,list(indexed.values()),'edit_'+goal['goal_id']+'_'+str(goal['requirements_revision'])+'_',configuration=configuration)
    errors+=cached[2]
    st.caption('Conditions written in the product name also apply. Edit the product name to remove them.')
    scope=st.selectbox('Price includes',['all_in','before_tax'],index=0 if goal['budget_scope']=='all_in' else 1,
        format_func=lambda v:'Item, shipping and tax' if v=='all_in' else 'Item and shipping, before tax',key='spec_scope_'+version)
    notes=st.text_area('Other needs or preferences (optional)',value=goal.get('purchase_notes',''),key='spec_notes_'+version)
    for error in errors:
        st.warning(error)
    if st.button('Save conditions',type='primary',disabled=bool(errors) or len(query.strip())<2):
        current=call('GET','/v1/goals/'+goal['goal_id'])
        if current['requirements_revision']!=goal['requirements_revision']:
            st.warning('Conditions changed while you were editing. Review the latest version before saving.')
            return
        updated=call('PUT','/v1/goals/'+goal['goal_id']+'/specification',{'event_id':uuid4().hex,'expected_revision':current['revision'],
            'search_query':query.strip(),'category':category,'conditions':rows,'budget_scope':scope,'notes':notes})
        goal_refresh.remember(updated)
        st.session_state['goal_notice']=(goal['goal_id'],'Conditions updated. Your purchase history is retained.')
        goal_refresh.close_editor()
        st.rerun()


@st.dialog('Remove this purchase?')
@guarded
def archive_purchase(goal):
    st.write('Tracking and notifications will stop. The purchase moves out of your active list and can be restored.')
    if st.button('Remove purchase',type='primary'):
        current=call('GET','/v1/goals/'+goal['goal_id'])
        call('POST','/v1/goals/'+goal['goal_id']+'/actions',{'event_id':uuid4().hex,'expected_revision':current['revision'],'action':'archive'})
        if st.query_params.get('goal_id')==goal['goal_id']:
            st.query_params.pop('goal_id',None)
        st.rerun()


@st.dialog('Compare investigation results', width='large', on_dismiss='rerun')
@guarded
def compare_items(goal,identities):
    def table():
        report=call('POST','/v1/goals/'+goal['goal_id']+'/comparison',{'candidate_ids':identities})
        st.caption(str(report['investigated_count'])+' of '+str(len(identities))+' investigated')
        st.button('Refresh comparison',key='refresh_comparison_'+goal['goal_id'])
        view=st.radio('Show',['My requirements and key facts','Only differences','All details'],horizontal=True,key='comparison_view_'+goal['goal_id'])
        if view!='All details':
            report={**report,'rows':[row for row in report['rows'] if row.get('condition') or row['attribute'] in ('item_price','shipping_price','listed_total','condition','cosmetic_condition','repair_disclosure','return_policy')]}
        if view=='Only differences':
            report={**report,'rows':[row for row in report['rows'] if len({json.dumps(item['cells'][row['attribute']].get('value'),sort_keys=True) for item in report['items']})>1]}
        if report['investigated_count']<len(identities):
            st.info('Some items have not been investigated. Their entries show listing claims and unknowns; purchase recommendations require completed checks.')
        st.dataframe(comparison_rows(report),hide_index=True,width='stretch',row_height=76,height=460)
        for n,item in enumerate(report['items']):
            st.write(str(n+1)+'. '+item['title'])
            candidate=next(c for c in goal['candidates'] if c['candidate_id']==item['candidate_id'])
            marketplace_handoff(goal,candidate,None,prefix='compare_')
            with st.expander('Evidence · '+str(n+1)):
                detail=call('GET','/v1/goals/'+goal['goal_id']+'/candidates/'+item['candidate_id'])
                show_evidence(goal,candidate,(detail['investigation'] or {}).get('evidence',[]))
            if item.get('review_status')=='APPROVE':
                st.caption('Investigation checked · purchase eligibility is assessed separately')
            for badge in item['badges']:
                st.caption(badge)
            if item['cautions']:
                st.caption(' · '.join(item['cautions']))
            if item.get('price_gap_usd') is not None:
                st.caption('Listed total difference: +$'+format(item['price_gap_usd'],'.2f')+' before tax')
            elif item.get('item_price_gap_usd') is not None:
                st.caption('Item-price difference: +$'+format(item['item_price_gap_usd'],'.2f')+' · shipping and tax excluded')
        st.caption(report['notice'])
    table()


@st.dialog('Budget (optional)')
@guarded
def edit_budget(goal):
    requirements=(goal.get('intent') or {}).get('requirements',goal.get('requirements',[]))
    current=next((r['target'] for r in requirements if r['attribute']=='total_price_usd' and r['operator']=='lte'),None)
    st.caption('You can explore models and prices without a budget. Set or change it whenever you are ready.')
    state_key=goal['goal_id'] + '_' + str(goal['requirements_revision'])
    choice=st.radio('Budget preference',['No budget yet','Set a maximum'],index=0 if current is None else 1,key='budget_choice_' + state_key)
    amount=st.number_input('Maximum budget in USD',min_value=0.01,value=float(current) if current is not None else None,format='%.2f',disabled=choice=='No budget yet',key='budget_amount_' + state_key)
    st.caption('Includes item, shipping and tax.' if goal['budget_scope']=='all_in' else 'Includes item and shipping, before tax.')
    if st.button('Save budget',type='primary'):
        if choice=='Set a maximum' and amount is None:
            st.warning('Enter a maximum, or choose No budget yet.')
            return
        selected=amount if choice=='Set a maximum' else None
        if selected==current:
            st.rerun()
        draft=call('POST','/v1/input/preview',{'request':'Update my purchase budget.','selected_goal_id':goal['goal_id'],
            'budget_usd':selected,'clear_budget':selected is None,'budget_scope':goal['budget_scope'],
            'timezone':st.context.timezone or 'America/New_York'})
        if not draft['ready']:
            for question in draft['clarifications']:
                st.warning(question)
            return
        call('POST','/v1/input/commit',{'draft_id':draft['draft_id'],'event_id':draft['draft_id']})
        st.session_state['goal_notice']=(goal['goal_id'],'Budget removed. Exploring without a price ceiling.' if selected is None else 'Budget updated. Candidates are being reassessed.')
        st.rerun()



def review_feedback(goal, candidate, action, **values):
    call('POST', '/v1/goals/' + goal['goal_id'] + '/candidates/' + candidate['candidate_id'] + '/feedback', {
        'event_id': uuid4().hex, 'expected_revision': goal['revision'], 'action': action, **values})


def show_evidence(goal,candidate,entries):
    images=set()
    for entry in entries:
        st.write(display_label(entry['attribute'])+': '+str(entry.get('value')))
        st.caption(entry['kind'].replace('_',' ')+' · '+entry['text'])
        match=re.search(r'Attached image sha256: ([0-9a-f]{64})',entry['text'])
        if match and match[1] not in images:
            images.add(match[1])
            path='/v1/goals/'+goal['goal_id']+'/candidates/'+candidate['candidate_id']+'/photos/'+match[1]
            cache=st.session_state.setdefault('evidence_image_cache',{})
            load_image = st.button('Load original photo',key='evidence_photo_'+candidate['candidate_id']+'_'+match[1])
            if load_image and path not in cache:
                try:
                    response=httpx.get(os.getenv('API_URL','http://127.0.0.1:8000').rstrip('/')+path,headers=headers(),timeout=10,trust_env=False)
                    if response.status_code==200:
                        cache[path]=response.content
                except httpx.HTTPError:
                    st.caption('Original image could not be loaded. The saved reference is retained.')
            if path in cache:
                st.image(cache[path],caption='Original supplied image · '+entry['kind'].replace('_',' '),width=300)


@st.dialog('Why reject this option?')
@guarded
def reject_option(goal, candidate):
    options = {row['code']: row['label'] for row in candidate.get('decision_summary', {}).get('feedback_options', []) if row['code'] != 'custom'}
    st.caption('Choose all that apply, or leave a short reason below. Reasons are optional.')
    with st.form('reject_option_' + candidate['candidate_id']):
        reasons = st.multiselect('Reasons', list(options), format_func=options.get)
        note = st.text_area('Anything else?', max_chars=500, placeholder='Add a reason that is missing from the suggestions')
        scope = st.checkbox('Remember these preferences for this purchase', value=False)
        st.caption('Specific disclosed issues can filter similar listings. Other reasons are saved as notes for investigation. Nothing is shared with other purchases.')
        save = st.form_submit_button('Reject this option', type='primary')
    if save:
        if scope and not reasons and not note.strip():
            st.warning('Choose a reason or add a note before remembering a preference.')
            return
        review_feedback(goal, candidate, 'reject', reason_codes=reasons, reason_code='custom' if note.strip() else 'not_for_me',
            note=note, scope='goal' if scope else 'listing')
        st.session_state['goal_notice'] = (goal['goal_id'], 'Item rejected. Preferences saved for this purchase.' if scope else 'Item rejected. You can undo this in Ruled out.')
        st.rerun()


def import_evidence(goal,candidate,investigation):
    st.markdown('**Add a seller reply or unit screenshot**')
    key='intake_'+candidate['candidate_id']+'_'
    reply=st.text_area('Paste the reply or describe the facts shown',key=key+'text',placeholder='Paste the actual seller reply, or describe facts shown in the attached image.')
    image_data,image,upload_error=photo_upload('Attach the original screenshot or photo (optional)',key+'image')
    st.caption(PHOTO_UPLOAD_HINT + ' A screenshot supports only the facts it shows; it does not establish overall device condition.')
    if upload_error:
        st.warning(upload_error)
        return
    sources={'seller_statement':'Seller reply or promise','observation':'I checked the facts shown for this exact unit','buyer_confirmation':'My confirmation'}
    kind=st.selectbox('What is the source?',list(sources),format_func=sources.get,key=key+'kind')
    signature=hashlib.sha256(json.dumps([reply,kind,image_data,goal['requirements_revision']]).encode()).hexdigest()
    if st.button('Review facts before saving',key=key+'preview',disabled=not reply.strip() and not image):
        draft=call('POST','/v1/goals/'+goal['goal_id']+'/candidates/'+candidate['candidate_id']+'/evidence/preview',
            {'text':reply,'kind':kind,'image_base64':image_data})
        st.session_state[key+'draft']=(signature,draft)
    saved=st.session_state.get(key+'draft')
    if not saved or saved[0]!=signature:
        return
    draft=saved[1]
    for message in draft['warnings']:
        st.caption(message)
    if image:
        st.image(image,caption='Original supplied image · identity and facts require your confirmation',width=300)
    st.caption(draft['notice'])
    if not draft['evidence']:
        st.info('No unambiguous facts found. Enter labels such as Battery health: 93%, or use the detailed form below. The attachment remains saved with this listing.')
        return
    entries=[]
    inactive={i for e in (investigation or {}).get('evidence',[]) for i in e.get('supersedes',[])}
    with st.form(key+'confirm_'+signature):
        for entry in draft['evidence']:
            if st.checkbox(display_label(entry['attribute'])+': '+str(entry['value']),value=True,key=key+entry['attribute']+signature):
                row=dict(entry)
                previous=[e for e in (investigation or {}).get('evidence',[]) if e['evidence_id'] not in inactive
                    and e['attribute']==row['attribute'] and e['kind']==row['kind'] and e.get('value')!=row['value']]
                if previous and st.checkbox('This corrects the earlier '+display_label(row['attribute'])+' evidence',key=key+'correct_'+row['attribute']+signature):
                    row['supersedes']=[e['evidence_id'] for e in previous]
                entries.append(row)
        confirmed=st.checkbox('I checked these values and confirm they describe the exact offered unit now')
        submit=st.form_submit_button('Save selected facts and reassess',type='primary')
    if submit:
        if not confirmed or not entries:
            st.warning('Select the supported facts and confirm the exact unit before saving.')
            return
        current=call('GET','/v1/goals/'+goal['goal_id'])
        if current['requirements_revision']!=draft['requirements_revision']:
            st.warning('Your conditions changed. Review the facts again before saving.')
            return
        latest=call('GET','/v1/goals/'+goal['goal_id']+'/candidates/'+candidate['candidate_id'])
        if (latest['investigation'] or {}).get('revision')!=draft['case_revision']:
            st.warning('The evidence changed. Review a new preview before saving.')
            return
        call('POST','/v1/goals/'+goal['goal_id']+'/candidates/'+candidate['candidate_id']+'/evidence',
            {'event_id':uuid4().hex,'expected_revision':current['revision'],'evidence':entries})
        st.session_state.pop(key+'draft',None)
        st.session_state['goal_notice']=(goal['goal_id'],'Facts saved. Investigation and comparison are updating.')
        st.rerun()


def evidence(goal, candidate, investigation):
    import_evidence(goal,candidate,investigation)
    attributes = sorted({c['attribute'] for c in (investigation or {}).get('checks', {}).values()}
        | {r['attribute'] for r in (goal.get('intent') or {}).get('requirements', goal.get('requirements', []))})
    missing={c['attribute'] for c in (investigation or {}).get('checks', {}).values() if c.get('requirement_status') != 'MET'}
    attributes.sort(key=lambda attribute:(attribute not in missing,display_label(attribute)))
    if not attributes:
        st.caption('Add a requirement before recording evidence.')
        return
    st.caption('Record what the seller supplied. A promise stays a seller claim; a matching unit screenshot or check can supply observed evidence.')
    sources = {'seller_statement': 'Seller reply or promise', 'observation': 'Screenshot or check of this exact unit', 'buyer_confirmation': 'My confirmation'}
    with st.expander('Record or correct one fact manually'), st.form('goal_evidence_' + candidate['candidate_id']):
        attribute = st.selectbox('Requirement', attributes, format_func=display_label)
        value = st.text_input('Value shown or stated', help='Use a number, true/false, or text as appropriate')
        kind = st.selectbox('Evidence source', list(sources), format_func=sources.get)
        text = st.text_area('Supporting quote or what the screenshot shows')
        entries={e['evidence_id']: e for e in (investigation or {}).get('evidence', [])}
        correction = st.multiselect('Corrects earlier evidence (optional)', list(entries), format_func=lambda key: display_label(entries[key]['attribute']) + ' · ' + str(entries[key].get('value')) + ' · ' + entries[key]['text'][:60])
        confirmed = st.checkbox('This evidence refers to the exact unit offered in this listing')
        submit = st.form_submit_button('Save evidence and reassess', type='primary')
    if submit:
        if not confirmed or not text.strip() or not value.strip():
            st.warning('Confirm the exact unit and include a value with supporting evidence.')
            return
        requirements=(goal.get('intent') or {}).get('requirements', goal.get('requirements', []))
        requirement=next((r for r in requirements if r['attribute']==attribute),{'attribute':attribute})
        try:
            parsed = evidence_value(value,requirement)
        except ValueError as error:
            st.warning(str(error))
            return
        earlier = {e['evidence_id']: e for e in (investigation or {}).get('evidence', [])}
        if any(earlier[key]['attribute'] != attribute or earlier[key]['kind'] != kind for key in correction):
            st.warning('A correction must concern the same requirement and source type as the earlier evidence.')
            return
        call('POST', '/v1/goals/' + goal['goal_id'] + '/candidates/' + candidate['candidate_id'] + '/evidence', {
            'event_id': uuid4().hex, 'expected_revision': goal['revision'], 'evidence': [{'evidence_id': 'user_' + uuid4().hex,
                'attribute': attribute, 'value': parsed, 'kind': kind, 'text': text, 'subject': candidate['item_id'],
                'time': 'current', 'certainty': 'asserted', 'supersedes': correction}]})
        st.session_state['goal_notice'] = (goal['goal_id'], 'Evidence saved. The candidate is being reassessed.')
        st.rerun()


def experience_panel(goal):
    saved = call('GET', '/v1/experiences')
    current = next((r for r in saved if r['source_goal_id'] == goal['goal_id']), None)
    if goal['lifecycle'] in ('PURCHASED', 'CANCELLED', 'EXPIRED'):
        with st.expander('Save what you learned from this purchase'):
            options = ['satisfied', 'problem', 'returned'] if goal['lifecycle'] == 'PURCHASED' else ['decided_against', 'cancelled']
            with st.form('goal_experience_' + goal['goal_id']):
                outcome = st.selectbox('Your outcome', options, index=options.index(current['outcome']) if current and current['outcome'] in options else 0, format_func=lambda v: v.replace('_', ' ').capitalize())
                lesson = st.text_area('What would you like to remember?', value=(current or {}).get('lesson', ''), max_chars=600)
                topics = st.multiselect('Relevant topics', ['general', 'price', 'storage', 'battery', 'condition', 'portability', 'compatibility', 'seller'], default=(current or {}).get('topics', []), max_selections=3)
                reuse = st.checkbox('Show this lesson for my future purchases in this category', value=(current or {}).get('status') == 'ACTIVE')
                confirmed = st.checkbox('This is my own experience and the outcome is correct')
                st.caption('Past lessons can guide future questions. Prices and device condition must be checked again for each item.')
                save = st.form_submit_button('Save experience')
            if save:
                if not confirmed or not topics or len(lesson.strip()) < 3:
                    st.warning('Confirm your outcome, add a lesson and choose a topic.')
                else:
                    call('POST', '/v1/goals/' + goal['goal_id'] + '/experience', {'event_id': uuid4().hex,
                        'expected_revision': goal['revision'], 'expected_memory_revision': (current or {}).get('revision', 0),
                        'outcome': outcome, 'lesson': lesson, 'topics': topics, 'reuse_for_future': reuse, 'confirmed': True})
                    st.rerun()
    if goal.get('experience_context'):
        with st.expander('Relevant past experiences'):
            for row in goal['experience_context']:
                st.write(row['lesson_excerpt'])
                st.caption('Your reported ' + row['outcome'].replace('_', ' ') + ' outcome from an earlier purchase')
                st.link_button('Open source purchase', '?goal_id=' + row['source_goal_id'])
    if saved and goal['lifecycle'] == 'OPEN' and st.button('Refresh relevant past experiences', key='refresh_experiences_' + goal['goal_id']):
        act(goal, 'apply_experiences')
    if not saved:
        return
    with st.expander('Saved lessons (' + str(len(saved)) + ')'):
        for row in saved:
            st.write(row['lesson'])
            who = 'myself' if row['person'] == 'self' else row['person'].removeprefix('other:')
            st.caption(row['category'] + ' · for ' + who + ' · ' + row['status'].replace('_', ' ').lower())
            if row['status'] == 'ACTIVE' and st.button('Stop reusing this lesson', key='forget_' + row['experience_id']):
                call('POST', '/v1/experiences/' + row['experience_id'] + '/forget', {'event_id': uuid4().hex, 'expected_revision': row['revision']})
                st.rerun()



def marketplace_handoff(goal, candidate, record, prefix=''):
    record = record if record is not None else candidate.get('investigation_summary')
    if record is None and candidate.get('case_id'):
        detail=call('GET','/v1/goals/'+goal['goal_id']+'/candidates/'+candidate['candidate_id'])
        record=detail['investigation']
        candidate={**candidate,**detail['candidate']}
    if not candidate.get('marketplace_url'):
        st.button('View on eBay', disabled=True, key=prefix + 'no_listing_' + candidate['candidate_id'], width='stretch', help='This item has no verified marketplace link.')
        return
    context = {'requirements_revision': goal['requirements_revision'], 'candidate_version': candidate['version'],
        'case_revision': (record or {}).get('revision'), 'listing_snapshot_sha256': (candidate.get('snapshot') or {}).get('sha256')}
    key = hashlib.sha256(json.dumps([goal['owner_id'],goal['goal_id'],candidate['candidate_id'],context],sort_keys=True).encode()).hexdigest()
    cache = st.session_state.setdefault('marketplace_handoffs', {})
    saved = cache.get(key)
    public_api = os.getenv('GOALS_PUBLIC_API_URL', os.getenv('API_URL', 'http://127.0.0.1:8000')).rstrip('/')
    if st.session_state.get('goal_open_listing') and prefix != 'detail_':
        if saved and saved['expires_at'] > time.time():
            path = saved['redirect_path'].replace('?token=', '#token=', 1) if os.getenv('IBB_GOAL_REDIRECT_FRAGMENT') == '1' else saved['redirect_path']
            st.link_button('View on eBay', public_api + path, width='stretch', key=prefix + 'ebay_' + candidate['candidate_id'])
        return
    if not saved or saved['expires_at'] < time.time() + 20:
        try:
            saved = call('POST', '/v1/goals/' + goal['goal_id'] + '/candidates/' + candidate['candidate_id'] + '/handoff', context)
        except (httpx.HTTPStatusError, httpx.TimeoutException) as error:
            # A temporary link failure must not interrupt the rest of the shortlist.
            if isinstance(error, httpx.HTTPStatusError) and error.response.status_code not in (409, 500, 502, 503, 504):
                raise
            st.button('Updating listing link…', disabled=True, key=prefix + 'updating_link_' + candidate['candidate_id'], width='stretch', help='The link is temporarily unavailable. You can still review the listing here.')
            return
        cache[key] = saved
    path = saved['redirect_path'].replace('?token=', '#token=', 1) if os.getenv('IBB_GOAL_REDIRECT_FRAGMENT') == '1' else saved['redirect_path']
    st.link_button('View on eBay', public_api + path, type='secondary', width='stretch',
        key=prefix + 'ebay_' + candidate['candidate_id'], help='Opens this specific listing and variant. A visit is recorded; it does not confirm a purchase.')


def candidate_card(goal, candidate, record):
    card = presentation(goal, candidate, record)
    with st.container(key='candidate_card_' + candidate['candidate_id'], border=False, height=700):
        st.checkbox('Compare',key='compare_'+goal['goal_id']+'_'+str(goal['requirements_revision'])+'_'+candidate['candidate_id'],help=candidate['title'])
        goal_design.summary(candidate, card)
        active=candidate.get('active_step') or candidate.get('queued_step')
        has_result=bool(candidate.get('case_id'))
        label='Review investigation' if has_result else 'View listing checks' if candidate.get('snapshot') else 'Investigate this item'
        if candidate.get('near_match_options'):label='Review near match'
        can_investigate=st.session_state.get('goal_investigation_enabled',False)
        disabled=bool(active) and not candidate.get('snapshot')
        if has_result or candidate.get('snapshot') or not can_investigate:
            st.button(label,key='investigate_'+candidate['candidate_id'],type='primary',width='stretch',disabled=disabled,
                on_click=goal_refresh.select_listing,args=(goal['goal_id'],candidate['candidate_id']))
        elif st.button(label,key='investigate_'+candidate['candidate_id'],type='primary',width='stretch',disabled=disabled):
            review_feedback(goal,candidate,'deeper')
            st.session_state['goal_notice']=(goal['goal_id'],'This item is queued for investigation.')
            st.rerun()
        marketplace_handoff(goal, candidate, record)
        detail, reject = st.columns([1.35, 1])
        detail.button('Listing details', key='details_' + candidate['candidate_id'], width='stretch',
            on_click=goal_refresh.select_listing,args=(goal['goal_id'],candidate['candidate_id'],'listing'))
        if goal['lifecycle'] == 'OPEN':
            if reject.button('Undo rejection' if (candidate.get('user_feedback') or {}).get('decision') == 'reject' else 'Reject',
                    key='reject_' + candidate['candidate_id'], width='stretch'):
                if (candidate.get('user_feedback') or {}).get('decision') == 'reject':
                    review_feedback(goal, candidate, 'restore')
                    st.session_state['goal_notice'] = (goal['goal_id'], 'Rejection undone. Any purchase-wide preferences still apply.')
                    st.rerun()
                else:
                    reject_option(goal, candidate)


@st.dialog('Review this listing', width='large', on_dismiss=goal_refresh.close_listing)
@guarded
def candidate_details(goal, candidate, record,focus='findings'):
    identity = goal['goal_id']
    st.subheader(candidate['title'])
    refresh = st.button('Refresh findings', key='refresh_findings_' + candidate['candidate_id'])
    if refresh:
        goal = call('GET','/v1/goals/' + identity)
        goal_refresh.remember(goal)
        candidate = next(c for c in goal['candidates'] if c['candidate_id'] == candidate['candidate_id'])
    cache_key = (st.session_state.get('goal_owner'), identity, candidate['candidate_id'], goal['requirements_revision'])
    saved = st.session_state.get('goal_listing_cache')
    if refresh or not saved or saved['key'] != cache_key:
        with st.spinner('Loading saved findings…'):
            data = call('GET','/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'])
        saved = {'key': cache_key, 'data': data}
        st.session_state['goal_listing_cache'] = saved
    candidate = {**candidate, **saved['data']['candidate']}
    record = saved['data']['investigation'] or {}
    card = presentation(goal, candidate, record)
    recommended, snapshot = card['recommended'], candidate.get('snapshot')
    st.text(card['price'] + ' · ' + card['price_note'])
    for exception in candidate.get('accepted_exceptions',[]):
        st.warning('You accepted '+display_label(exception['attribute'])+' '+exception['accepted_condition']+exception['unit']+' for this item only. Your search still requires '+exception['original_condition']+exception['unit']+'.')
        if st.button('Undo this exception',key='revoke_exception_'+candidate['candidate_id']+'_'+exception['requirement_id'],disabled=goal['lifecycle']!='OPEN'):
            call('POST','/v1/goals/'+identity+'/candidates/'+candidate['candidate_id']+'/exceptions',{
                'event_id':uuid4().hex,'expected_revision':goal['revision'],'candidate_version':candidate['version'],
                'action':'revoke','requirement_id':exception['requirement_id'],'confirmed':True})
            st.rerun()
    for option in candidate.get('near_match_options',[]):
        name=display_label(option['attribute'])
        st.info('Near match: listed '+name+' '+format(option['disclosed_value'],'g')+option['unit']+'; your condition is '+option['original_condition']+'. Price and seller terms still need comparison; this is not a value recommendation.')
        confirmed=st.checkbox('For this item only, I accept '+name+' '+option['accepted_condition']+option['unit'],key='confirm_exception_'+candidate['candidate_id']+'_'+option['proposal_id'])
        st.caption('Investigation still needs the required unit evidence and a check of disclosed wear or scratches. Unclear photos require follow-up; accepting this difference is not purchase approval.')
        if st.button('Accept for this item and investigate',key='accept_exception_'+candidate['candidate_id']+'_'+option['proposal_id'],disabled=not confirmed):
            call('POST','/v1/goals/'+identity+'/candidates/'+candidate['candidate_id']+'/exceptions',{
                'event_id':uuid4().hex,'expected_revision':goal['revision'],'candidate_version':candidate['version'],
                'action':'accept','requirement_id':option['requirement_id'],'proposal_id':option['proposal_id'],'confirmed':True})
            st.rerun()
    if not st.session_state.get('goal_investigation_enabled',False):
        st.warning('Automatic investigation is unavailable. You can review the listing and record seller evidence here; no analysis has been run.')
    if goal.get('demo_scenario'):
        st.info('Demo only: unit evidence is simulated. Do not use it to decide a real purchase.')
    for risk in card['risks']:
        st.warning(risk['label'])
    if card['reason']:
        st.warning(card['reason'])
    from inspectbeforebuy_app.goal_board import evidence_rows
    rows = evidence_rows(goal,candidate,record)
    if rows:
        st.dataframe([{k:r[k] for k in ('Check','Found','Status','Source')} for r in rows], hide_index=True, width='stretch')
    if candidate.get('active_step') or candidate.get('queued_step'):
        st.info('Investigation is running in the background. Close this panel to see the latest progress and findings.')
    elif candidate.get('snapshot'):
        st.caption('Listing details were read automatically. Stated specifications are shown above; missing device-condition evidence still needs the seller. A listing check is not a purchase approval.')
    marketplace_handoff(goal, candidate, record, prefix='detail_')
    if goal['lifecycle'] == 'OPEN' and not card['rejected'] and not recommended and not candidate.get('case_id') and not candidate.get('near_match_options'):
        if st.button('Investigate this item', key='deeper_' + candidate['candidate_id'],disabled=not st.session_state.get('goal_investigation_enabled',False)):
            review_feedback(goal, candidate, 'deeper')
            st.session_state['goal_notice'] = (identity, 'This candidate was prioritized within the current investigation allowance.')
            st.rerun()
    if (candidate.get('user_feedback') or {}).get('reason_filtered'):
        st.caption('Only this item was rejected. The unclear reason did not create a preference.')
    with st.expander('Listing source and full evidence',expanded=focus=='listing'):
        item=(snapshot or {}).get('item',{})
        st.caption('Seller: ' + item.get('seller','unconfirmed'))
        origin=(snapshot or {}).get('origin') or {}
        captured=origin.get('fetched_at') or (snapshot or {}).get('fetched_at')
        if captured:
            date=datetime.fromisoformat(captured.replace('Z','+00:00')).astimezone(ZoneInfo(st.context.timezone or 'America/New_York'))
            st.caption('Listing captured ' + date.strftime('%b %d, %I:%M %p %Z'))
        if origin:
            st.caption('Historical listing replay. The demo replay time does not establish current price or availability.')
        if card['findings']:
            st.dataframe([{'Requirement':f['attribute'],'State':f['status'],'Evidence':', '.join(f['source_ids']) or 'Still needed'} for f in card['findings']],hide_index=True,width='stretch')
        else:
            st.caption('This listing has not completed unit-specific checks. Advertising is not independent device verification.')
        terms={word.lower() for req in (goal.get('intent') or {}).get('requirements', goal.get('requirements', [])) for word in req['attribute'].split('_') if len(word) > 2}
        excerpts=[line for line in item.get('description','').splitlines() if any(term in line.lower() for term in terms)]
        for quote in excerpts[:5]:
            st.text(quote[:500])
        st.caption('Source snapshot: ' + str((snapshot or {}).get('sha256','not captured'))[:20])
        if record.get('evidence'):
            with st.expander('Recorded unit evidence and originals'):
                show_evidence(goal,candidate,record['evidence'])
        with st.expander('Original seller description'):
            st.text(item.get('description','No description captured.'))
    has_budget=any(r['attribute']=='total_price_usd' for r in [*(goal.get('intent') or {}).get('requirements',goal.get('requirements',[])),*goal.get('search_conditions',[])])
    if has_budget and goal['budget_scope'] == 'all_in' and goal['lifecycle'] == 'OPEN':
        with st.expander('Confirm the checkout total'):
            st.caption('Check the total for this exact listing and delivery address outside this app. This records a price confirmation; it does not place an order.')
            with st.form('checkout_total_' + candidate['candidate_id']):
                total = st.text_input('Checkout total in USD', placeholder='173.49')
                negotiated = (candidate.get('negotiation_summary') or {}).get('scope_current') and (candidate.get('negotiation') or {}).get('status') in ('AGREED', 'PRICE_ACCEPTABLE', 'FIRM_PRICE') and (candidate.get('negotiation') or {}).get('quoted_item_minor') is not None
                item_total = st.text_input('Item price shown at checkout in USD', placeholder='145.00') if negotiated else None
                confirmed = st.checkbox('I checked this exact listing and delivery address; the total includes the item, shipping and tax')
                save_total = st.form_submit_button('Save total and reassess', disabled=not bool(snapshot))
            if save_total:
                import re
                if not confirmed or not re.fullmatch(r'\d+(?:\.\d{1,2})?', total.strip()) or negotiated and not re.fullmatch(r'\d+(?:\.\d{1,2})?', (item_total or '').strip()):
                    st.warning('Confirm the complete checkout total in USD with at most two decimal places.')
                else:
                    call('POST', '/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/checkout-total', {
                        'event_id': uuid4().hex, 'expected_revision': goal['revision'], 'total_minor': int(Decimal(total.strip()) * 100),
                        'item_minor': int(Decimal(item_total.strip()) * 100) if item_total else None,
                        'includes_item_shipping_and_tax': True})
                    st.rerun()
        if candidate.get('checkout_total'):
            st.caption('Your confirmed checkout total: USD ' + format(Decimal(candidate['checkout_total']['amount_minor']) / 100, ',.2f') + ' including shipping and tax.')
            if not candidate.get('checkout_current'):
                st.warning('This checkout confirmation needs renewing for the current listing and delivery location.')
    if candidate.get('source_mode') != 'captured_marketplace' and goal['lifecycle'] == 'OPEN' and st.button('Refresh listing facts', key='refresh_' + candidate['candidate_id'], disabled=goal['detail_count'] >= 40):
        act(goal, 'refresh_candidate', candidate['candidate_id'])
    from inspectbeforebuy_app.negotiation_view import render as render_negotiation
    render_negotiation(goal, candidate)
    with st.expander('Questions and evidence', expanded=not recommended):
        if candidate.get('case_id'):
            investigation = record
            review = (investigation.get('result') or {}).get('review') or {}
            if review.get('decision') == 'REVISE':
                st.warning('The independent review requested changes. This candidate is not approved.')
                with st.expander('What the review needs'):
                    st.write(review['reason'])
                    for issue in review['issues']:
                        st.write(issue['required_fix'])
            missing=[check for check in investigation['checks'].values() if check.get('requirement_status')!='MET']
            needed=[check['attribute'] for check in missing] if investigation['checks'] else [r['attribute'] for r in (goal.get('intent') or {}).get('requirements',goal['requirements'])]
            st.caption('Still needed: '+', '.join(display_label(attribute) for attribute in needed) if needed else 'Required checks have reviewed evidence. You can add new facts or corrections below.')
            if investigation.get('last_error'):
                from inspectbeforebuy_app.goal_board import analysis_error_message
                st.warning(analysis_error_message(investigation['last_error']))
                with st.expander('Analysis diagnostic'):
                    st.code(investigation['last_error'],language=None)
            if (candidate.get('user_feedback') or {}).get('decision')=='reject':
                st.caption('Previous investigation retained. Undo rejection before continuing.')
            elif card['rejected']:
                st.caption('Recorded evidence fails a condition. Add new evidence to correct a fact, or edit your purchase conditions.')
            for task in ([] if card['rejected'] else investigation['pending_tasks']):
                if task.get('message_ready') is False:
                    st.warning('This saved question needs to be rewritten into a seller-ready message.')
                    if goal['lifecycle'] == 'OPEN' and st.button('Rebuild seller question', key='rebuild_message_' + task['task_id'],
                            disabled=bool(candidate.get('active_step') or candidate.get('queued_step'))):
                        act(goal, 'continue_candidate', candidate['candidate_id'])
                    continue
                st.code(task['text'],language=None,wrap_lines=True)
                if task['kind'] == 'seller_contact':
                    st.caption('Unsent draft. Copy it to the seller, or explicitly authorize this exact message when your account is connected.')
                    if st.session_state.get('goal_seller_send_enabled') and goal['lifecycle'] == 'OPEN' and not card['rejected']:
                        confirmed = st.checkbox('Send this exact question to this listing’s seller', key='approve_message_' + task['task_id'])
                        if st.button('Send approved question', disabled=not confirmed, key='send_message_' + task['task_id']):
                            call('POST', '/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/messages', {
                                'event_id': uuid4().hex, 'expected_revision': goal['revision'], 'task_id': task['task_id'], 'text': task['text'], 'confirmed': True})
                            st.rerun()
            if goal['lifecycle'] == 'OPEN' and candidate['status'] in ('NEEDS_REVIEW', 'RESPONSE_INCOMPLETE', 'MODEL_UNAVAILABLE', 'BUDGET_EXHAUSTED','ANALYSIS_FAILED'):
                st.caption('The saved investigation can continue within its remaining allowance. Unknown prior provider outcomes require reconciliation first.')
                if st.button('Continue saved investigation', key='continue_case_' + candidate['candidate_id']):
                    act(goal, 'continue_candidate', candidate['candidate_id'])
            if st.session_state.get('goal_seller_send_enabled'):
                with st.expander('Seller conversation'):
                    if st.button('Verify buyer account for this listing', key='verify_account_' + candidate['candidate_id']):
                        call('POST', '/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/verify-account', {})
                        st.rerun()
                    status = call('GET', '/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/messages')
                    for outgoing in status['outgoing']:
                        st.write(outgoing['status'].replace('_', ' ').capitalize(), '·', outgoing['text'])
                    for incoming in status['incoming']:
                        st.write('Seller reply:', incoming['reply']['messageBody'])
                        if incoming['status'] == 'REVIEW_REQUIRED':
                            st.caption('The goal changed since this question. Review and transfer relevant evidence manually.')
            if goal.get('category') == 'phone':
                with st.expander('Inspect a phone screen photo'):
                    image_data, _, upload_error = photo_upload('Photo of the offered unit', 'goal_photo_' + candidate['candidate_id'])
                    st.caption(PHOTO_UPLOAD_HINT)
                    # Replace every slot on dialog reruns, including when a photo is removed.
                    action = st.empty()
                    finding = st.empty()
                    note = st.empty()
                    if upload_error:
                        action.warning(upload_error)
                    elif image_data and action.button('Check screen photo', key='goal_inspect_' + candidate['candidate_id']):
                        prediction = call('POST', '/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/inspect-photo',
                            {'data_base64': image_data, 'view_type': 'front_screen'})
                        finding.markdown('Model finding: ' + str(prediction.get('finding', 'unavailable')))
                        note.caption('Provisional image signal. Review the image and record your observation; this does not verify the whole device or its identity.')
            if goal['lifecycle'] == 'OPEN':
                evidence(goal, candidate, investigation)
        elif goal['lifecycle']=='OPEN':
            evidence(goal,candidate,{})
    if recommended:
        with st.expander('Optional purchase history'):
            st.caption('You can buy on eBay without returning here. Recording an outcome is optional.')
            checked=st.checkbox('I bought this item on eBay',key='record_purchase_' + candidate['candidate_id'])
            if st.button('Save purchase outcome',disabled=not checked,key='buy_' + candidate['candidate_id']):
                act(goal,'purchased',candidate['candidate_id'])

def activity(goal):
    cursor_key='navigation_before_' + goal['goal_id']
    cursor=st.session_state.get(cursor_key)
    history=call('GET','/v1/goals/' + goal['goal_id'] + '/navigation' + ('?before=' + cursor if cursor else ''))
    st.caption(str(history['opened_links']) + ' listing links opened. Visits do not confirm purchases.')
    titles={c['candidate_id']:c['title'] for c in goal['candidates']}
    names={'LINK_PREPARED':'Listing link prepared','OUTBOUND_CLICK':'Opened marketplace link','OUTBOUND_REPEAT':'Opened the link again','LINK_EXPIRED':'Listing link expired','LINK_TARGET_CHANGED':'Listing identity changed'}
    visits=[event for event in history['events'] if event['kind'] != 'LINK_PREPARED']
    if not history['opened_links']:
        st.info('Open a listing to start your marketplace activity history.')
    for event in visits:
        st.write(names.get(event['kind'],event['kind'].replace('_',' ').capitalize()))
        at=datetime.fromisoformat(event['at']).astimezone(ZoneInfo(st.context.timezone or 'America/New_York'))
        st.caption(titles.get(event['candidate_id'],'Saved listing') + ' · ' + at.strftime('%b %d, %I:%M %p %Z'))
        if event.get('decision_changed_since_preparation'):
            st.caption('The listing or investigation changed after this link was prepared.')
        if event['kind'] in ('OUTBOUND_CLICK','OUTBOUND_REPEAT'):
            with st.expander('Decision and evidence at this visit'):
                receipt=call('GET','/v1/goals/' + goal['goal_id'] + '/handoffs/' + event['handoff_id'])
                st.json(receipt['context'])
    with st.expander('Link preparation records'):
        st.caption('Preparing a link is not a visit. These records preserve the displayed listing and evidence context.')
        for event in history['events']:
            if event['kind'] == 'LINK_PREPARED':
                st.caption(titles.get(event['candidate_id'],'Saved listing') + ' · ' + event['at'])
    if cursor and st.button('Latest activity',key='latest_' + goal['goal_id']):
        st.session_state.pop(cursor_key,None)
        st.rerun()
    if history.get('next_cursor') and st.button('Earlier activity',key='earlier_' + goal['goal_id']):
        st.session_state[cursor_key]=history['next_cursor']
        st.rerun()
    st.download_button('Download these activity records',json.dumps(history,ensure_ascii=False,indent=2),file_name='marketplace-activity.json',mime='application/json')

@guarded
def workspace(identity):
    goal = goal_refresh.load(identity)
    selected_listing = st.session_state.get('goal_open_listing')
    if selected_listing:
        candidate = next((c for c in goal['candidates'] if c['candidate_id'] == selected_listing['candidate_id']), None)
        if selected_listing['goal_id'] == identity and candidate:
            candidate_details(goal, candidate, None, focus=selected_listing['focus'])
        else:
            goal_refresh.close_listing()
    goal_design.header(goal)
    if goal.get('model_guidance'):
        with st.expander('Reference guidance'):
            st.caption('General reference material; review the offered unit separately.')
            for source in goal['model_guidance']:
                st.markdown('[' + source.get('title', 'Reference') + '](' + source['url'] + ')')
    elif goal.get('catalog_receipt', {}).get('error_type'):
        st.warning('Reference guidance is temporarily unavailable. Saved listings and evidence are retained.')
    for warning in goal.get('condition_warnings',[]):
        st.warning(warning)
    has_budget=any(r['attribute']=='total_price_usd' for r in (goal.get('intent') or {}).get('requirements',goal.get('requirements',[])))
    if goal['lifecycle']=='OPEN':
        if not has_budget:
            st.caption('No budget set · explore prices first, then add a limit when you are ready.')
        if st.session_state.get('goal_condition_schema'):
            edit,manage=st.columns([1,2])
            if edit.button('Edit conditions',key='edit_conditions_'+identity,type='primary'):
                edit_conditions(goal)
            with manage.popover('Tracking & history'):
                st.caption('Tracking this purchase')
                if st.button('Pause tracking',key='pause_header_'+identity):
                    act(goal,'pause')
                if st.button('Remove purchase',key='archive_header_'+identity):
                    archive_purchase(goal)
        elif st.button('Edit budget' if has_budget else 'Add budget (optional)',key='edit_budget_' + identity):
            edit_budget(goal)
    elif goal['lifecycle']=='PAUSED':
        if st.button('Edit conditions',key='edit_paused_'+identity):
            edit_conditions(goal)
        if st.button('Resume tracking',key='resume_header_'+identity,type='primary'):
            act(goal,'resume')
        if st.button('Remove purchase',key='archive_paused_'+identity):
            archive_purchase(goal)
    notice=st.session_state.get('goal_notice')
    if notice and notice[0] == identity:
        st.toast(notice[1])
        st.session_state.pop('goal_notice',None)
    if goal.get('demo_scenario'):
        st.caption('DEMO · simulated unit evidence, for walkthrough only')
    elif goal.get('is_simulated'):
        st.caption('Preview mode · investigation uses simulated models')
    if has_budget and goal['budget_scope'] == 'all_in':
        st.info('The budget includes tax. A tax-exclusive listing price alone cannot establish this total.')
    if goal.get('last_error') and goal['last_error'] not in ('investigation_model_not_enabled','goal_investigation_budget_exhausted'):
        st.warning('This search needs attention. Your saved options and evidence are retained.')
    progress = goal.get('progress')
    if progress:
        state = 'running' if progress['busy'] or progress['stage'] == 'RATE_LIMITED' else 'error' if progress['stage'] == 'PAUSED' else 'complete'
        status=st.status(progress['message'],state=state,expanded=False)
        status.caption(str(progress['discovered']) + ' candidates · ' + str(progress.get('listings_checked',progress['details_loaded'])) + ' listings checked · ' + str(progress['reviewed']) + ' agent investigations updated')
        status.caption('This page updates automatically every 5 seconds.')
        if goal.get('search_query'):
            status.caption('Search phrase: ' + goal['search_query'])
    if goal['lifecycle'] == 'PURCHASED':
        selected = next((c for c in goal['candidates'] if c['candidate_id'] == goal.get('selected_candidate_id')), {})
        st.success('Recorded external purchase: ' + selected.get('title', 'selected candidate'))
    saved_summary = goal.get('final_summary') or goal.get('deadline_summary')
    if saved_summary:
        with st.expander('Saved decision summary', expanded=goal['lifecycle'] == 'EXPIRED'):
            st.caption('Saved at ' + saved_summary['at'] + '. Current listing availability still needs checking.')
            st.write(str(len(saved_summary['recommendations'])) + ' reviewed options; ' + str(len(saved_summary['alternatives'])) + ' alternatives with unresolved checks')
            for gap in saved_summary['missing_evidence']:
                candidate = next((c for c in goal['candidates'] if c['candidate_id'] == gap['candidate_id']), {})
                st.write(candidate.get('title', 'Candidate'), '·', gap.get('reason') or gap['status'].replace('_', ' ').lower())
            for tradeoff in saved_summary['tradeoffs']:
                st.caption(tradeoff)
    if (goal.get('plan') or {}).get('clarifications'):
        for question in goal['plan']['clarifications']:
            st.info(question)
    st.markdown('<div class="buy-section-title">Your shortlist</div><div class="buy-section-note">Compare price, evidence and trade-offs. Open details before deciding.</div>',unsafe_allow_html=True)
    order_key = 'goal_card_order_' + identity
    ordered, st.session_state[order_key] = goal_refresh.stable_order(goal, st.session_state.get(order_key, []))
    compare_prefix='compare_'+identity+'_'+str(goal['requirements_revision'])+'_'
    selected_ids=[c['candidate_id'] for c in ordered if st.session_state.get(compare_prefix+c['candidate_id'])]
    left,right=st.columns([3,1])
    left.caption('Select 2–4 items to compare their findings · '+str(len(selected_ids))+' selected')
    comparing = right.button('Compare ('+str(len(selected_ids))+')',key='compare_open_'+identity,disabled=not 2<=len(selected_ids)<=4)
    if comparing:
        compare_items(goal,selected_ids)
    if len(selected_ids)>4:
        st.warning('Compare up to four items. Uncheck an item to continue.')
    names=['Candidates','Meets conditions','Ruled out','Activity']
    cards=[presentation(goal,candidate) for candidate in ordered]
    counts=[sum(not card['rejected'] and not card['recommended'] for card in cards),sum(card['recommended'] for card in cards),sum(card['rejected'] for card in cards)]
    st.caption(str(counts[1]) + ' meet your conditions · ' + str(counts[0]) + ' candidates · ' + str(counts[2]) + ' ruled out')
    if counts[0] and not counts[1]:
        st.info('Listing checks run automatically; agent investigations update each item below. Open the findings for stated specifications, missing evidence and seller questions. Missing evidence does not mean the item failed.')
    elif counts[1]:
        st.success(str(counts[1])+' options have enough reviewed evidence. Open Meets conditions to compare them and visit eBay.')
    initial=st.session_state.setdefault('candidate_initial_tab_' + identity,'Meets conditions' if goal['recommendations'] else 'Candidates')
    if initial not in names:
        initial='Candidates'
    groups=st.tabs(names,key='candidate_view_' + identity,default=initial)
    for index,name in enumerate(names):
        with groups[index]:
            if name=='Activity':
                if not st.session_state.get('goal_open_listing'):
                    activity(goal)
                continue
            selected=[]
            for candidate in ordered:
                card=presentation(goal,candidate)
                if name=='Candidates' and not card['rejected'] and not card['recommended'] or name=='Meets conditions' and card['recommended'] or name=='Ruled out' and card['rejected']:
                    selected.append(candidate)
            if not selected:
                st.info(('No item meets your conditions. See Ruled out for reasons, or use Edit conditions to change your requirements.' if counts[2] and not counts[0] else
                    'No item has enough evidence to recommend yet. Open an investigation to see the missing checks and seller questions.') if name=='Meets conditions' else
                    'Matching listings will appear here as soon as eBay responds.' if name=='Candidates' and progress and progress['busy'] else
                    'No listings found. Use Edit conditions above to change the product or search.' if name=='Candidates' and progress and progress['stage']=='NO_RESULTS' else 'No options in this group yet.')
            page_key='visible_items_'+identity+'_'+str(goal['requirements_revision'])+'_'+name
            visible=st.session_state.get(page_key,6)
            if len(selected)>6:
                st.caption('Showing '+str(min(visible,len(selected)))+' of '+str(len(selected))+' items in this group')
            for position,candidate in enumerate(selected[:visible]):
                if position % 2 == 0:
                    columns=st.columns(2,gap='medium')
                record=candidate.get('investigation_summary')
                with columns[position % 2]:
                    candidate_card(goal,candidate,record)
            if visible<len(selected) and st.button('Show more items',key=page_key+'_more'):
                st.session_state[page_key]=visible+6
                st.rerun()
    uncertain=[c for c in goal['candidates'] if c.get('display_group')=='configuration']
    if uncertain:
        with st.expander('Configuration needs confirmation ('+str(len(uncertain))+')'):
            st.caption('These listings may contain a matching variant. They are separate from confirmed matching candidates.')
            for candidate in uncertain:
                st.write(candidate['title'])
                st.caption(candidate['scope_match']['reason'])
                marketplace_handoff(goal,candidate,None,prefix='variant_')
                if st.button('Check listing configuration',key='configuration_'+candidate['candidate_id'],disabled=goal['detail_count']>=40):
                    act(goal,'refresh_candidate',candidate['candidate_id'])
            st.caption('Choose the exact configuration on eBay, then add that variant URL under Search settings → Add a specific listing.')
    with st.expander('Manage this search'):
        if goal['lifecycle'] == 'OPEN':
            a, b, c = st.columns(3)
            if a.button('Pause search', key='pause_' + identity): act(goal, 'pause')
            if b.button('Search again', key='search_' + identity, disabled=not bool(goal.get('plan'))): act(goal, 'search_again')
            if c.button('Stop search', key='cancel_' + identity): stop_search(goal)
            if st.button('Try a different search strategy', key='replan_' + identity, disabled=goal['phase'] == 'NEEDS_INPUT'):
                act(goal, 'replan')
        elif goal['lifecycle'] == 'PAUSED' and st.button('Resume search', key='resume_' + identity):
            act(goal, 'resume')
    if st.session_state.get('goal_experience_memory_enabled'):
        experience_panel(goal)
    with st.expander('What this purchase remembers'):
        for rule in goal.get('review_rules', []):
            st.caption('For this purchase: ' + rule['text'])
            if goal['lifecycle'] == 'OPEN' and st.button('Remove this preference', key='remove_rule_' + rule['reason_code']):
                review_feedback(goal, {'candidate_id': rule['source_candidate_id']}, 'forget_rule', reason_code=rule['reason_code'], scope='goal')
                st.rerun()
        for note in goal.get('review_notes', []):
            st.caption('Your feedback: ' + note['text'])
            if goal['lifecycle'] == 'OPEN' and st.button('Forget feedback for this item', key='forget_note_' + note['event_id']):
                review_feedback(goal, {'candidate_id': note['source_candidate_id']}, 'forget_rule', reason_code='custom', scope='goal')
                st.rerun()
        if st.button('Show current progress and questions', key='working_memory_' + identity):
            st.session_state['show_working_memory_' + identity] = True
        if st.session_state.get('show_working_memory_' + identity):
            memory = call('GET', '/v1/goals/' + identity + '/working-memory')
            st.write(memory['request'])
            st.caption('Saved for this purchase while it is in progress. Earlier outcomes remain history; current facts are checked again when needed.')
            for candidate in memory['candidates']:
                st.write(candidate['title_excerpt'] + ' · ' + candidate['state'].replace('_', ' ').lower())
                for blocker in candidate['blockers']:
                    st.caption(blocker['attribute'].replace('_', ' ') + ': ' + blocker['status'].lower())
                for question in candidate['questions']:
                    st.caption(question['status'].replace('_', ' ').lower() + ' · ' + question['text_excerpt'])
            if not memory['candidates']:
                st.caption('Your requirements and search progress are saved; no candidates have been discovered yet.')
    with st.expander('Search settings'):
        if goal.get('plan'):
            with st.expander('Search plan and saved preferences'):
                st.write(goal['plan'].get('rationale') or 'Search your confirmed phrase first, then review candidate evidence.')
                st.write('Model options:', ', '.join(goal['plan']['model_options']))
                st.write('Searches:', goal['plan']['queries'])
                for preference in goal.get('preference_snapshot', []):
                    st.write('Saved preference:', preference['text'])
        if goal['lifecycle'] == 'OPEN':
            with st.expander('How to compare qualified options'):
                choices = {'Lower total price': {'attribute': 'total_price_usd', 'direction': 'lower'},
                    'More storage': {'attribute': 'storage_gb', 'direction': 'higher'},
                    'Higher battery health': {'attribute': 'battery_health_pct', 'direction': 'higher'}}
                if goal['category'] == 'camera':
                    choices['Lower shutter count, when applicable'] = {'attribute': 'shutter_count', 'direction': 'lower'}
                relevant={'total_price_usd'} | {r['attribute'] for r in (goal.get('intent') or {}).get('requirements',goal.get('requirements',[]))}
                choices={name:value for name,value in choices.items() if value['attribute'] in relevant}
                defaults = [name for rule in goal.get('value_priorities', []) for name, value in choices.items() if rule == value]
                with st.form('goal_value_priorities_' + identity):
                    selected_priorities = st.multiselect('Priorities, most important first', list(choices), default=defaults)
                    st.caption('These guide comparison and investigation. Device facts need current unit evidence; unknown values stay unconfirmed.')
                    save_priorities = st.form_submit_button('Apply comparison priorities')
                if save_priorities:
                    call('PUT', '/v1/goals/' + identity + '/value-priorities', {'event_id': uuid4().hex,
                        'expected_revision': goal['revision'], 'priorities': [choices[name] for name in selected_priorities], 'confirmed': True})
                    st.rerun()
            st.caption('Use Edit conditions below the purchase title to change this search without creating another purchase.')
            with st.expander('Add a specific listing'):
                with st.form('add_goal_listing_' + identity):
                    url = st.text_input('eBay listing URL')
                    add = st.form_submit_button('Add candidate')
                if add:
                    call('POST', '/v1/goals/' + identity + '/candidates', {'event_id': uuid4().hex, 'expected_revision': goal['revision'], 'url': url})
                    st.rerun()
    with st.expander('Saved execution details'):
        st.caption(str(goal['model_requests_remaining']) + ' internal analysis requests remaining')
        st.json(goal.get('allowances', {}))
        if st.button('Load trace', key='trace_' + identity):
            st.session_state['goal_trace_' + identity] = call('GET', '/v1/goals/' + identity + '/trace')
        if 'goal_trace_' + identity in st.session_state:
            st.json(st.session_state['goal_trace_' + identity])
    # A background board rerun would close the dialog. Dismissal restores polling.
    if not comparing:
        goal_refresh.poll(identity)


def sign_in():
    st.markdown('''<style>
        [data-testid="stSidebar"], [data-testid="stExpandSidebarButton"] {display:none!important}
        .block-container {width:100%!important;max-width:30rem!important;margin:auto!important;
            padding:clamp(3.5rem,12vh,8rem) 1.25rem 2rem!important;box-sizing:border-box}
        .st-key-welcome input {font-size:16px!important}
        .st-key-welcome [data-testid="stForm"] {padding:0;border:0}
        .st-key-welcome button[kind="primaryFormSubmit"] {background:#206349;border:0;min-height:3rem}
        .ibb-welcome {color:var(--buy-ink,#163e32);font-size:2rem;font-weight:650;
            letter-spacing:-.06em;line-height:1.15;margin:0 0 .6rem}
        .ibb-welcome span {color:#408864}
    </style>''', unsafe_allow_html=True)
    with st.container(key='welcome'):
        st.markdown('<div class="ibb-welcome">Inspect<span>BeforeBuy</span></div>', unsafe_allow_html=True)
        st.write('Check a listing, compare offers and spot missing evidence before you buy.')
        if st.session_state.pop('login_error', False):
            st.error('That code didn’t work. Check the digits or ask the team for a new code.')
        with st.form('access_form', clear_on_submit=True):
            st.markdown('**Access code**')
            raw = st.text_input('Private access token', type='password', label_visibility='collapsed',
                                placeholder='8-digit code or private token', autocomplete='off')
            submit = st.form_submit_button('Continue', type='primary', width='stretch')
        st.caption('Visiting the showcase? Ask us for the 8-digit code. Your session is private to this device. Refreshing starts a new session.')
        if submit:
            token = raw.strip()
            if not token or not token.isascii() or not token.isprintable():
                st.error('Enter the code from the booth or paste your private token.')
                return
            digits = token.replace(' ', '').replace('-', '')
            if re.fullmatch('[0-9]{8}', digits):
                token = 'showcase:' + digits + ':' + uuid4().hex
                st.query_params.clear()
            st.session_state['goal_access_token'] = token
            st.rerun()


def sign_out():
    st.session_state.clear()
    st.query_params.clear()


@st.fragment
def showcase_examples(owner_scope):
    # The authenticated guest's real searches stay separate from these reusable fixtures.
    prices = {'iPhone 15 Pro': (629, 559, 499), 'iPhone 18': (949, 859, 779)}
    left, right = st.columns(2)
    model = left.radio('Saved search', list(prices), horizontal=True, key='goal_example_model_' + owner_scope)
    minimum = right.radio('Minimum battery health', [85, 90, 95], index=1, format_func=lambda n: f'{n}%',
                          horizontal=True, key='goal_example_min_' + owner_scope)
    st.subheader(f'{model} · 512 GB · Battery ≥ {minimum}%')
    st.caption('Interactive example · Simulated listings, prices and evidence. No seller is contacted.')
    proof = st.toggle('Add a current battery screenshot for phone B', key='goal_proof_' + model + owner_scope)
    amounts = prices[model]
    health = [94, 92 if proof else None, 86]
    choices = [(price, name) for name, price, value in zip('ABC', amounts, health)
               if value is not None and value >= minimum]
    if choices:
        price, name = min(choices)
        st.success(f'Best match · Phone {name} at USD {price} — lowest price with verified battery health ≥ {minimum}%.')
    else:
        st.warning('No verified match. Keep looking or lower the minimum battery health.')
    for column, name, amount, value in zip(st.columns(3), 'ABC', amounts, health):
        with column.container(border=True):
            st.markdown(f'**Phone {name}** · 512 GB')
            st.subheader(f'USD {amount}')
            if value is None:
                st.warning('Needs evidence')
                st.write('Seller claims 96%. The screenshot belongs to a different phone.')
                st.caption('Ask the seller for a current Battery Health screenshot from this exact phone.')
            else:
                if value >= minimum:
                    st.success(f'{value}% · Meets target')
                else:
                    st.error(f'{value}% · Below target')
                st.write('Battery Health screenshot matches this phone.')
                if name == 'B':
                    st.caption('The new screenshot replaces the unverified 96% claim.')
    if not proof and minimum == 90:
        st.info(f'Try adding the screenshot above. Phone B costs USD {amounts[0] - amounts[1]} less than A.')


@guarded
def page():
    st.session_state['goal_ui_ready'] = True
    via_iap = st.context.headers.get('X-Goog-Iap-Jwt-Assertion')
    token = st.session_state.get('goal_access_token', '')
    if not via_iap and not token:
        sign_in()
        return
    try:
        account = call('GET', '/v1/me')
    except httpx.HTTPStatusError as exc:
        if via_iap or exc.response.status_code != 401:
            raise
        sign_out()
        st.session_state['login_error'] = True
        st.rerun()
    if not via_iap:
        with st.sidebar:
            st.button('Sign out', key='desktop_logout', on_click=sign_out)
    st.markdown('''<style>
    @media(max-width:1100px){
      [data-testid="stSidebar"], [data-testid="stExpandSidebarButton"]{display:none!important}
      [data-testid="stMain"]{min-width:0;width:100%!important;margin:0!important}
      .block-container{width:100%!important;max-width:100%!important;padding:3.5rem 1rem 3rem!important;box-sizing:border-box}
      .block-container input,.block-container textarea,[role="dialog"] input{font-size:16px!important}
      [data-testid="stBaseButton-secondary"],[data-testid="stBaseButton-primary"],
      [data-testid="stFormSubmitButton"] button,summary,[role="tab"]{min-height:44px}
      [data-testid="stMain"] [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] [class*="st-key-candidate_card_"]){flex-wrap:wrap}
      [data-testid="stColumn"]:has([class*="st-key-candidate_card_"]){min-width:100%!important;width:100%!important;flex:1 1 100%!important}
      [data-baseweb="tab-list"]{flex-wrap:wrap;height:auto!important;gap:.25rem .6rem}
      [role="tab"]{white-space:normal;height:auto!important}
      [role="dialog"]{max-width:calc(100vw - 1.25rem)!important;max-height:90dvh}
      .buy-summary{height:auto;grid-template-rows:auto;grid-auto-rows:auto;gap:.65rem}
      .buy-summary .buy-product-title,.buy-summary .buy-attention{display:block;overflow:visible;overflow-wrap:anywhere}
      .buy-summary .buy-facts{grid-template-columns:repeat(2,minmax(0,1fr));overflow-wrap:anywhere}
      .buy-product-main{grid-template-columns:85px minmax(0,1fr);gap:12px}
      .buy-product-main img,.buy-product-main .buy-placeholder{width:85px;height:85px}
      .buy-price{white-space:normal;overflow-wrap:anywhere}
      .buy-title{font-size:1.55rem;overflow-wrap:anywhere}
    }
    @media(min-width:1101px){.st-key-mobile_logout{display:none}}
    </style>''', unsafe_allow_html=True)
    if not via_iap:
        with st.container(horizontal=True, vertical_alignment='center'):
            st.markdown('<div class="buy-brand" style="padding:0">Inspect<span>BeforeBuy</span></div>', unsafe_allow_html=True)
            st.button('Sign out', key='mobile_logout', on_click=sign_out)
    if account.get('local_demo'):
        st.info('Local demo · fixed iPhone 13 listings and planning responses. Photo analysis and reference retrieval run locally.')
    if st.session_state.get('goal_owner') not in (None, account['owner_id']):
        for key in list(st.session_state):
            if key != 'goal_access_token':
                del st.session_state[key]
        st.query_params.clear()
        st.session_state['goal_owner'] = account['owner_id']
        st.rerun()
    st.session_state['goal_owner'] = account['owner_id']
    owner_scope=str(account['owner_id'])
    draft_key='goal_request_draft_'+owner_scope
    st.session_state['goal_seller_send_enabled'] = account['seller_send_enabled']
    st.session_state['goal_experience_memory_enabled'] = account.get('experience_memory_enabled', False)
    st.session_state['goal_condition_schema']=account.get('condition_schema',{})
    if not via_iap and token.startswith('showcase:'):
        mode = st.radio('Workspace', ['Prepared examples', 'New live search'], horizontal=True,
                        label_visibility='collapsed', key='goal_mode_' + owner_scope)
        if mode == 'Prepared examples':
            showcase_examples(owner_scope)
            return
    st.session_state['goal_investigation_enabled']=account.get('investigation_enabled',account['goal_model'].get('configured',False))
    if account['seller_send_enabled']:
        with st.expander('Connect your own buyer account'):
            connection = call('GET', '/v1/account')
            st.write('Account:', connection.get('buyer') or connection['state'].replace('_', ' ').lower())
            if st.button('Start eBay authorization'):
                st.session_state['goal_oauth_url'] = call('POST', '/v1/account/connect', {})['url']
            if st.session_state.get('goal_oauth_url'):
                st.link_button('Authorize on eBay', st.session_state['goal_oauth_url'])
            with st.form('owner_oauth_callback_'+owner_scope):
                code = st.text_input('Authorization code', type='password',key='oauth_code_'+owner_scope)
                state = st.text_input('Returned authorization state', type='password',key='oauth_state_'+owner_scope)
                complete = st.form_submit_button('Finish account connection')
            if complete:
                call('POST', '/v1/account/callback', {'code': code, 'state': state})
                st.session_state.pop('goal_oauth_url', None)
                st.rerun()
    with st.sidebar:
        st.caption('Private purchase workspace')
    if account['goal_model'].get('provider') == 'offline':
        st.caption('Live eBay search is available. Automated investigation is paused until analysis is enabled.' if account.get('discovery_first') and account.get('marketplace_configured') else
            'Analysis is offline. Goals are saved, but automatic investigation needs a configured model.')
    demo_url=os.getenv('IBB_GOALS_DEMO_URL')
    if demo_url:
        with st.sidebar:
            st.link_button('Try the full interactive demo',demo_url,width='stretch')
    archived = []
    sidebar_cache = st.session_state.get('goal_sidebar_cache')
    if st.session_state.get('goal_open_listing') and sidebar_cache and sidebar_cache['owner'] == account['owner_id']:
        goals = sidebar_cache['goals']
    else:
        if account.get('structured_conditions'):
            rows = call('GET', '/v1/goals?include_archived=true&summary_only=true')
            goals = [g for g in rows if not g.get('archived')]
            archived = [g for g in rows if g.get('archived')]
        else:
            goals = call('GET', '/v1/goals')
        st.session_state['goal_sidebar_cache'] = {'owner': account['owner_id'], 'goals': goals}
    if not st.query_params.get('goal_id') and len(goals) == 1:
        st.query_params['goal_id'] = goals[0]['goal_id']
    with st.container(key='purchase_request_' + ('active' if st.query_params.get('goal_id') else 'new')):
        with st.expander('Give a purchase instruction', expanded=not bool(st.query_params.get('goal_id'))):
            if not account['transcription_enabled']:
                with st.expander('Voice input (optional)'):
                    st.audio_input('Describe your purchase by voice',disabled=True,key='disabled_voice_'+owner_scope)
                    st.caption('Voice transcription is not enabled for this trial. You can type the same request below.')
            if account['transcription_enabled']:
                language = st.selectbox('Recording language', ['en-US', 'cmn-Hans-CN'], format_func=lambda v: 'English' if v == 'en-US' else '普通话',key='voice_language_'+owner_scope)
                recording = st.audio_input('Speak your purchase request', sample_rate=16000,key='voice_input_'+owner_scope)
                if recording and st.button('Transcribe recording',key='transcribe_'+owner_scope):
                    transcript = call('POST', '/v1/transcribe', {'event_id': uuid4().hex, 'audio_base64': base64.b64encode(recording.getvalue()).decode(), 'language': language})
                    st.session_state[draft_key] = transcript['text']
                    st.session_state['goal_from_transcript'] = True
            with st.container():
                choices = {'new': 'New purchase', **{g['goal_id']: (g.get('title') or g['request'][:70]) for g in goals if g['lifecycle'] == 'OPEN'}}
                selected = 'new' if account.get('structured_conditions') else st.selectbox('Apply instruction to', list(choices), format_func=choices.get,key='apply_to_'+owner_scope)
                if account.get('structured_conditions') and st.query_params.get('goal_id'):
                    st.caption('To update this purchase, use Edit conditions below.')
                request = st.text_area('What do you want to buy, and what matters?', key=draft_key, placeholder='A Sony A7C II for travel. I want to understand the options and prices first.')
                # Keep the button mounted when leaving the text area triggers a rerun.
                start_slot = st.container()
                feedback = st.empty()
                selected_goal=next((g for g in goals if g['goal_id']==selected),None)
                search_query = None
                choose_model=st.checkbox('Help me choose a model',key='choose_model_'+owner_scope+'_'+selected) if account.get('discovery_first') else False
                if choose_model:
                    st.caption('Describe your use and preferences. The agent will select models and search terms before looking for listings.')
                if account.get('discovery_first') and not choose_model:
                    search_query = st.text_input('eBay search phrase',value=(selected_goal or {}).get('search_query') or suggest_query(request),
                        key='search_phrase_' + owner_scope + '_' + selected + '_' + str(hash(request)),
                        max_chars=300,help='Product name or keywords only. Your budget and other requirements are checked after listings arrive. Edit this if the suggested phrase misses what you want.')
                    if not account.get('marketplace_configured'):
                        st.warning('eBay search is not configured. A search cannot start until the connection is available.')
                existing_budget=next((r['target'] for r in ((selected_goal or {}).get('intent') or {}).get('requirements',(selected_goal or {}).get('requirements',[])) if r['attribute']=='total_price_usd'),None)
                budget=None
                if not account.get('structured_conditions'):
                    budget=st.number_input('Maximum budget (USD, optional)',min_value=0.01,value=float(existing_budget) if type(existing_budget) in (int,float) else None,format='%.2f',
                        key='request_budget_' + owner_scope + '_' + selected,help='Leave blank to explore prices first. You can add or change a budget from the purchase page later.')
                category = st.selectbox('Category', ['unknown', 'phone', 'camera', 'computer'],format_func=lambda c:'Auto detect' if c=='unknown' else c.capitalize(),key='request_category_'+owner_scope)
                conditions=None
                form_errors=[]
                if account.get('structured_conditions'):
                    parsed={}
                    if len(request.strip())>=3:
                        parse_key=json.dumps([request,category,search_query])
                        cached=st.session_state.get('request_condition_parse')
                        if not cached or cached[0]!=parse_key:
                            cached=(parse_key,call('POST','/v1/input/analyze',{'request':request,'category':category,'search_query':search_query or None}))
                            st.session_state['request_condition_parse']=cached
                        parsed=cached[1]
                    if category=='unknown':
                        category=parsed.get('category','unknown')
                    definitions=account['condition_schema']['categories'].get(category,account['condition_schema']['categories']['unknown'])
                    seed=parsed.get('requirements',[])
                    key='new_filters_'+hashlib.sha256(json.dumps([owner_scope,request,category]).encode()).hexdigest()[:12]+'_'
                    prices,errors=render_conditions([f for f in definitions if f['attribute']=='total_price_usd'],seed,key)
                    form_errors+=errors
                    with st.expander('Advanced search',expanded=bool(seed)):
                        st.caption('Choose exact values, strict comparisons or inclusive ranges. Conditions in the search phrase also apply; edit that phrase to remove them.')
                        others,errors=render_conditions([f for f in definitions if f['attribute']!='total_price_usd'],seed,key,configuration=parsed.get('search_conditions',[]))
                        form_errors+=errors
                    conditions=prices+others
                    for error in form_errors:
                        st.warning(error)
                beneficiary = st.selectbox('Who is this purchase for?', ['self', 'other'], format_func=lambda v: 'Myself' if v == 'self' else 'Someone else; do not use my personal preferences',key='beneficiary_'+owner_scope)
                person = st.text_input('Person this is for (optional)',key='beneficiary_name_'+owner_scope, help='For example, mother. Preferences for other people remain separate.')
                days = st.number_input('Decision period in days (optional)', min_value=1, max_value=30, value=None,key='decision_days_'+owner_scope,help='Leave blank to keep exploring until you pause or stop tracking.')
                scope = st.selectbox('Budget includes', ['all_in', 'before_tax'], format_func=lambda s: {'all_in': 'Item, shipping and tax', 'before_tax': 'Item and shipping, before tax'}[s],key='budget_scope_'+owner_scope) if budget is not None or any(r['attribute']=='total_price_usd' for r in conditions or []) or any(word in request.lower() for word in ('usd','$','美元')) else 'all_in'
                postal = st.text_input('US delivery ZIP code (optional)',key='delivery_zip_'+owner_scope)
                reviewed = st.checkbox('I reviewed the recording transcript', value=False,key='transcript_reviewed_'+owner_scope) if st.session_state.get('goal_from_transcript') else False
                new_search = selected == 'new'
                create = start_slot.button('Start search' if new_search else 'Review requirements',
                    type='primary', width='stretch', key='review_purchase_'+owner_scope,
                    disabled=bool(form_errors)
                    or bool(account.get('discovery_first') and not account.get('marketplace_configured'))
                    or bool(st.session_state.get('goal_from_transcript') and not reviewed))
                if create and len(request.strip()) < 3:
                    feedback.warning('Enter at least 3 characters to describe your purchase.')
                    create = False
            signature = [request, selected, category, beneficiary, person, days, scope, postal, reviewed, budget, search_query,conditions]
            if st.session_state.get('goal_input_signature') != signature:
                st.session_state.pop('goal_input_preview', None)
            if create and not st.session_state.get('goal_input_preview'):
                feedback.info('Checking your search criteria…')
                st.session_state['goal_input_preview'] = call('POST', '/v1/input/preview', {'request': request, 'category': category,'budget_usd':budget,
                    'search_query':search_query.strip() if search_query else None,
                    'conditions':conditions,
                    'selected_goal_id': None if selected == 'new' else selected, 'budget_scope': scope, 'beneficiary': beneficiary,
                    'beneficiary_id': person.strip() or None, 'decision_days': int(days) if days else None,
                    'timezone': st.context.timezone or 'America/New_York', 'delivery_postal_code': postal or None,
                    'source_kind': 'transcript' if st.session_state.get('goal_from_transcript') else 'text', 'transcript_reviewed': reviewed})
                st.session_state['goal_input_signature'] = signature
                feedback.empty()
            preview = st.session_state.get('goal_input_preview')
            direct = preview and new_search and preview['operation'] == 'create_goal'
            if direct and not preview['ready']:
                feedback.warning(' '.join(preview['clarifications']) or 'Check your search criteria and try again.')
                st.session_state.pop('goal_input_preview', None)
            elif preview and not direct:
                st.write('Operation:', preview['operation'].replace('_', ' '))
                st.write('Effective request:', preview['request'])
                if preview.get('search_query'):
                    st.write('Search eBay for:',preview['search_query'])
                preview_budget=next((r for r in preview['requirements'] if r['attribute']=='total_price_usd'),None)
                st.caption(('Budget not set · explore prices first' if preview_budget is None else 'Price: '+condition_text(preview_budget)+' USD, ' + ('item and shipping before tax' if preview['budget_scope'] == 'before_tax' else 'item, shipping and tax'))
                    + ' · For: ' + (preview.get('beneficiary_id') or ('myself' if preview['beneficiary'] == 'self' else 'someone else')))
                for preference in preview.get('soft_preferences', []):
                    st.write('Preference:', preference['source_quote'])
                for requirement in preview['requirements']:
                    st.write(display_label(requirement['attribute']),condition_text(requirement),requirement.get('unit',''))
                    if requirement['attribute'] == 'total_price_usd' and preview['budget_scope'] == 'all_in':
                        st.caption('Requires your confirmation of the complete checkout total for the selected listing and delivery location.')
                if preview.get('deadline_at'):
                    st.caption('Decide by ' + datetime.fromisoformat(preview['deadline_at']).strftime('%b %d, %I:%M %p %Z'))
                for question in preview['clarifications']:
                    st.warning(question)
                create = st.button('Apply confirmed instruction', disabled=not preview['ready'])
            if create and preview and preview['ready']:
                if direct:
                    feedback.info('Starting your search…')
                try:
                    with st.spinner('Saving your search…'):
                        result = call('POST', '/v1/input/commit', {'draft_id': preview['draft_id'], 'event_id': preview['draft_id']})
                except httpx.HTTPStatusError as exc:
                    feedback.empty()
                    if exc.response.status_code in (409, 422):
                        st.session_state.pop('goal_input_preview', None)
                    if exc.response.status_code == 422 and 'active_goal_limit_reached' in exc.response.text:
                        feedback.warning('You have reached the active search limit. Remove a search under Your purchases, then try again.')
                    else:
                        raise
                else:
                    st.session_state.pop('goal_input_preview', None)
                    if result['kind'] == 'goal':
                        st.session_state.pop('goal_open_listing', None)
                        st.session_state.pop('goal_sidebar_cache', None)
                        st.query_params['goal_id'] = result['goal_id']
                    st.rerun()
    with st.expander('Your purchases (' + str(len(goals)) + ')', expanded=bool(goals) and not st.query_params.get('goal_id')):
        if not goals:
            st.caption('Your saved searches will appear here.')
        for goal in goals:
            created = datetime.fromisoformat(goal['created_at']).astimezone(ZoneInfo(st.context.timezone or 'America/New_York')).strftime('%b %d %H:%M')
            person = goal.get('beneficiary_id') or ('myself' if goal['beneficiary'] == 'self' else 'someone else')
            row,menu=st.columns([5,1])
            if row.button(('Demo · ' if goal.get('is_simulated') else '') + goal['request'][:70] + ' · for ' + person + ' · ' + created, key='open_' + goal['goal_id']):
                st.query_params['goal_id'] = goal['goal_id']
                st.rerun()
            if account.get('structured_conditions'):
                with menu.popover('⋯',help='Edit or stop tracking this purchase'):
                    if goal['lifecycle']=='OPEN':
                        if st.button('Edit conditions',key='sidebar_edit_'+goal['goal_id']):
                            edit_conditions(goal)
                        if st.button('Pause tracking',key='sidebar_pause_'+goal['goal_id']):
                            act(goal,'pause')
                    elif goal['lifecycle']=='PAUSED':
                        if st.button('Edit conditions',key='sidebar_edit_paused_'+goal['goal_id']):
                            edit_conditions(goal)
                        if st.button('Resume tracking',key='sidebar_resume_'+goal['goal_id']):
                            act(goal,'resume')
                    if st.button('Remove purchase',key='sidebar_remove_'+goal['goal_id']):
                        archive_purchase(goal)
        if account.get('structured_conditions'):
            if archived:
                with st.expander('Removed purchases ('+str(len(archived))+')'):
                    for goal in archived:
                        st.caption(goal.get('title') or goal['request'][:70])
                        if st.button('Restore to list',key='restore_archive_'+goal['goal_id']):
                            call('POST','/v1/goals/'+goal['goal_id']+'/actions',{'event_id':uuid4().hex,'expected_revision':goal['revision'],'action':'restore_archived'})
                            st.rerun()
    if st.query_params.get('goal_id'):
        workspace(st.query_params['goal_id'])
    if st.session_state.get('goal_open_listing'):
        return
    with st.expander('Reusable preferences'):
        saved = call('GET', '/v1/preferences')
        category = st.selectbox('Preference category', ['phone', 'camera', 'computer'], key='memory_category')
        beneficiary_id = st.text_input('Preferences for person (blank for myself)').strip() or None
        current = next((p for p in saved if p['category'] == category and p.get('beneficiary_id') == beneficiary_id), {'revision': 0, 'text': ''})
        with st.form('edit_memory_' + category + '_' + str(current['revision'])):
            text = st.text_area('Your preferences', current['text'])
            st.caption('Saved for future goals in this category. Existing goals keep their saved snapshot. Clear the text to stop reusing it.')
            save = st.form_submit_button('Save preferences')
        if save:
            call('PUT', '/v1/preferences', {'event_id': uuid4().hex, 'expected_revision': current['revision'], 'category': category,
                'text': text, 'beneficiary_id': beneficiary_id, 'source_quote': text})
            st.rerun()
        if st.query_params.get('goal_id') and st.button('Apply current preferences to the open goal'):
            current_goal = call('GET', '/v1/goals/' + st.query_params['goal_id'])
            act(current_goal, 'apply_preferences')
        profile = st.file_uploader('Import an exported buyer profile as optional phone preferences', type=['json'])
        st.caption('Import is explicit and private to your account. Current goals keep their saved preferences until you apply them.')
        if profile and st.button('Import profile preferences'):
            if profile.size > 32000:
                st.warning('Choose a buyer profile export smaller than 32 KB.')
            else:
                phone = next((p for p in saved if p['category'] == 'phone' and p.get('beneficiary_id') == beneficiary_id), {'revision': 0})
                call('POST', '/v1/preferences/import-profile', {'profile': json.loads(profile.getvalue()),
                    'event_id': uuid4().hex, 'expected_revision': phone['revision'], 'beneficiary_id': beneficiary_id})
                st.rerun()
    with st.expander('Updates'):
        for notice in call('GET', '/v1/notifications'):
            st.write(notice['text'])


page()
