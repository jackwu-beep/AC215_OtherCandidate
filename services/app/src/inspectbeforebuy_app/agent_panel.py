"""Purchase-task UI: automatic evidence work first, consolidated buyer actions."""
import base64
from uuid import uuid4

import streamlit as st

from .ui import API, action, call
from .request_view import current_request


def purchase_panel(record):
    tracker_id = record['tracker_id']
    run = call('GET', '/agent/trackers/' + tracker_id)
    st.subheader('Purchase assistant')
    if not run:
        if st.button('Start automatic assessment', key='agent_start_' + tracker_id):
            call('POST', '/agent/runs', {'tracker_id': tracker_id, 'event_id': uuid4().hex})
            st.rerun()
        return
    _task(run['run_id'], tracker_id, record['revision'])


@st.fragment(run_every='3s')
def _task(run_id, tracker_id, shown_revision):
    run = call('GET', '/agent/runs/' + run_id)
    current = call('GET', '/trackers/' + tracker_id)
    if current['revision'] != shown_revision:
        st.rerun()
    if run['lifecycle'] != 'OPEN':
        st.success('Purchase task closed: ' + run['lifecycle'].lower())
        if st.button('Reopen this purchase task', key='reopen_' + run_id):
            call('POST', '/agent/runs/' + run_id + '/decision', action(run, decision='reopen'))
            st.rerun()
        return
    phase = run['phase']
    result = run.get('current_result')
    if phase in ('QUEUED', 'RUNNING'):
        st.info('Checking the latest evidence…' if phase == 'RUNNING' else 'Update queued for the assessment worker.')
    elif phase == 'NEEDS_RETRY':
        st.warning('Automatic processing could not finish. Saved evidence is retained.')
        if st.button('Retry automatic checks', key='agent_retry_' + run_id):
            call('POST', '/agent/runs', {'tracker_id': tracker_id, 'event_id': uuid4().hex})
            st.rerun()
    if result:
        if run['result_fresh']:
            {'SUITABLE': st.success, 'UNSUITABLE': st.warning, 'INSUFFICIENTLY_VERIFIED': st.info}[result['suitability']](
                {'SUITABLE': 'Meets your required checks — ready for your decision.',
                 'UNSUITABLE': 'This listing falls short of your required checks.',
                 'INSUFFICIENTLY_VERIFIED': 'Some required evidence is still being collected.'}[result['suitability']])
        else:
            st.warning('New evidence received. The previous recommendation is awaiting an update.')
        st.caption('Latest result: ' + result['as_of'] + ' · ' + result['planner']['mode'].replace('_', ' '))
    if run['waiting_parties']:
        st.caption('Pending: ' + ', '.join(run['waiting_parties']) + '. New replies update this task automatically.')

    if run['result_fresh']:
        for task in run['pending_tasks']:
            if task['kind'] == 'manual_send':
                active = current_request(current)
                if active is None or active['request_id'] != task['request_id']:
                    continue
                with st.container(border=True):
                    st.write(task['title'])
                    st.code(task['text'], language=None)
                    st.caption('Send this prepared message in the seller conversation, then record it here.')
                    label = 'Record simulated send' if current['is_simulated'] else 'I sent this message'
                    if st.button(label, key='send_' + task['task_id']):
                        call('POST', '/trackers/' + tracker_id + '/sent', action(current,
                             request_id=task['request_id'], mode='simulation' if current['is_simulated'] else 'manual', confirmation=True))
                        st.rerun()
            elif task['kind'] == 'screen_review':
                with st.container(border=True):
                    st.write(task['title'])
                    st.image(API + '/trackers/' + tracker_id + '/images/' + task['image_id'], width=360)
                    st.caption('Choose “I cannot determine this” if the photo does not show a clear, complete phone front.')
                    choice = st.selectbox('What can you see in the complete front image?',
                        ['cannot_judge', 'no_crack', 'crack'], key='review_choice_' + task['task_id'],
                        format_func=lambda v: {'cannot_judge': 'I cannot determine this', 'no_crack': 'I reviewed the whole front and see no cracks', 'crack': 'I can see a crack'}[v])
                    if st.button('Record this visual check', key='review_' + task['task_id']):
                        call('POST', '/agent/runs/' + run_id + '/human-response', action(current, task_id=task['task_id'], choice=choice))
                        st.rerun()
            elif task['kind'] == 'seller_reply':
                st.write('Waiting for seller evidence: ' + ', '.join(task['fields']).replace('_', ' '))

    with st.expander('Add a seller reply or new evidence', expanded=any(t['kind'] == 'seller_reply' for t in run['pending_tasks'])):
        with st.form('agent_evidence_' + run_id, clear_on_submit=True):
            message = st.text_area('Seller message', key='agent_message_' + run_id)
            photos = st.file_uploader('Seller photos for this listing (up to two)', type=['png', 'jpg', 'jpeg'],
                                      accept_multiple_files=True, key='agent_photos_' + run_id)
            submit = st.form_submit_button('Save evidence and update assessment')
        if submit:
            if not message.strip() and not photos:
                st.warning('Add a message or photo.')
            elif len(photos) > 2:
                st.warning('Attach at most two photos per update.')
            else:
                request = next((t['request_id'] for t in run['pending_tasks'] if t['kind'] == 'seller_reply'), None)
                body = action(current, message=message, request_id=request,
                    images=[{'data_base64': base64.b64encode(p.getvalue()).decode(), 'view': 'other',
                             'association': 'unknown'} for p in photos])
                call('POST', '/agent/runs/' + run_id + '/evidence', body)
                st.rerun()

    with st.expander('Finish this purchase task'):
        outcome = st.selectbox('Your decision', ['purchased', 'declined', 'cancelled'], key='decision_' + run_id,
                               format_func=lambda v: {'purchased': 'I completed the purchase', 'declined': 'I decided not to buy', 'cancelled': 'Cancel this task'}[v])
        if st.button('Record decision and close task', key='close_' + run_id):
            call('POST', '/agent/runs/' + run_id + '/decision', action(run, decision=outcome))
            st.rerun()
    with st.expander('Agent activity and evidence trace'):
        st.write({'phase': phase, 'executions': len(run['executions']), 'model_calls': run['model_calls'],
                  'reserved_model_budget_usd': run['reserved_cost_usd']})
        if st.button('Load saved execution trace', key='trace_' + run_id):
            st.json(call('GET', '/agent/runs/' + run_id + '/trace'))
