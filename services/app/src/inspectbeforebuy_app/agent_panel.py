import base64
import json
from uuid import uuid4

import httpx
import streamlit as st

from .purchase_view import finding_reason, presentation
from .request_view import current_request
from .ui import API, action, call
from .assessment_view import assessment_rows


def purchase_panel(record):
    run = call('GET', '/agent/trackers/' + record['tracker_id'])
    if not run:
        if st.button('Start assessment', type='primary'):
            call('POST', '/agent/runs', {'tracker_id': record['tracker_id'], 'event_id': uuid4().hex})
            st.rerun()
        return
    _task(run['run_id'], record['tracker_id'], record['revision'])


def decision(run, outcome):
    st.session_state['confirm_decision_' + run['run_id']] = outcome
    st.rerun()


def evidence_form(run, record, prefix='agent'):
    with st.form(prefix + '_evidence_' + run['run_id'], clear_on_submit=False):
        message = st.text_area('Seller message', key=prefix + '_message_' + run['run_id'])
        photos = st.file_uploader('Seller photos (up to two)', type=['png', 'jpg', 'jpeg'], accept_multiple_files=True,
            key=prefix + '_photos_' + run['run_id'])
        submit = st.form_submit_button('Save evidence and reassess', type='primary')
    if submit:
        if not message.strip() and not photos:
            st.warning('Add a seller message or photo.')
        elif len(photos) > 2:
            st.warning('Attach at most two photos.')
        else:
            request = next((t['request_id'] for t in run['pending_tasks'] if t['kind'] == 'seller_reply'), None)
            body = {'message': message, 'request_id': request, 'images': [{'data_base64': base64.b64encode(p.getvalue()).decode(),
                'view': 'other', 'association': 'unknown'} for p in photos]}
            signature = json.dumps(body, sort_keys=True)
            key = prefix + '_submission_' + run['run_id']
            saved = st.session_state.get(key)
            if not saved or saved['signature'] != signature:
                saved = {'signature': signature, 'payload': action(record, **body)}
                st.session_state[key] = saved
            call('POST', '/agent/runs/' + run['run_id'] + '/evidence', saved['payload'])
            st.session_state.pop(key, None)
            st.rerun()


