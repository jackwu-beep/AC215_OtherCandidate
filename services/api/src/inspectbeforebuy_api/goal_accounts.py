import hashlib
import json
import os
import secrets
import time
from urllib.parse import urlencode

import httpx

from .ebay_oauth import BuyerOAuth, SCOPES
from .messaging import EbayMessageClient
from .tracking_store import Conflict


class GoalAccounts:
    def __init__(self, store, *, oauth=None, key=None, clock=time.time):
        self.store, self.oauth, self.clock = store, oauth or BuyerOAuth(store.root), clock
        self.key = key or os.getenv('IBB_GOAL_ACCOUNT_KEY', '')
        with store.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS purchase_goal_accounts(owner_id TEXT PRIMARY KEY,version INTEGER NOT NULL,lease_until REAL NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL)')

    def cipher(self):
        if not self.key:
            raise ValueError('owner_account_encryption_key_required')
        from cryptography.fernet import Fernet
        return Fernet(self.key.encode() if isinstance(self.key, str) else self.key)

    def read(self, db, owner):
        row = db.execute('SELECT version,lease_until,status,payload FROM purchase_goal_accounts WHERE owner_id=?', (owner,)).fetchone()
        if not row:
            return 0, 0, 'DISCONNECTED', {}
        try:
            value = json.loads(self.cipher().decrypt(row[3].encode()))
            if value.pop('_owner') != owner or value.pop('_application') != self.oauth.fingerprint or value.pop('_environment') != self.oauth.settings.environment:
                raise ValueError()
        except Exception:
            raise ValueError('owner_account_binding_or_key_invalid') from None
        return row[0], row[1], row[2], value

    def write(self, db, owner, version, status, data, lease=0):
        sealed = self.cipher().encrypt(json.dumps({**data, '_owner': owner, '_application': self.oauth.fingerprint, '_environment': self.oauth.settings.environment}).encode()).decode()
        db.execute('INSERT INTO purchase_goal_accounts VALUES(?,?,?,?,?) ON CONFLICT(owner_id) DO UPDATE SET version=excluded.version,lease_until=excluded.lease_until,status=excluded.status,payload=excluded.payload',
            (owner, version, lease, status, sealed))

    def status(self, owner):
        with self.store.connect() as db:
            version, lease, state, data = self.read(db, owner)
        return {'configured': bool(self.key and self.oauth.settings.configured), 'state': state,
            'connected': state == 'READY' and bool(data.get('verified_at')), 'buyer': data.get('buyer'), 'version': version}

    def begin(self, owner):
        redirect = os.getenv('EBAY_REDIRECT_URI', '')
        if not redirect or not self.oauth.settings.configured:
            raise ValueError('owner_oauth_application_and_registered_redirect_required')
        state = secrets.token_urlsafe(32)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); db.lock('goal-account', owner)
            version, lease, status, data = self.read(db, owner)
            if lease > self.clock():
                raise Conflict('owner_account_operation_in_progress')
            data.update(state_hash=hashlib.sha256(state.encode()).hexdigest(), state_until=self.clock() + 600, redirect=redirect)
            self.write(db, owner, version + 1, status, data)
        origin = 'https://auth.ebay.com' if self.oauth.settings.environment == 'production' else 'https://auth.sandbox.ebay.com'
        return {'url': origin + '/oauth2/authorize?' + urlencode({'client_id': self.oauth.settings.client_id,
            'redirect_uri': redirect, 'response_type': 'code', 'scope': ' '.join(SCOPES), 'state': state})}

    def complete(self, owner, code, state):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); db.lock('goal-account', owner)
            version, lease, status, data = self.read(db, owner)
            if lease > self.clock() or data.get('state_until', 0) < self.clock() or not secrets.compare_digest(data.get('state_hash', ''), hashlib.sha256(state.encode()).hexdigest()):
                raise ValueError('owner_oauth_state_invalid_or_expired')
            redirect = data['redirect']
            version += 1
            self.write(db, owner, version, 'AUTHORIZING', {}, self.clock() + 60)
        return self.grant(owner, version, {'grant_type': 'authorization_code', 'code': code, 'redirect_uri': redirect}, {})

    def grant(self, owner, version, payload, previous):
        try:
            grant = self.oauth.token_request(payload)
            if not grant.get('refresh_token') and not previous.get('refresh_token'):
                raise ValueError('owner_refresh_token_required')
            data = {**previous, 'access_token': grant['access_token'], 'refresh_token': grant.get('refresh_token') or previous['refresh_token'],
                'expires_at': self.clock() + grant['expires_in']}
        except Exception:
            with self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE'); db.lock('goal-account', owner)
                if self.read(db, owner)[0] == version:
                    self.write(db, owner, version + 1, 'RECONNECT_REQUIRED', {})
            raise ValueError('owner_oauth_grant_failed_reconnect_required') from None
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); db.lock('goal-account', owner)
            if self.read(db, owner)[0] != version:
                raise Conflict('owner_account_changed')
            self.write(db, owner, version + 1, 'READY', data)
        return self.status(owner)

    def token(self, owner):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); db.lock('goal-account', owner)
            version, lease, status, data = self.read(db, owner)
            if status != 'READY':
                raise Conflict('owner_account_not_ready_reconnect_if_interrupted')
            if data.get('access_token') and data.get('expires_at', 0) > self.clock() + 60:
                return data['access_token']
            if lease > self.clock():
                raise Conflict('owner_account_refresh_in_progress')
            version += 1
            self.write(db, owner, version, 'REFRESHING', data, self.clock() + 60)
        self.grant(owner, version, {'grant_type': 'refresh_token', 'refresh_token': data['refresh_token'], 'scope': ' '.join(SCOPES)}, data)
        return self.token(owner)

    def client(self, owner):
        return EbayMessageClient(lambda: self.token(owner), transport=self.oauth.transport, origin=self.oauth.settings.origin + '/commerce/message/v1')

    def verify(self, owner, source):
        token = self.token(owner)
        self.client(owner).request('GET', '/conversation', params={'conversation_type': 'FROM_MEMBERS', 'limit': 1,
            'reference_id': source['listing_id'], 'reference_type': 'LISTING', 'other_party_username': source['seller']})
        origin = 'https://apiz.ebay.com' if self.oauth.settings.environment == 'production' else 'https://apiz.sandbox.ebay.com'
        with httpx.Client(timeout=20, trust_env=False, transport=self.oauth.transport) as client:
            response = client.get(origin + '/commerce/identity/v1/user/', headers={'Authorization': 'Bearer ' + token})
            response.raise_for_status()
            username = response.json().get('username')
        if not isinstance(username, str) or username.casefold() == source['seller'].casefold():
            raise ValueError('owner_identity_or_seller_invalid')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); db.lock('goal-account', owner)
            version, lease, status, data = self.read(db, owner)
            if status != 'READY' or data.get('access_token') != token:
                raise Conflict('owner_account_changed_during_verification')
            data.update(buyer=username, verified_at=self.clock())
            self.write(db, owner, version + 1, status, data)
        return self.status(owner)
