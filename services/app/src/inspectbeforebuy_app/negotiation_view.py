from decimal import Decimal
import re
from uuid import uuid4

import streamlit as st

from .goal_client import call


def render(goal, candidate):
    state = candidate.get('negotiation_summary') or {}
    path = '/v1/goals/' + goal['goal_id'] + '/candidates/' + candidate['candidate_id']
    with st.expander('Price discussion', expanded=bool(state)):
        if state:
            st.write(state['advice'])
            if state.get('seller_quote'):
                st.text('Seller: ' + state['seller_quote'])
            if state.get('quoted_item_minor') is not None:
                st.caption('Seller quoted item price: USD ' + format(Decimal(state['quoted_item_minor']) / 100, '.2f') + ', before shipping and tax.')
            task = state.get('pending_task')
            if task:
                st.code(task['text'], language=None, wrap_lines=True)
                if st.session_state.get('goal_seller_send_enabled') and goal['lifecycle'] == 'OPEN':
                    confirmed = st.checkbox('Send this exact price proposal to this seller', key='approve_' + task['task_id'])
                    if st.button('Send approved proposal', disabled=not confirmed, key='send_' + task['task_id']):
                        call('POST', path + '/messages', {'event_id': uuid4().hex, 'expected_revision': goal['revision'],
                            'task_id': task['task_id'], 'text': task['text'], 'confirmed': True})
                        st.rerun()
                else:
                    st.caption('Connect your buyer account to send this proposal and receive the seller’s response.')
            if state.get('scope_current') and state.get('status') in ('DRAFT_READY', 'AWAITING_REPLY', 'NEEDS_REVIEW') and goal['lifecycle'] == 'OPEN':
                if st.button('End price discussion', key='end_price_' + candidate['candidate_id']):
                    call('POST', path + '/negotiation', {'event_id': uuid4().hex, 'expected_revision': goal['revision'], 'action': 'cancel'})
                    st.rerun()
        if goal['lifecycle'] != 'OPEN' or state.get('scope_current'):
            return
        facts = (candidate.get('snapshot') or {}).get('item', {}).get('listing_facts') or {}
        if facts.get('sale_type') != 'fixed_price' or (facts.get('item_price') or {}).get('currency') != 'USD':
            st.caption('Price proposals require a current fixed-price listing in USD.')
            return
        st.caption('Set item prices before shipping and tax. Each proposal needs your approval. The discussion ends after a firm price, an acceptable price, a rejection or your round limit.')
        with st.form('price_offer_' + candidate['candidate_id']):
            offer = st.text_input('First item price offer in USD', placeholder='140.00')
            ceiling = st.text_input('Highest item price you would pay in USD', placeholder='150.00')
            rounds = st.selectbox('Maximum price proposals', [1, 2, 3], index=1)
            prepare = st.form_submit_button('Prepare price proposal')
        if prepare:
            if not all(re.fullmatch(r'\d+(?:\.\d{1,2})?', value.strip()) for value in (offer, ceiling)):
                st.warning('Enter both prices in USD with at most two decimal places.')
                return
            call('POST', path + '/negotiation', {'event_id': uuid4().hex, 'expected_revision': goal['revision'],
                'offer_item_minor': int(Decimal(offer.strip()) * 100), 'max_item_minor': int(Decimal(ceiling.strip()) * 100), 'max_rounds': rounds})
            st.rerun()
