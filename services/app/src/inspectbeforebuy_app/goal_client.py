import os

import httpx
import streamlit as st


@st.cache_resource(show_spinner=False)
def client():
    return httpx.Client(timeout=70, trust_env=False, limits=httpx.Limits(max_connections=20, max_keepalive_connections=10))


def headers():
    values = {}
    assertion = st.context.headers.get('X-Goog-Iap-Jwt-Assertion')
    if assertion:
        values['X-Goog-Iap-Jwt-Assertion'] = assertion
    elif st.session_state.get('goal_access_token'):
        values['Authorization'] = 'Bearer ' + st.session_state['goal_access_token']
        values['X-IBB-User-Token'] = st.session_state['goal_access_token']
    if os.getenv('IBB_GOAL_API_IAM') == '1':
        @st.cache_data(ttl=1800, show_spinner=False)
        def identity_token(audience):
            response = httpx.get('http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity',
                params={'audience': audience}, headers={'Metadata-Flavor': 'Google'}, timeout=5, trust_env=False)
            response.raise_for_status()
            return response.text
        values['Authorization'] = 'Bearer ' + identity_token(os.environ['API_URL'].rstrip('/'))
    return values


def call(method, path, body=None):
    response = client().request(method, os.getenv('API_URL', 'http://127.0.0.1:8000').rstrip('/') + path,
        json=body, headers=headers())
    response.raise_for_status()
    changed = path.startswith('/v1/goals') and not path.endswith(('/handoff','/comparison')) or path == '/v1/input/commit'
    if method != 'GET' and changed:
        st.session_state.pop('goal_workspace_cache', None)
        st.session_state.pop('goal_listing_cache', None)
        st.session_state.pop('goal_sidebar_cache', None)
    return response.json()
