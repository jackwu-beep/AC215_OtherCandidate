import base64
from datetime import datetime, timedelta, timezone
import json
import html
import hashlib
import os
import time
from decimal import Decimal
from zoneinfo import ZoneInfo
from uuid import uuid4

import httpx
import streamlit as st

from inspectbeforebuy_app.goal_client import call
from inspectbeforebuy_app.goal_board import display_label, evidence_value, presentation
from inspectbeforebuy_app import goal_design
from inspectbeforebuy_app.ui import guarded


def act(goal, operation, candidate_id=None):
    call('POST', '/v1/goals/' + goal['goal_id'] + '/actions', {'event_id': uuid4().hex,
        'expected_revision': goal['revision'], 'action': operation, 'candidate_id': candidate_id})
    st.rerun()


@st.dialog('Stop this search?')
@guarded
def stop_search(goal):
    st.write('Your candidates and evidence will remain available. Automatic investigation will stop. You can pause instead if you may want to resume.')
    if st.button('Stop this search', type='primary', key='confirm_stop_' + goal['goal_id']):
        act(goal, 'cancel')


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


def evidence(goal, candidate, investigation):
    attributes = sorted({c['attribute'] for c in (investigation or {}).get('checks', {}).values()}
        | {r['attribute'] for r in (goal.get('intent') or {}).get('requirements', goal.get('requirements', []))})
    missing={c['attribute'] for c in (investigation or {}).get('checks', {}).values() if c.get('requirement_status') != 'MET'}
    attributes.sort(key=lambda attribute:(attribute not in missing,display_label(attribute)))
    if not attributes:
        st.caption('Add a requirement before recording evidence.')
        return
    st.caption('Record what the seller supplied. A promise stays a seller claim; a matching unit screenshot or check can supply observed evidence.')
    sources = {'seller_statement': 'Seller reply or promise', 'observation': 'Screenshot or check of this exact unit', 'buyer_confirmation': 'My confirmation'}
    with st.form('goal_evidence_' + candidate['candidate_id']):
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
    if not candidate.get('marketplace_url'):
        st.button('View on eBay', disabled=True, key=prefix + 'no_listing_' + candidate['candidate_id'], width='stretch', help='This item has no verified marketplace link.')
        return
    context = {'requirements_revision': goal['requirements_revision'], 'candidate_version': candidate['version'],
        'case_revision': (record or {}).get('revision'), 'listing_snapshot_sha256': (candidate.get('snapshot') or {}).get('sha256')}
    key = hashlib.sha256(json.dumps([goal['owner_id'],goal['goal_id'],candidate['candidate_id'],context],sort_keys=True).encode()).hexdigest()
    cache = st.session_state.setdefault('marketplace_handoffs', {})
    saved = cache.get(key)
    if not saved or saved['expires_at'] < time.time() + 20:
        try:
            saved = call('POST', '/v1/goals/' + goal['goal_id'] + '/candidates/' + candidate['candidate_id'] + '/handoff', context)
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 409:
                st.button('Updating listing link…', disabled=True, key=prefix + 'updating_link_' + candidate['candidate_id'], width='stretch', help='The evidence changed. The link will refresh automatically.')
                return
            raise
        cache[key] = saved
    public_api = os.getenv('GOALS_PUBLIC_API_URL', os.getenv('API_URL', 'http://127.0.0.1:8000')).rstrip('/')
    st.link_button('View on eBay', public_api + saved['redirect_path'], type='primary', width='stretch',
        key=prefix + 'ebay_' + candidate['candidate_id'], help='Opens this specific listing and variant. A visit is recorded; it does not confirm a purchase.')


def candidate_card(goal, candidate, record):
    card = presentation(goal, candidate, record)
    with st.container(key='candidate_card_' + candidate['candidate_id'], border=False, height=500):
        goal_design.summary(candidate, card)
        marketplace_handoff(goal, candidate, record)
        detail, reject = st.columns([1.35, 1])
        if detail.button('Review details', key='details_' + candidate['candidate_id'], width='stretch'):
            candidate_details(goal, candidate, record)
        if goal['lifecycle'] == 'OPEN':
            if reject.button('Undo rejection' if (candidate.get('user_feedback') or {}).get('decision') == 'reject' else 'Reject',
                    key='reject_' + candidate['candidate_id'], width='stretch'):
                if (candidate.get('user_feedback') or {}).get('decision') == 'reject':
                    review_feedback(goal, candidate, 'restore')
                    st.session_state['goal_notice'] = (goal['goal_id'], 'Rejection undone. Any purchase-wide preferences still apply.')
                    st.rerun()
                else:
                    reject_option(goal, candidate)