def task_action(run, current, view, messaging):
    run_id, tracker_id = run['run_id'], current['tracker_id']
    task = view['task']
    if task and task['kind'] == 'screen_review':
        response = httpx.get(API + '/trackers/' + tracker_id + '/images/' + task['image_id'], timeout=20, trust_env=False)
        response.raise_for_status()
        st.image(response.content, width='stretch')
        choice = st.selectbox('What can you see?', ['cannot_judge', 'no_crack', 'crack'], index=None,
            key='review_choice_' + task['task_id'], format_func=lambda v: {'cannot_judge': 'I cannot determine this',
                'no_crack': 'Whole front reviewed — no visible cracks', 'crack': 'I can see a crack'}[v])
        if st.button('Save visual check', type='primary', disabled=choice is None, key='review_' + task['task_id']):
            call('POST', '/agent/runs/' + run_id + '/human-response', action(current, task_id=task['task_id'], choice=choice))
            st.rerun()
    elif task and task['kind'] == 'manual_send':
        connection = call('GET', '/messaging/capabilities')
        connected = connection['live_message_connected'] and not current['is_simulated'] and bool(current.get('ebay_source'))
        st.info('Allow the agent to send questions to this seller and collect replies.' if connected else
            'Automatic eBay messaging is not connected. Buyer OAuth and Message API permission are still required.')
        active = current_request(current, result_fresh=view['fresh'])
        if active and active['request_id'] == task['request_id']:
            st.code(task['text'], language=None, wrap_lines=True)
            if connected and (messaging['status'] == 'NOT_CONNECTED' or messaging.get('send_approval_required')):
                more = bool(messaging.get('send_approval_required'))
                st.caption(('Approve this one additional question to ' if more else 'Allow up to three questions for this listing to ') + current['seller'] + '. Replies are collected automatically.')
                if st.button('Approve this question' if more else 'Enable automatic seller messages', type='primary', key='enable_' + task['task_id']):
                    call('POST', '/messaging/trackers/' + tracker_id + '/enable',
                        {'expected_revision': current['revision'], 'confirmation': True, 'additional_messages': 1 if more else 3})
                    st.rerun()
            if messaging.get('last_error') == 'message_outcome_unknown':
                st.warning('eBay may have received this question. Check the eBay conversation before sending again.')
            else:
                with st.expander('Manual fallback'):
                    st.caption('Copy this message to eBay, then confirm it was sent.')
                    if st.button('Record simulated send' if current['is_simulated'] else 'I sent this message', key='send_' + task['task_id']):
                        call('POST', '/trackers/' + tracker_id + '/sent', action(current, request_id=task['request_id'],
                            mode='simulation' if current['is_simulated'] else 'manual', confirmation=True))
                        st.rerun()
    elif task and task['kind'] == 'purchase_decision':
        verdict = run['current_result']['suitability']
        if verdict == 'SUITABLE':
            st.write('The required checks are complete. Buy on eBay if you choose, then record the outcome.')
            if st.button('Mark as purchased', type='primary', key='purchase_' + run_id):
                decision(run, 'purchased')
        elif verdict == 'UNSUITABLE':
            st.write('This listing does not meet your requirements.')
            if st.button('Mark as not buying', type='primary', key='decline_' + run_id):
                decision(run, 'declined')
        else:
            st.write('Required evidence is still missing. Add evidence or stop considering this listing.')
    elif view.get('investigation_paused'):
        st.info('The investigation is paused for review. Unanswered options remain; this does not mean the seller has no suitable unit. No further question will be sent without the required authorization.')
    else:
        st.write('The agent checks for the seller’s reply automatically.' if view.get('automatic')
            else 'No action is needed while you wait for the seller.')
        if messaging.get('mode') == 'live' and messaging.get('approval_batch_size') == 1:
            st.caption('Only the approved question may be sent. Further questions need your approval.')
    if view.get('additional_tasks'):
        st.caption(str(view['additional_tasks']) + ' more required step will follow.')
    if not (task and task['kind'] == 'purchase_decision' and run['current_result']['suitability'] == 'UNSUITABLE'):
        if st.button('Stop considering this listing', key='stop_' + run_id):
            decision(run, 'declined')


