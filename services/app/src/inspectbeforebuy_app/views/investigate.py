from uuid import uuid4

import streamlit as st

from inspectbeforebuy_app.investigation_view import presentation
from inspectbeforebuy_app.ui import call, go, guarded


@st.fragment(run_every='5s')
def detail(identity):
    runtime = call('GET', '/runtime/status')
    if runtime.get('enabled'):
        if not runtime['worker']['healthy']:
            st.error('Background processing is unavailable. Saved results remain available; new evidence may wait for recovery.')
        if not runtime['maintenance_healthy'] or not runtime['backup_healthy']:
            st.warning('Automatic backup needs attention. Your current data remains saved locally.')
        if runtime['recovery_hold']:
            st.warning('This workspace was restored from backup. Automatic execution is paused for review.')
    record = call('GET', '/investigations/' + identity)
    view = presentation(record)
    st.header(record['product']['title'])
    st.caption(record['intent']['use'])
    if record['product']['attributes'].get('selected_variant'):
        st.caption('Selected option: ' + record['product']['attributes']['selected_variant'])
    if record['product'].get('listing_url'):
        st.link_button('View on eBay', record['product']['listing_url'])
    if record['is_simulated']:
        st.caption('Simulated product scenario · No real seller contact or payment')
    if record.get('execution_origin') == 'fixture':
        st.caption('Deterministic test model · Not a real model evaluation')
    if record['lifecycle'] == 'PURCHASED':
        st.success('Purchase recorded. This app did not place an order or make a payment.')
    elif record['lifecycle'] == 'DECLINED':
        st.info('You stopped considering this product. Your decision is saved.')
    left, right = st.columns([1.6, 1])
    with left, st.container(border=True):
        st.caption('PURCHASE RECOMMENDATION')
        st.subheader(view['recommendation'])
        for check in view['reasons']:
            st.write(check['question'])
            for answer in check.get('answers', []):
                st.text(answer)
            st.caption(check['why_material'])
            if check.get('evidence_status') == 'CONFLICTING':
                st.warning('The available evidence conflicts.')
        if not record.get('result_fresh'):
            st.caption('Previous results remain saved and are not current while this investigation is incomplete.'
                if record.get('result') else 'No purchase recommendation has been produced for this investigation.')
    with right, st.container(border=True):
        st.caption('YOUR NEXT STEP')
        st.subheader(view['next_step'])
        if record['status'] == 'RESPONSE_INCOMPLETE':
            st.caption('The analysis response was incomplete. No partial facts were used and no seller question was sent. Saved drafts remain unsent.')
            if record['lifecycle'] == 'OPEN' and record.get('response_retry_remaining', 0) and not record.get('paused'):
                st.caption('Retrying uses one request from the remaining allowance.')
                if st.button('Retry analysis', key='research_retry_' + identity):
                    call('POST', '/investigations/' + identity + '/resume', {'expected_revision': record['revision'], 'event_id': uuid4().hex})
                    st.rerun()
        if record['lifecycle'] == 'OPEN' and record['status'] == 'NEEDS_CONTINUATION' and not record.get('paused'):
            st.caption('The next round keeps the same saved investigation and remaining request budget.')
            if st.button('Continue investigation', key='research_continue_' + identity):
                call('POST', '/investigations/' + identity + '/resume', {'expected_revision': record['revision'], 'event_id': uuid4().hex})
                st.rerun()
        task = view['task']
        if view.get('draft_preview'):
            st.caption('Saved draft for review. Research is incomplete; sending is not enabled.')
            st.text(view['draft_preview']['text'])
        if task:
            st.text(task['text'])
            if task['kind'] == 'seller_contact':
                messaging = call('GET', '/investigations/' + identity + '/messages')
                if record['is_simulated'] and messaging.get('simulation_enabled'):
                    scenarios = ['purchase', 'decline', 'conflict']
                    scenario = st.selectbox('Simulated seller scenario', scenarios,
                        index=scenarios.index(messaging.get('scenario') or 'purchase'), disabled=bool(messaging.get('scenario')),
                        key='research_simulation_' + task['task_id'])
                    approve = st.checkbox('I approve this simulated question', key='research_sim_consent_' + task['task_id'])
                    if st.button('Send simulated question', disabled=not approve, key='research_sim_send_' + task['task_id']):
                        call('POST', '/investigations/' + identity + '/messages/simulate', {
                            'expected_revision': record['revision'], 'task_id': task['task_id'], 'confirmation': True, 'scenario': scenario})
                        st.rerun()
                elif messaging['production_enabled'] and record.get('ebay_source') and not record['is_simulated']:
                    st.caption('Recipient: ' + record['ebay_source']['seller'] + ' · One question only')
                    approve = st.checkbox('I approve sending exactly this question', key='research_consent_' + task['task_id'])
                    if st.button('Send this question', disabled=not approve, key='research_send_' + task['task_id']):
                        call('POST', '/investigations/' + identity + '/messages/enable', {
                            'expected_revision': record['revision'], 'task_id': task['task_id'], 'confirmation': True})
                        st.rerun()
                else:
                    st.caption('This is an unsent draft. Automatic seller contact is not enabled for this investigation.')
            else:
                choice = st.selectbox('Your observation', task['choices'], index=None, key='research_human_' + task['task_id'])
                if st.button('Save observation', disabled=choice is None, key='research_save_' + task['task_id']):
                    call('POST', '/investigations/' + identity + '/human-response', {
                        'expected_revision': record['revision'], 'event_id': uuid4().hex, 'task_id': task['task_id'], 'choice': choice})
                    st.rerun()
        if view['purchase_allowed']:
            st.caption('Record your decision here after buying on eBay. This app does not place an order.')
            if st.button('Mark as purchased', key='research_purchased_' + identity):
                call('POST', '/investigations/' + identity + '/decision', {'expected_revision': record['revision'], 'decision': 'purchased'})
                st.rerun()
        if record['lifecycle'] == 'OPEN' and st.button('Stop considering this product', key='research_stop_' + identity):
            call('POST', '/investigations/' + identity + '/decision', {'expected_revision': record['revision'], 'decision': 'declined'})
            st.rerun()
    with st.expander('Why these checks and what supports them'):
        for check in record['checks'].values():
            st.write(check['question'])
            st.caption(check['why_material'] + ' · ' + check.get('requirement_status', 'UNKNOWN'))
        for source in record['sources'].values():
            st.write(source.get('title') or 'Read source')
            st.caption(source['url'])
            if source.get('evidence_scope') == 'community_anecdote':
                st.caption('Community experience. Verify the actual item separately. Comments cover the loaded subset.')
            st.text(source['text'][:1500])
        for assumption in record['assumptions'].values():
            st.write('Assumption: ' + assumption['text'])
    if record['lifecycle'] == 'OPEN':
        with st.expander('Add a seller reply or new evidence'):
            with st.form('research_evidence_' + identity):
                text = st.text_area('Seller reply or evidence note')
                submit = st.form_submit_button('Save and investigate again')
            if submit and text.strip():
                event = uuid4().hex
                call('POST', '/investigations/' + identity + '/evidence', {'event_id': event,
                    'expected_revision': record['revision'], 'evidence': [{'evidence_id': 'note_' + event,
                        'attribute': 'seller_reply', 'value': None, 'text': text, 'kind': 'seller_statement',
                        'subject': record['product']['subject'], 'time': 'unknown', 'certainty': 'unknown'}]})
                st.rerun()
    with st.expander('Activity and technical details'):
        st.write({'investigation_status': record['status'], 'engine': record['engine_version'], 'last_error': record.get('last_error')})
        if record['lifecycle'] == 'OPEN' and st.button('Resume investigation' if record.get('paused') else 'Pause investigation', key='research_pause_' + identity):
            call('POST', '/investigations/' + identity + '/pause', {'expected_revision': record['revision'], 'paused': not record.get('paused', False)})
            st.rerun()
        if st.button('Load saved investigation trace', key='research_trace_' + identity):
            st.json(call('GET', '/investigations/' + identity + '/trace'))


