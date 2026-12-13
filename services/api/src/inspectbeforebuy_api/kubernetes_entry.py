"""Load mounted Secret Manager files and start the selected GKE process."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SECRET_FILES = {'database-url': 'IBB_DATABASE_URL', 'users': 'IBB_GOAL_USER_TOKENS',
                'ebay-client-id': 'EBAY_CLIENT_ID', 'ebay-client-secret': 'EBAY_CLIENT_SECRET',
                'llm-api-key': 'LLM_API_KEY', 'traceroot-key': 'TRACEROOT_API_KEY'}


def internal_api(target, environment=None):
    environment = os.environ if environment is None else environment
    if environment.get('IBB_DEPLOYMENT_PLATFORM') != 'kubernetes':
        return False
    namespace = environment.get('POD_NAMESPACE', '')
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', namespace):
        raise ValueError('kubernetes_namespace_required')
    if target != f'http://api.{namespace}.svc.cluster.local:8000':
        raise ValueError('kubernetes_redirect_requires_exact_api_service')
    return True


def proxy_database_url(value):
    """Preserve credentials/database, replacing Cloud Run socket options only."""
    try:
        parts = urlsplit(value)
        if parts.scheme not in ('postgresql', 'postgres') or not parts.username or not parts.path.strip('/') or parts.fragment:
            raise ValueError()
        credentials = parts.netloc.rsplit('@', 1)[0]
        if '@' not in parts.netloc:
            raise ValueError()
        query = [(key, val) for key, val in parse_qsl(parts.query, keep_blank_values=True)
                 if key not in ('host', 'port', 'sslmode', 'sslcert', 'sslkey', 'sslrootcert')]
        query.append(('sslmode', 'disable'))  # Proxy encrypts/authenticates the cloud connection.
        return urlunsplit((parts.scheme, credentials + '@127.0.0.1:5432', parts.path, urlencode(query), ''))
    except ValueError:
        raise ValueError('invalid_mounted_database_url') from None


def configure(role, directory=None, environment=None):
    environment = os.environ if environment is None else environment
    if environment.get('IBB_DEPLOYMENT_PLATFORM') != 'kubernetes':
        raise ValueError('kubernetes_platform_required')
    environment['IBB_ENV_FILE'] = os.devnull
    if role == 'redirect':
        internal_api(environment.get('API_URL', ''), environment)
        return
    if role not in ('api', 'worker'):
        raise ValueError('invalid_kubernetes_role')
    directory = Path(directory or environment.get('IBB_SECRETS_DIR', '/var/run/ibb-secrets'))
    for filename, key in SECRET_FILES.items():
        path = directory / filename
        if path.is_file():
            value = path.read_text().rstrip('\r\n')
            if not value:
                raise ValueError('empty_mounted_secret:' + filename)
            environment[key] = value
    for key in ('IBB_DATABASE_URL', 'IBB_GCS_BUCKET'):
        if not environment.get(key):
            raise ValueError('kubernetes_requires_durable_storage:' + key)
    if role == 'api' and not environment.get('IBB_GOAL_USER_TOKENS'):
        raise ValueError('kubernetes_user_tokens_required')
    environment['IBB_DATABASE_URL'] = proxy_database_url(environment['IBB_DATABASE_URL'])
    environment['IBB_GOAL_LOCAL_WORKERS'] = '0'
    environment['IBB_GOAL_TASK_QUEUE'] = ''
    environment['IBB_SERVICE'] = 'goal-worker' if role == 'worker' else 'purchase-goals'


def wait_database(timeout=90):
    import psycopg2
    deadline = time.monotonic() + timeout
    while True:
        try:
            with closing(psycopg2.connect(os.environ['IBB_DATABASE_URL'], connect_timeout=5)) as database:
                with database.cursor() as cursor:
                    cursor.execute('SELECT 1')
            return
        except psycopg2.OperationalError:
            if time.monotonic() >= deadline:
                raise RuntimeError('cloud_sql_proxy_not_ready') from None
            time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role', choices=('api', 'worker', 'redirect'))
    args = parser.parse_args()
    configure(args.role)
    if args.role != 'redirect':
        wait_database()
    targets = {'api': ['inspectbeforebuy_api.goals_entry:app'],
               'worker': ['inspectbeforebuy_api.goal_worker_loop:build_app', '--factory'],
               'redirect': ['inspectbeforebuy_api.goal_redirect_app:build_app', '--factory']}
    command = ['uvicorn', *targets[args.role], '--host', '0.0.0.0', '--port', '8000',
               '--no-access-log', '--timeout-graceful-shutdown', '210']
    os.execvp(command[0], command)


if __name__ == '__main__':
    main()
