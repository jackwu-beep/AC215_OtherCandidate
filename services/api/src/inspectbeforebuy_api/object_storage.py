"""Immutable, content-addressed local/GCS bytes. No domain writes happen here."""
import hashlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
from urllib.parse import quote

import httpx


class ArtifactError(ValueError):
    pass


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def validate_digest(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value):
        raise ArtifactError('invalid_artifact_digest')
    return value


def verified(raw, reference):
    if len(raw) != reference['size_bytes'] or digest(raw) != reference['sha256']:
        raise ArtifactError('artifact_integrity_mismatch')
    return raw


def install_local(path, raw):
    """Readers see either the previous complete file or the new complete file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != raw:
            raise ArtifactError('content_addressed_file_changed')
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        with temporary.open('wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        # Hard-link is atomic create-if-absent; concurrent writers never replace
        # another worker's object or expose a partly written file.
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != raw:
                raise ArtifactError('content_addressed_file_changed')
    finally:
        temporary.unlink(missing_ok=True)


class LocalObjects:
    backend = 'local'

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, raw):
        sha = digest(raw)
        install_local(self.root / sha, raw)
        return {'backend': self.backend, 'key': sha, 'generation': sha,
                'sha256': sha, 'size_bytes': len(raw)}

    def read(self, reference):
        key = validate_digest(reference['sha256'])
        if reference['key'] != key or reference['generation'] != key:
            raise ArtifactError('invalid_local_artifact_reference')
        return verified((self.root / key).read_bytes(), reference)

    def list(self):
        for path in self.root.iterdir():
            if path.is_file() and re.fullmatch(r'[0-9a-f]{64}', path.name):
                yield {'backend': self.backend, 'key': path.name, 'generation': path.name,
                       'sha256': path.name, 'size_bytes': path.stat().st_size,
                       'created_epoch': path.stat().st_mtime}


class GoogleToken:
    """Cloud workload identity, or native Cloud SDK application-default auth."""
    def __init__(self, mode='metadata', *, transport=None, account='', command='gcloud', credential_file='', quota_project=''):
        if mode not in ('metadata', 'gcloud', 'gcloud_user', 'adc'):
            raise ArtifactError('unsupported_gcs_auth_mode')
        self.mode, self.token, self.expires = mode, '', 0
        self.transport = transport
        self.account, self.command = account, command
        self.credential_file, self.quota_project = credential_file, quota_project
        self.lock = threading.Lock()

    def _service_account(self, info):
        if info.get('token_uri') != 'https://oauth2.googleapis.com/token' or info.get('universe_domain', 'googleapis.com') != 'googleapis.com':
            raise ArtifactError('google_oauth_endpoint_rejected')
        try:
            from google.oauth2 import service_account
        except ImportError as error:
            raise ArtifactError('google_auth_add_on_required') from error
        try:
            credentials = service_account.Credentials.from_service_account_info(info,
                scopes=['https://www.googleapis.com/auth/cloud-platform'],
                quota_project_id=self.quota_project or None)
            def request(url, method='GET', body=None, headers=None, timeout=20, **kwargs):
                if url != 'https://oauth2.googleapis.com/token':
                    raise ArtifactError('google_oauth_endpoint_rejected')
                with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                    response = client.request(method, url, content=body, headers=headers)
                return SimpleNamespace(status=response.status_code, data=response.content, headers=response.headers)
            credentials.refresh(request)
            expiry = credentials.expiry.replace(tzinfo=timezone.utc).timestamp()
            return credentials.token, expiry - time.time()
        except ArtifactError:
            raise
        except Exception as error:
            raise ArtifactError('google_service_account_auth_unavailable') from error

    def __call__(self):
        with self.lock:
            if self.token and self.expires > time.time() + 60:
                return self.token
            if self.mode in ('gcloud', 'gcloud_user'):
                try:
                    args = [self.command, 'auth']
                    if self.mode == 'gcloud':
                        args.append('application-default')
                    args.append('print-access-token')
                    if self.mode == 'gcloud_user' and self.account:
                        args.extend(['--account', self.account])
                    env = dict(os.environ, CLOUDSDK_CORE_DISABLE_FILE_LOGGING='1', CLOUDSDK_CORE_DISABLE_PROMPTS='1')
                    result = subprocess.run(args, capture_output=True, text=True, check=True, timeout=20, env=env)
                    token, lifetime = result.stdout.strip(), 300
                except (OSError, subprocess.SubprocessError) as error:
                    raise ArtifactError('gcs_application_default_auth_unavailable') from error
            elif self.mode == 'adc':
                try:
                    path = Path(self.credential_file or os.getenv('GOOGLE_APPLICATION_CREDENTIALS') or
                                Path.home() / '.config/gcloud/application_default_credentials.json')
                    credentials = json.loads(path.read_text())
                    if credentials.get('type') == 'service_account':
                        token, lifetime = self._service_account(credentials)
                    elif credentials.get('type') == 'authorized_user':
                        with httpx.Client(timeout=20, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                            response = client.post('https://oauth2.googleapis.com/token', data={
                                'grant_type': 'refresh_token', 'client_id': credentials['client_id'],
                                'client_secret': credentials['client_secret'], 'refresh_token': credentials['refresh_token']})
                        response.raise_for_status()
                        data = response.json()
                        token, lifetime = data['access_token'], int(data['expires_in'])
                    else:
                        raise ArtifactError('unsupported_adc_credential_type')
                except ArtifactError:
                    raise
                except (OSError, KeyError, ValueError, httpx.HTTPError) as error:
                    raise ArtifactError('gcs_application_default_auth_unavailable') from error
            else:
                try:
                    with httpx.Client(timeout=5, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                        response = client.get('http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token',
                                              headers={'Metadata-Flavor': 'Google'})
                    response.raise_for_status()
                    data = response.json()
                    token, lifetime = data['access_token'], int(data['expires_in'])
                except (httpx.HTTPError, ValueError, KeyError) as error:
                    raise ArtifactError('gcs_workload_identity_unavailable') from error
            if not token or '\n' in token or '\r' in token:
                raise ArtifactError('gcs_token_invalid')
            self.token, self.expires = token, time.time() + lifetime
            return token


class GCSObjects:
    backend = 'gcs'

    def __init__(self, bucket, prefix='inspectbeforebuy/runtime', *, token_provider=None, transport=None):
        if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]', bucket):
            raise ArtifactError('invalid_gcs_bucket')
        prefix = prefix.strip('/')
        if not prefix or any(part in ('', '.', '..') for part in prefix.split('/')):
            raise ArtifactError('invalid_gcs_prefix')
        self.bucket, self.prefix = bucket, prefix
        self.token_provider = token_provider or GoogleToken(os.getenv('GCS_AUTH_MODE', 'metadata'))
        self.transport = transport

    def _request(self, method, path, **kwargs):
        try:
            with httpx.Client(timeout=30, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                response = client.request(method, 'https://storage.googleapis.com' + path,
                    headers={'Authorization': 'Bearer ' + self.token_provider(),
                             'Content-Type': 'application/octet-stream'}, **kwargs)
        except httpx.HTTPError as error:
            raise ArtifactError('gcs_request_outcome_unknown') from error
        if response.status_code not in (200, 201, 204, 404, 412):
            raise ArtifactError('gcs_http_' + str(response.status_code))
        return response

    def _path(self, key):
        return '/storage/v1/b/' + quote(self.bucket, safe='') + '/o/' + quote(key, safe='')

    def _reference(self, data):
        try:
            key = data['name']
            sha = validate_digest(key.rsplit('/', 1)[-1])
            generation = str(data['generation'])
            size = int(data['size'])
        except (KeyError, TypeError, AttributeError, ValueError) as error:
            raise ArtifactError('invalid_gcs_object_metadata') from error
        if key != self.prefix + '/sha256/' + sha[:2] + '/' + sha:
            raise ArtifactError('unexpected_gcs_object_key')
        if not generation.isdigit() or int(generation) <= 0 or size < 0:
            raise ArtifactError('invalid_gcs_generation')
        return {'backend': self.backend, 'bucket': self.bucket, 'key': key, 'generation': generation,
                'sha256': sha, 'size_bytes': size}

    def put(self, raw):
        sha = digest(raw)
        key = self.prefix + '/sha256/' + sha[:2] + '/' + sha
        response = self._request('POST', '/upload/storage/v1/b/' + quote(self.bucket, safe='') + '/o',
            params={'uploadType': 'media', 'name': key, 'ifGenerationMatch': '0'}, content=raw)
        if response.status_code == 412:
            response = self._request('GET', self._path(key))
            if response.status_code != 200:
                raise ArtifactError('gcs_existing_object_unavailable')
            reference = self._reference(response.json())
        elif response.status_code in (200, 201):
            reference = self._reference(response.json())
        else:
            raise ArtifactError('gcs_upload_failed')
        if reference['sha256'] != sha or reference['size_bytes'] != len(raw):
            raise ArtifactError('gcs_upload_metadata_mismatch')
        self.read(reference)  # Verify stored original bytes before a DB reference can be committed.
        return reference

    def read(self, reference):
        validate_digest(reference['sha256'])
        if reference.get('bucket') != self.bucket:
            raise ArtifactError('artifact_bucket_mismatch')
        expected_key = self.prefix + '/sha256/' + reference['sha256'][:2] + '/' + reference['sha256']
        if reference['key'] != expected_key or not str(reference['generation']).isdigit():
            raise ArtifactError('invalid_gcs_artifact_reference')
        response = self._request('GET', self._path(reference['key']),
            params={'alt': 'media', 'generation': reference['generation'], 'ifGenerationMatch': reference['generation']})
        if response.status_code != 200:
            raise ArtifactError('artifact_generation_unavailable')
        return verified(response.content, reference)

    def list(self):
        token = None
        while True:
            params = {'prefix': self.prefix + '/sha256/'}
            if token:
                params['pageToken'] = token
            response = self._request('GET', '/storage/v1/b/' + quote(self.bucket, safe='') + '/o', params=params)
            if response.status_code != 200:
                raise ArtifactError('gcs_inventory_unavailable')
            data = response.json()
            for item in data.get('items', []):
                reference = self._reference(item)
                reference['created_at'] = item['timeCreated']
                yield reference
            token = data.get('nextPageToken')
            if not token:
                return
