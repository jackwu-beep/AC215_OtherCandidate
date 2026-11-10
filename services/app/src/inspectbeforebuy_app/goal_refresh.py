import hashlib
import json
import time

import streamlit as st

from . import goal_client
from .ui import guarded


def signature(goal):
    fields = ('lifecycle','requirements_revision','title','request','category','budget_scope','recommendations',
        'condition_labels','condition_warnings','last_error','quota_wait','intent','deadline_at','model_requests_remaining',
        'allowances','value_priorities','search_query','search_conditions','purchase_notes','final_summary','deadline_summary')
    candidate_fields = ('candidate_id','title','status','active_step','queued_step','result','result_fresh',
        'result_invalidated','display_group','display_item','marketplace_url','listing_assessment','user_feedback','decision_summary',
        'near_match_options','accepted_exceptions','investigation_summary','snapshot','analysis_reason','failure_reason')
    value = {key: goal.get(key) for key in fields}
    candidates=[]
    for candidate in goal.get('candidates',[]):
        row={key:candidate.get(key) for key in candidate_fields}
        if row['investigation_summary']:
            row['investigation_summary']={k:v for k,v in row['investigation_summary'].items() if k!='revision'}
        if row['snapshot']:
            row['snapshot']={'item':row['snapshot'].get('item')}
        if row['listing_assessment']:
            row['listing_assessment']={k:v for k,v in row['listing_assessment'].items() if k not in ('snapshot_sha256','read_at')}
        candidates.append(row)
    value['candidates'] = sorted(candidates,key=lambda c:c['candidate_id'])
    value['progress'] = {k: v for k,v in goal.get('progress', {}).items() if k != 'last_progress_at'}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',',':')).encode()).hexdigest()


def remember(goal):
    st.session_state['goal_workspace_cache'] = {'owner': st.session_state.get('goal_owner'),
        'goal': goal, 'signature': signature(goal), 'checked_at': time.monotonic()}


def load(identity):
    cached = st.session_state.get('goal_workspace_cache')
    if not cached or cached['owner'] != st.session_state.get('goal_owner') or cached['goal']['goal_id'] != identity:
        remember(goal_client.call('GET', '/v1/goals/' + identity))
    return st.session_state['goal_workspace_cache']['goal']


def select_listing(identity, candidate_id, focus='findings'):
    st.session_state['goal_open_listing'] = {'goal_id': identity, 'candidate_id': candidate_id, 'focus': focus}
    st.session_state.pop('goal_listing_cache', None)


def close_listing():
    st.session_state.pop('goal_open_listing', None)
    st.session_state.pop('goal_listing_cache', None)
    st.session_state.pop('goal_workspace_cache', None)


def close_editor():
    st.session_state.pop('goal_editing_conditions',None)


def stable_order(goal, previous):
    candidates = {c['candidate_id']: c for c in goal['candidates'] if c.get('display_group','candidate') == 'candidate'}
    identities = list(dict.fromkeys([*previous, *candidates]))
    return [candidates[i] for i in identities if i in candidates], identities


@st.fragment(run_every='5s')
@guarded
def poll(identity):
    if st.session_state.get('goal_open_listing') or st.session_state.get('goal_editing_conditions'):
        return
    previous = st.session_state.get('goal_workspace_cache')
    if previous and time.monotonic() - previous['checked_at'] < 4:
        return
    goal = goal_client.call('GET', '/v1/goals/' + identity)
    remember(goal)
    if not previous or previous['signature'] != st.session_state['goal_workspace_cache']['signature']:
        st.rerun()