@st.fragment(run_every='3s')
def _task(run_id, tracker_id, shown_revision):
    run = call('GET', '/agent/runs/' + run_id)
    current = call('GET', '/trackers/' + tracker_id)
    messaging = call('GET', '/messaging/trackers/' + tracker_id)
    budget = call('GET', '/agent/budget')
    if current['revision'] != shown_revision:
        st.rerun()
    view = presentation(current, run, messaging)
    if messaging['mode'] == 'mock':
        st.caption('Automatic message loop · Simulated seller and API responses · No real seller contact')
    elif messaging['mode'] == 'live':
        st.caption('Connected to eBay · Seller replies are collected automatically')
    left, right = st.columns([1.6, 1], gap='large')
    with left, st.container(border=True, key='purchase_recommendation'):
        st.caption('PURCHASE RECOMMENDATION')
        st.header(view['recommendation'])
        if not view['fresh']:
            st.write('Your saved evidence is retained. A previous recommendation is not current while new evidence is being checked.'
                if run['lifecycle'] == 'OPEN' else 'Your decision and evidence have been saved.')
        else:
            for reason in view['reasons']:
                st.write(finding_reason(reason))
            st.divider()
            st.caption('YOUR REQUIRED CHECKS')
            readings = {r['Field']: r['Extracted reading'] for r in assessment_rows(current)}
            for finding in run['current_result']['findings']:
                if finding.get('importance') == 'optional':
                    continue
                label = finding.get('label', finding['field'])
                if finding['field'] == 'battery_capacity_pct':
                    label = 'Battery health ≥ ' + str(finding['target']).removesuffix('.0') + '%'
                elif finding['field'] == 'visible_crack' and finding.get('target') is False:
                    label = 'No visible screen cracks'
                a, b = st.columns([3, 1])
                a.write(label)
                b.write('Conflict' if finding['evidence_status'] == 'CONFLICTING' else
                    {'MET': 'Passed', 'UNMET': 'Not met', 'UNKNOWN': 'Pending'}[finding['requirement_status']])
                if finding['field'] == 'battery_capacity_pct':
                    declared, observed = finding.get('declared_value'), finding.get('observed_value')
                    st.caption('Seller: ' + (str(declared).removesuffix('.0') + '%' if declared is not None else 'Not provided')
                        + ' · Image observation: ' + readings.get(finding['label'], 'Not provided'))
        if run.get('waiting_parties') and run['lifecycle'] == 'OPEN':
            waiting = list(dict.fromkeys({'seller_reply': 'seller evidence', 'screen_review': 'your screen check',
                'purchase_decision': 'your purchase decision', 'manual_send': 'automatic message delivery' if view.get('automatic') else 'seller contact'}
                .get(t['kind'], t['title']) for t in run['pending_tasks']))
            st.caption('Waiting on: ' + ', '.join(waiting))
    with right, st.container(border=True, key='purchase_action'):
        st.caption('YOUR NEXT STEP')
        st.subheader(view['next_step'])
        confirmation = st.session_state.get('confirm_decision_' + run_id)
        if run['lifecycle'] != 'OPEN':
            with st.expander('Reopen task'):
                if st.button('Reopen this purchase task', key='reopen_' + run_id):
                    call('POST', '/agent/runs/' + run_id + '/decision', action(run, decision='reopen'))
                    st.rerun()
        elif confirmation:
            st.write('Record this ' + ('simulated ' if current['is_simulated'] else '') + 'task as ' + confirmation + '?')
            st.caption('This records your decision. It does not place an order or payment.')
            if st.button('Confirm decision', type='primary', key='confirm_' + run_id):
                call('POST', '/agent/runs/' + run_id + '/decision', action(run, decision=confirmation))
                st.session_state.pop('confirm_decision_' + run_id, None)
                st.rerun()
            if st.button('Go back', key='back_' + run_id):
                st.session_state.pop('confirm_decision_' + run_id, None)
                st.rerun()
        elif not view['fresh']:
            if run['phase'] == 'NEEDS_RETRY':
                if st.button('Retry automatic checks', type='primary', key='retry_' + run_id):
                    call('POST', '/agent/runs', {'tracker_id': tracker_id, 'event_id': uuid4().hex})
                    st.rerun()
            else:
                st.write('The agent will update this page automatically.')
        else:
            task_action(run, current, view, messaging)
        if messaging.get('last_error'):
            st.warning('Message processing needs attention. Saved messages have been retained.')
        if messaging.get('media_warnings'):
            st.warning('Some seller attachments need manual review and have not been used as verified evidence.')
        if budget.get('exhausted'):
            st.warning('The trial model allowance is used up. Evidence remains saved; unavailable semantic checks stay unverified.')
    with st.expander('Add a seller reply or new evidence'):
        if messaging['mode'] == 'mock':
            st.caption('Simulated replies are collected automatically. You can also add extra evidence here.')
        elif messaging['mode'] == 'live':
            st.caption('eBay replies are collected automatically. You can also add extra evidence here.')
        evidence_form(run, current)
    with st.expander('Activity & technical details'):
        st.write({'phase': run['phase'], 'result_fresh': run['result_fresh'], 'model_calls': run['model_calls'],
            'planner': (run.get('current_result') or {}).get('planner'), 'model_budget': budget,
            'messaging_status': messaging['status'], 'real_platform_send': messaging['real_platform_send']})
        for event in messaging.get('events', []):
            st.write(event['kind'].replace('_', ' ').capitalize(), '·', event['at'])
            if event.get('text'):
                st.text(event['text'])
        if st.button('Load saved execution trace', key='trace_' + run_id):
            st.json(call('GET', '/agent/runs/' + run_id + '/trace'))