@st.dialog('Review this listing', width='large')
@guarded
def candidate_details(goal, candidate, record):
    identity = goal['goal_id']
    record = record or {}
    card = presentation(goal, candidate, record)
    recommended, snapshot = card['recommended'], candidate.get('snapshot')
    st.subheader(candidate['title'])
    st.write(card['price'] + ' · ' + card['price_note'])
    if goal.get('demo_scenario'):
        st.info('Demo only: unit evidence is simulated. Do not use it to decide a real purchase.')
    for risk in card['risks']:
        st.warning(risk['label'])
    if card['reason']:
        st.warning(card['reason'])
    if card['findings']:
        st.dataframe([{'Requirement': row['attribute'], 'Status': row['status'].replace('_', ' ').capitalize()} for row in card['findings']], hide_index=True, width='stretch')
    marketplace_handoff(goal, candidate, record, prefix='detail_')
    if goal['lifecycle'] == 'OPEN' and not card['rejected'] and not recommended and not candidate.get('case_id'):
        if st.button('Prioritize this investigation', key='deeper_' + candidate['candidate_id']):
            review_feedback(goal, candidate, 'deeper')
            st.session_state['goal_notice'] = (identity, 'This candidate was prioritized within the current investigation allowance.')
            st.rerun()
    if (candidate.get('user_feedback') or {}).get('reason_filtered'):
        st.caption('Only this item was rejected. The unclear reason did not create a preference.')
    with st.expander('Listing source and full evidence'):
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
        with st.expander('Original seller description'):
            st.text(item.get('description','No description captured.'))
    has_budget=any(r['attribute']=='total_price_usd' for r in (goal.get('intent') or {}).get('requirements',goal.get('requirements',[])))
    if has_budget and goal['budget_scope'] == 'all_in' and goal['lifecycle'] == 'OPEN':
        with st.expander('Confirm the checkout total'):
            st.caption('Check the total for this exact listing and delivery address outside this app. This records a price confirmation; it does not place an order.')
            with st.form('checkout_total_' + candidate['candidate_id']):
                total = st.text_input('Checkout total in USD', placeholder='173.49')
                confirmed = st.checkbox('I checked this exact listing and delivery address; the total includes the item, shipping and tax')
                save_total = st.form_submit_button('Save total and reassess', disabled=not bool(snapshot))
            if save_total:
                import re
                if not confirmed or not re.fullmatch(r'\d+(?:\.\d{1,2})?', total.strip()):
                    st.warning('Confirm the complete checkout total in USD with at most two decimal places.')
                else:
                    call('POST', '/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/checkout-total', {
                        'event_id': uuid4().hex, 'expected_revision': goal['revision'], 'total_minor': int(Decimal(total.strip()) * 100),
                        'includes_item_shipping_and_tax': True})
                    st.rerun()
        if candidate.get('checkout_total'):
            st.caption('Your confirmed checkout total: USD ' + format(Decimal(candidate['checkout_total']['amount_minor']) / 100, ',.2f') + ' including shipping and tax.')
            if not candidate.get('checkout_current'):
                st.warning('This checkout confirmation needs renewing for the current listing and delivery location.')
    if candidate.get('source_mode') != 'captured_marketplace' and goal['lifecycle'] == 'OPEN' and st.button('Refresh listing facts', key='refresh_' + candidate['candidate_id'], disabled=goal['detail_count'] >= goal['limits']['candidate_details']):
        act(goal, 'refresh_candidate', candidate['candidate_id'])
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
            for check in investigation['checks'].values():
                if check.get('requirement_status') != 'MET':
                    st.write(check['question'].replace(check['attribute'],display_label(check['attribute'])), '·', check.get('requirement_status', 'UNKNOWN').replace('_',' ').capitalize())
            if card['rejected']:
                st.caption('Previous investigation retained. Undo rejection before continuing.')
            for task in ([] if card['rejected'] else investigation['pending_tasks']):
                st.info(task['text'])
                if task['kind'] == 'seller_contact':
                    st.caption('Unsent draft. Copy it to the seller, or explicitly authorize this exact message when your account is connected.')
                    if st.session_state.get('goal_seller_send_enabled') and goal['lifecycle'] == 'OPEN' and not card['rejected']:
                        confirmed = st.checkbox('Send this exact question to this listing’s seller', key='approve_message_' + task['task_id'])
                        if st.button('Send approved question', disabled=not confirmed, key='send_message_' + task['task_id']):
                            call('POST', '/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/messages', {
                                'event_id': uuid4().hex, 'expected_revision': goal['revision'], 'task_id': task['task_id'], 'text': task['text'], 'confirmed': True})
                            st.rerun()
            if goal['lifecycle'] == 'OPEN' and candidate['status'] in ('NEEDS_REVIEW', 'RESPONSE_INCOMPLETE', 'MODEL_UNAVAILABLE', 'BUDGET_EXHAUSTED'):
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
                    image = st.file_uploader('Photo of the offered unit', type=['png', 'jpg', 'jpeg'], key='goal_photo_' + candidate['candidate_id'])
                    if image and st.button('Check screen photo', key='goal_inspect_' + candidate['candidate_id']):
                        prediction = call('POST', '/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/inspect-photo',
                            {'data_base64': base64.b64encode(image.getvalue()).decode(), 'view_type': 'front_screen'})
                        st.write('Model finding:', prediction.get('finding', 'unavailable'))
                        st.caption('Provisional image signal. Review the image and record your observation; this does not verify the whole device or its identity.')
            if goal['lifecycle'] == 'OPEN':
                evidence(goal, candidate, investigation)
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