@guarded
def page():
    st.session_state['current_page'] = 'investigate'
    identity = st.query_params.get('case_id')
    if identity:
        detail(identity)
        return
    st.header('Investigate a product')
    st.caption('The same purchase assistant investigates phones, cameras, computers and other products. Tell it what you need.')
    capability = call('GET', '/investigations/capabilities')
    if not capability['model']['configured']:
        st.info('The investigation model is not enabled. You can save a task; intelligent research will remain incomplete.')
    if not capability['sources']['search_web']:
        st.caption('Web search is not connected. Available knowledge and supplied sources can still be investigated.')
    with st.form('new_investigation'):
        url = st.text_input('eBay listing URL (optional)')
        title = st.text_input('Product name (for a manual example)')
        model = st.text_input('Model (optional)')
        use = st.text_area('What will you use it for, and what matters to you?')
        simulated = st.checkbox('This manual entry is a simulated example', value=True)
        submit = st.form_submit_button('Start investigation')
    if submit:
        if not use.strip() or not url.strip() and not title.strip():
            st.warning('Add the product and your intended use.')
        else:
            event = uuid4().hex
            result = call('POST', '/investigations/ebay' if url.strip() else '/investigations',
                {'url': url, 'event_id': event, 'intent': {'use': use, 'requirements': []}} if url.strip() else
                {'product': {'title': title, 'model': model, 'subject': 'manual_' + event, 'description': title},
                 'intent': {'use': use, 'requirements': []}, 'is_simulated': simulated, 'event_id': event})
            go('investigate', case_id=result['case_id'])
    for record in call('GET', '/investigations'):
        with st.container(border=True):
            if st.button(record['product']['title'], key='open_research_' + record['case_id']):
                go('investigate', case_id=record['case_id'])
            st.caption(presentation(record)['recommendation'])


page()
