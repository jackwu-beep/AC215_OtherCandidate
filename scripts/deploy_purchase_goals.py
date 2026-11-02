import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess
import tempfile


def deploy(args):
    prefix = ['gcloud', '--project', args.project]
    common = ['--region', args.region, '--no-allow-unauthenticated', '--add-cloudsql-instances', args.sql_instance,
        '--set-secrets', 'IBB_DATABASE_URL=' + args.database_secret + ':latest,IBB_GOAL_USER_TOKENS=' + args.users_secret + ':latest']
    secrets = []
    for attribute, variable in [('ebay_client_secret_name', 'EBAY_CLIENT_ID'), ('ebay_key_secret_name', 'EBAY_CLIENT_SECRET'), ('account_key_secret', 'IBB_GOAL_ACCOUNT_KEY')]:
        if getattr(args, attribute, None):
            secrets.append(variable + '=' + getattr(args, attribute) + ':latest')
    if secrets:
        common[-1] += ',' + ','.join(secrets)
    environment = {'TRACKING_ROOT': '/tmp/ibb-goals', 'IBB_GOAL_AUTH_MODE': 'token', 'IBB_GCS_BUCKET': args.bucket,
        'IBB_GOAL_ALLOW_SHORT_TEST_TOKENS': '1' if getattr(args, 'allow_short_test_tokens', False) else '0',
        'LLM_PROVIDER': 'vertex', 'LLM_MODEL': args.model, 'LLM_GOOGLE_PROJECT': args.project,
        'LLM_GOOGLE_REGION': 'global', 'LLM_AUTH_MODE': 'metadata', 'LLM_TIMEOUT_SECONDS': '90',
        'LLM_PLANNER_TIMEOUT_SECONDS': '180',
        'LLM_MAX_OUTPUT_TOKENS': '4096', 'RAG_URL': args.rag_url, 'VISION_URL': args.vision_url,
        'IBB_GOAL_VISION_IAM': '1' if args.vision_url else '0', 'IBB_GOAL_LOCAL_WORKERS': '0',
        'IBB_GOAL_SELLER_CONNECTOR': 'disabled',
        'IBB_GOAL_USER_DAILY_REQUESTS': '72', 'IBB_GOAL_GLOBAL_DAILY_REQUESTS': '1000'}
    for key in ('api_image', 'app_image'):
        if not getattr(args, key) or '\n' in getattr(args, key):
            raise ValueError('invalid_container_image')
    def run(command):
        print(shlex.join(command))
        if args.apply:
            subprocess.run(command, check=True)
    def url(service):
        if not args.apply:
            return 'https://' + service + '-REPLACE_WITH_DEPLOYED_URL.run.app'
        return subprocess.check_output(prefix + ['run', 'services', 'describe', service, '--region', args.region,
            '--format=value(status.url)'], text=True).strip()
    with tempfile.TemporaryDirectory(prefix='ibb-goals-deploy-') as temporary:
        api_env = Path(temporary) / 'api.json'
        worker_env = Path(temporary) / 'worker.json'
        api_env.write_text(json.dumps(environment))
        run(prefix + ['run', 'deploy', 'ibb-goals-api', '--image', args.api_image, '--service-account', args.runtime_account,
            '--port', '8000', '--concurrency', '20', '--max-instances', '2', '--timeout', '120', '--command', 'uvicorn',
            '--args', 'inspectbeforebuy_api.goals_entry:app,--host,0.0.0.0,--port,8000,--no-access-log',
            '--env-vars-file', str(api_env), *common])
        worker_env.write_text(json.dumps({**environment, 'IBB_GOAL_INTERNAL_AUTH': 'iam',
            'IBB_GOAL_TASK_QUEUE': f'projects/{args.project}/locations/{args.region}/queues/{args.queue}',
            'IBB_GOAL_TASK_ACCOUNT': args.task_account}))
        run(prefix + ['run', 'deploy', 'ibb-goals-worker', '--image', args.api_image, '--service-account', args.runtime_account,
            '--port', '8000', '--concurrency', '1', '--max-instances', '4', '--timeout', '600', '--command', 'uvicorn',
            '--args', 'inspectbeforebuy_api.goal_worker_app:build_app,--factory,--host,0.0.0.0,--port,8000,--no-access-log',
            '--env-vars-file', str(worker_env), *common])
        worker_url, api_url = url('ibb-goals-worker'), url('ibb-goals-api')
        run(prefix + ['run', 'services', 'update', 'ibb-goals-worker', '--region', args.region,
            '--update-env-vars', 'IBB_GOAL_WORKER_URL=' + worker_url])
        app_env = Path(temporary) / 'app.json'
        app_env.write_text(json.dumps({'IBB_GOALS_UI': '1', 'API_URL': api_url, 'IBB_GOAL_API_IAM': '1'}))
        run(prefix + ['run', 'deploy', 'ibb-goals-app', '--image', args.app_image, '--service-account', args.ui_account,
            '--region', args.region, '--port', '8501', '--allow-unauthenticated', '--max-instances', '1',
            '--env-vars-file', str(app_env)])
        for service, account in [('ibb-goals-api', args.ui_account), ('ibb-goals-worker', args.task_account)]:
            run(prefix + ['run', 'services', 'add-iam-policy-binding', service, '--region', args.region,
                '--member', 'serviceAccount:' + account, '--role', 'roles/run.invoker'])
        run(prefix + ['scheduler', 'jobs', 'create', 'http', 'ibb-goals-tick', '--location', args.region,
            '--schedule', '* * * * *', '--uri', worker_url + '/internal/tick', '--http-method', 'POST',
            '--oidc-service-account-email', args.task_account, '--oidc-token-audience', worker_url])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    for name in ('project', 'api-image', 'app-image', 'sql-instance', 'bucket', 'database-secret', 'users-secret', 'runtime-account', 'ui-account', 'task-account'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--region', default='us-central1')
    parser.add_argument('--queue', default='ibb-goals')
    parser.add_argument('--model', default='deepseek-ai/deepseek-v4.1-flash-maas')
    parser.add_argument('--rag-url', default='')
    parser.add_argument('--vision-url', default='')
    parser.add_argument('--ebay-client-secret-name')
    parser.add_argument('--ebay-key-secret-name')
    parser.add_argument('--account-key-secret')
    parser.add_argument('--allow-short-test-tokens', action='store_true')
    parser.add_argument('--apply', action='store_true')
    deploy(parser.parse_args())