@st.fragment(run_every='5s')
@guarded
def workspace(identity):
    goal = call('GET', '/v1/goals/' + identity)
    goal_design.header(goal)
    has_budget=any(r['attribute']=='total_price_usd' for r in (goal.get('intent') or {}).get('requirements',goal.get('requirements',[])))
    if goal['lifecycle']=='OPEN':
        if not has_budget:
            st.caption('No budget set · explore prices first, then add a limit when you are ready.')
        if st.button('Edit budget' if has_budget else 'Add budget (optional)',key='edit_budget_' + identity):
            edit_budget(goal)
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
    if goal.get('last_error'):
        st.warning('This search needs attention. Your saved options and evidence are retained.')
    supervision = goal.get('supervision', {})
    if supervision and goal['lifecycle'] == 'OPEN':
        st.caption('Reviewed options are ready for your decision.' if goal['recommendations'] else 'We are collecting evidence. You can inspect the original listings at any time.')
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
    recommendation_order={key:n for n,key in enumerate(goal['recommendations'])}
    ordered=sorted(goal['candidates'],key=lambda c:(c['candidate_id'] not in recommendation_order,recommendation_order.get(c['candidate_id'],1000),c.get('priority',[9]),c['title']))
    names=['Candidates','Ready to compare','Ruled out','Activity']
    cards=[presentation(goal,candidate) for candidate in ordered]
    counts=[sum(not card['rejected'] and not card['recommended'] for card in cards),sum(card['recommended'] for card in cards),sum(card['rejected'] for card in cards)]
    st.caption(str(counts[1]) + ' ready to compare · ' + str(counts[0]) + ' need more evidence · ' + str(counts[2]) + ' ruled out')
    initial=st.session_state.setdefault('candidate_initial_tab_' + identity,'Ready to compare' if goal['recommendations'] else 'Candidates')
    groups=st.tabs(names,key='candidate_view_' + identity,default=initial)
    for index,name in enumerate(names):
        with groups[index]:
            if name=='Activity':
                activity(goal)
                continue
            selected=[]
            for candidate in ordered:
                card=presentation(goal,candidate)
                if name=='Candidates' and not card['rejected'] and not card['recommended'] or name=='Ready to compare' and card['recommended'] or name=='Ruled out' and card['rejected']:
                    selected.append(candidate)
            if not selected:
                st.info('No item has enough evidence to recommend yet. Open a candidate’s details to see the missing checks and seller questions.' if name=='Ready to compare' else 'No options in this group yet.')
            for position,candidate in enumerate(selected):
                if position % 2 == 0:
                    columns=st.columns(2,gap='medium')
                record=call('GET','/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'])['investigation'] if candidate.get('case_id') else None
                with columns[position % 2]:
                    candidate_card(goal,candidate,record)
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
                st.write(goal['plan']['rationale'])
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
            st.caption('To change requirements, open Give a purchase instruction and select this purchase. Review the updated requirements before applying.')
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
            st.json(call('GET', '/v1/goals/' + identity + '/trace'))


@guarded
def page():
    st.session_state['goal_ui_ready'] = True
    with st.sidebar:
        if not st.context.headers.get('X-Goog-Iap-Jwt-Assertion'):
            token = st.text_input('Private access token', type='password', key='goal_access_token')
            if not token:
                st.caption('Use your own trial access token. Goals and preferences are private to your account.')
                return
    account = call('GET', '/v1/me')
    if st.session_state.get('goal_owner') not in (None, account['owner_id']):
        for key in list(st.session_state):
            if key != 'goal_access_token':
                del st.session_state[key]
        st.query_params.clear()
        st.session_state['goal_owner'] = account['owner_id']
        st.rerun()
    st.session_state['goal_owner'] = account['owner_id']
    st.session_state['goal_seller_send_enabled'] = account['seller_send_enabled']
    st.session_state['goal_experience_memory_enabled'] = account.get('experience_memory_enabled', False)
    if account['seller_send_enabled']:
        with st.expander('Connect your own buyer account'):
            connection = call('GET', '/v1/account')
            st.write('Account:', connection.get('buyer') or connection['state'].replace('_', ' ').lower())
            if st.button('Start eBay authorization'):
                st.session_state['goal_oauth_url'] = call('POST', '/v1/account/connect', {})['url']
            if st.session_state.get('goal_oauth_url'):
                st.link_button('Authorize on eBay', st.session_state['goal_oauth_url'])
            with st.form('owner_oauth_callback'):
                code = st.text_input('Authorization code', type='password')
                state = st.text_input('Returned authorization state', type='password')
                complete = st.form_submit_button('Finish account connection')
            if complete:
                call('POST', '/v1/account/callback', {'code': code, 'state': state})
                st.session_state.pop('goal_oauth_url', None)
                st.rerun()
    with st.sidebar:
        st.caption('Private purchase workspace')
    if account['goal_model'].get('provider') == 'offline':
        st.warning('Analysis is offline. Goals are saved, but automatic investigation needs a configured model.')
    demo_url=os.getenv('IBB_GOALS_DEMO_URL')
    if demo_url:
        with st.sidebar:
            st.link_button('Try the full interactive demo',demo_url,width='stretch')
    goals = call('GET', '/v1/goals')
    if not st.query_params.get('goal_id') and len(goals) == 1:
        st.query_params['goal_id'] = goals[0]['goal_id']
    with st.sidebar:
        with st.expander('Give a purchase instruction', expanded=not bool(st.query_params.get('goal_id'))):
            if account['transcription_enabled']:
                language = st.selectbox('Recording language', ['en-US', 'cmn-Hans-CN'], format_func=lambda v: 'English' if v == 'en-US' else '普通话')
                recording = st.audio_input('Speak your purchase request', sample_rate=16000)
                if recording and st.button('Transcribe recording'):
                    transcript = call('POST', '/v1/transcribe', {'event_id': uuid4().hex, 'audio_base64': base64.b64encode(recording.getvalue()).decode(), 'language': language})
                    st.session_state['goal_request_draft'] = transcript['text']
                    st.session_state['goal_from_transcript'] = True
            with st.container():
                choices = {'new': 'New purchase', **{g['goal_id']: (g.get('title') or g['request'][:70]) for g in goals if g['lifecycle'] == 'OPEN'}}
                selected = st.selectbox('Apply instruction to', list(choices), format_func=choices.get)
                request = st.text_area('What do you want to buy, and what matters?', key='goal_request_draft', placeholder='A Sony A7C II for travel. I want to understand the options and prices first.')
                selected_goal=next((g for g in goals if g['goal_id']==selected),None)
                existing_budget=next((r['target'] for r in ((selected_goal or {}).get('intent') or {}).get('requirements',(selected_goal or {}).get('requirements',[])) if r['attribute']=='total_price_usd'),None)
                budget=st.number_input('Maximum budget (USD, optional)',min_value=0.01,value=float(existing_budget) if existing_budget is not None else None,format='%.2f',
                    key='request_budget_' + selected,help='Leave blank to explore prices first. You can add or change a budget from the purchase page later.')
                category = st.selectbox('Category', ['unknown', 'phone', 'camera', 'computer'])
                beneficiary = st.selectbox('Who is this purchase for?', ['self', 'other'], format_func=lambda v: 'Myself' if v == 'self' else 'Someone else; do not use my personal preferences')
                person = st.text_input('Person this is for (optional)', help='For example, mother. Preferences for other people remain separate.')
                days = st.number_input('Decide within days (if not stated above)', min_value=1, max_value=30, value=None)
                scope = st.selectbox('Budget includes', ['all_in', 'before_tax'], format_func=lambda s: {'all_in': 'Item, shipping and tax', 'before_tax': 'Item and shipping, before tax'}[s]) if budget is not None or any(word in request.lower() for word in ('usd','$','美元')) else 'all_in'
                postal = st.text_input('US delivery ZIP code (optional)')
                reviewed = st.checkbox('I reviewed the recording transcript', value=False) if st.session_state.get('goal_from_transcript') else False
                create = st.button('Review requirements', type='primary')
            signature = [request, selected, category, beneficiary, person, days, scope, postal, reviewed, budget]
            if st.session_state.get('goal_input_signature') != signature:
                st.session_state.pop('goal_input_preview', None)
            if create:
                st.session_state['goal_input_preview'] = call('POST', '/v1/input/preview', {'request': request, 'category': category,'budget_usd':budget,
                    'selected_goal_id': None if selected == 'new' else selected, 'budget_scope': scope, 'beneficiary': beneficiary,
                    'beneficiary_id': person.strip() or None, 'decision_days': int(days) if days else None,
                    'timezone': st.context.timezone or 'America/New_York', 'delivery_postal_code': postal or None,
                    'source_kind': 'transcript' if st.session_state.get('goal_from_transcript') else 'text', 'transcript_reviewed': reviewed})
                st.session_state['goal_input_signature'] = signature
                st.rerun()
            preview = st.session_state.get('goal_input_preview')
            if preview:
                st.write('Operation:', preview['operation'].replace('_', ' '))
                st.write('Effective request:', preview['request'])
                preview_budget=next((r['target'] for r in preview['requirements'] if r['attribute']=='total_price_usd'),None)
                st.caption(('Budget not set · explore prices first' if preview_budget is None else 'Budget: USD ' + format(preview_budget,'g') + ' maximum, ' + ('item and shipping before tax' if preview['budget_scope'] == 'before_tax' else 'item, shipping and tax'))
                    + ' · For: ' + (preview.get('beneficiary_id') or ('myself' if preview['beneficiary'] == 'self' else 'someone else')))
                for preference in preview.get('soft_preferences', []):
                    st.write('Preference:', preference['source_quote'])
                for requirement in preview['requirements']:
                    st.write(requirement['attribute'].replace('_', ' '), {'gte': 'at least', 'lte': 'at most', 'eq': 'equals'}.get(requirement['operator'], requirement['operator']), requirement['target'])
                    if requirement['attribute'] == 'total_price_usd' and preview['budget_scope'] == 'all_in':
                        st.caption('Requires your confirmation of the complete checkout total for the selected listing and delivery location.')
                if preview.get('deadline_at'):
                    st.caption('Decide by ' + datetime.fromisoformat(preview['deadline_at']).strftime('%b %d, %I:%M %p %Z'))
                for question in preview['clarifications']:
                    st.warning(question)
                if st.button('Apply confirmed instruction', disabled=not preview['ready']):
                    result = call('POST', '/v1/input/commit', {'draft_id': preview['draft_id'], 'event_id': preview['draft_id']})
                    st.session_state.pop('goal_input_preview', None)
                    if result['kind'] == 'goal':
                        st.query_params['goal_id'] = result['goal_id']
                    st.rerun()
    with st.sidebar:
        st.markdown('#### Your purchases')
        for goal in goals:
            created = datetime.fromisoformat(goal['created_at']).astimezone(ZoneInfo(st.context.timezone or 'America/New_York')).strftime('%b %d %H:%M')
            person = goal.get('beneficiary_id') or ('myself' if goal['beneficiary'] == 'self' else 'someone else')
            if st.button(goal['request'][:70] + ' · for ' + person + ' · ' + created, key='open_' + goal['goal_id']):
                st.query_params['goal_id'] = goal['goal_id']
                st.rerun()
    if st.query_params.get('goal_id'):
        workspace(st.query_params['goal_id'])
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
