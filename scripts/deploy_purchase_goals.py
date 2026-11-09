import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]


def model_environment(args):
    from inspectbeforebuy_api.llm import ModelSettings
    env = {'LLM_PROVIDER':'vertex','LLM_MODEL':args.model,'LLM_GOOGLE_PROJECT':args.project,
        'LLM_GOOGLE_REGION':'global','LLM_AUTH_MODE':'metadata','LLM_TIMEOUT_SECONDS':'90',
        'LLM_PLANNER_TIMEOUT_SECONDS':'180','LLM_MAX_OUTPUT_TOKENS':'4096'}
    path = getattr(args, 'model_config', None)
    supplied = json.loads(Path(path).read_text()) if path else {}
    fields = ('PROVIDER','MODEL','BASE_URL','AUTH_MODE','GOOGLE_PROJECT','GOOGLE_REGION','TIMEOUT_SECONDS','MAX_OUTPUT_TOKENS','JSON_MODE','CALL_COST_CEILING_USD')
    allowed = {'LLM_' + role + key for role in ('','GOAL_','PLANNER_','REVIEWER_') for key in fields}
    if not isinstance(supplied, dict) or any(k not in allowed or not isinstance(v,str) or not v.strip() or '\n' in v or '\r' in v for k,v in supplied.items()):
        raise ValueError('model_config_must_contain_supported_nonsecret_settings')
    env.update(supplied)
    if 'LLM_PROVIDER' in supplied and 'LLM_AUTH_MODE' not in supplied:
        env['LLM_AUTH_MODE'] = 'metadata' if supplied['LLM_PROVIDER'] == 'vertex' else 'api_key'
    secrets = {}
    for role in ('llm','goal','planner','reviewer'):
        secret = getattr(args, role + '_api_key_secret', None)
        if secret:
            if not re.fullmatch(r'(?:projects/[a-z0-9-]+/secrets/)?[A-Za-z0-9_-]+', secret):
                raise ValueError('invalid_model_secret_reference')
            secrets['LLM_' + (role.upper() + '_' if role != 'llm' else '') + 'API_KEY'] = secret
    preview = {**env, **{key:'secret-reference' for key in secrets}}
    for role in ('goal','planner','reviewer'):
        cfg = ModelSettings.from_env(role, env=preview)
        parsed = urlsplit(cfg.base_url)
        if not cfg.configured or cfg.provider == 'offline' or cfg.provider == 'vertex' and cfg.auth_mode != 'metadata':
            raise ValueError('cloud_model_not_configured_' + role)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError('invalid_cloud_model_endpoint')
    return env, secrets


def configure_scheduler(args, worker_url, run):
    prefix = ['gcloud', '--project', args.project]
    operation = 'create'
    if args.apply:
        found = subprocess.run(prefix + ['scheduler','jobs','describe','ibb-goals-tick','--location',args.region],capture_output=True,text=True)
        if found.returncode == 0:
            operation = 'update'
        elif 'NOT_FOUND' not in found.stderr:
            raise RuntimeError('scheduler_access_check_failed')
    run(prefix + ['scheduler', 'jobs', operation, 'http', 'ibb-goals-tick', '--location', args.region,
        '--schedule', '* * * * *', '--uri', worker_url + '/internal/tick', '--http-method', 'POST',
        '--oidc-service-account-email', args.task_account, '--oidc-token-audience', worker_url])


def deploy(args):
    from inspectbeforebuy_api.goal_vision import GoalVision
    models, model_secrets = model_environment(args)
    output = getattr(args,'plan_output',None)
    if output and Path(output).exists():
        raise ValueError('existing_deployment_plan_preserved')
    prefix = ['gcloud', '--project', args.project]
    version = getattr(args, 'secret_version', 'latest')
    if not re.fullmatch(r'[1-9][0-9]*|latest', version):
        raise ValueError('invalid_secret_version')
    limits = {name:getattr(args, name, default) for name,default in (
        ('api_concurrency',4), ('api_max_instances',1), ('worker_max_instances',2), ('redirect_max_instances',1))}
    if any(not isinstance(value,int) or not 1 <= value <= 80 for value in limits.values()):
        raise ValueError('invalid_service_limits')
    tag = getattr(args, 'revision_tag', '')
    if tag and not re.fullmatch(r'[a-z][a-z0-9-]{0,62}', tag):
        raise ValueError('invalid_revision_tag')
    staged = getattr(args, 'stage_existing_service', [])
    if staged and not tag:
        raise ValueError('staged_release_requires_tag')
    def revision_flags(service):
        return ['--min-instances','0'] + (['--tag',tag] if tag else []) + (['--no-traffic'] if service in staged else [])
    common = ['--region', args.region, '--no-allow-unauthenticated', '--add-cloudsql-instances', args.sql_instance,
        '--set-secrets', 'IBB_DATABASE_URL=' + args.database_secret + ':' + version + ',IBB_GOAL_USER_TOKENS=' + args.users_secret + ':' + version]
    secrets = []
    for attribute, variable in [('ebay_client_secret_name', 'EBAY_CLIENT_ID'), ('ebay_key_secret_name', 'EBAY_CLIENT_SECRET'), ('account_key_secret', 'IBB_GOAL_ACCOUNT_KEY')]:
        if getattr(args, attribute, None):
            secrets.append(variable + '=' + getattr(args, attribute) + ':' + version)
    if secrets:
        common[-1] += ',' + ','.join(secrets)
    if model_secrets:
        common[-1] += ',' + ','.join(key + '=' + name + ':' + version for key,name in model_secrets.items())
    environment = {'TRACKING_ROOT': '/tmp/ibb-goals', 'IBB_GOAL_AUTH_MODE': 'token', 'IBB_GCS_BUCKET': args.bucket,
        'IBB_GOAL_ALLOW_SHORT_TEST_TOKENS': '1' if getattr(args, 'allow_short_test_tokens', False) else '0',
        **models, 'RAG_URL': args.rag_url, 'VISION_URL': args.vision_url,
        'VISION_PREDICT_PATH':getattr(args,'vision_predict_path','/predict'),
        'VISION_IAM_AUDIENCE':getattr(args,'vision_audience','') or args.vision_url,
        'VISION_TIMEOUT_SECONDS':str(getattr(args,'vision_timeout_seconds',30)),
        'IBB_GOAL_VISION_IAM': '1' if args.vision_url else '0', 'IBB_GOAL_LOCAL_WORKERS': '0',
        'IBB_GOAL_SELLER_CONNECTOR': 'disabled',
        'IBB_GOAL_MAX_ACTIVE':str(getattr(args,'max_active_goals',3)),
        'IBB_GOAL_USER_DAILY_REQUESTS':str(getattr(args,'user_daily_requests',72)),
        'IBB_GOAL_GLOBAL_DAILY_REQUESTS':str(getattr(args,'global_daily_requests',1000)),
        'IBB_CODE_REF':getattr(args,'code_ref','unknown')}
    if args.apply and not re.fullmatch(r'[0-9a-f]{40}',environment['IBB_CODE_REF']):
        raise ValueError('apply_requires_full_commit_hash')
    if getattr(args,'vision_manifest',None):
        environment['IBB_GOAL_VISION_MANIFEST_JSON'] = json.dumps(json.loads(Path(args.vision_manifest).read_text()))
    GoalVision(env=environment)
    if args.vision_url and not args.vision_url.startswith('https://'):
        raise ValueError('cloud_vision_requires_https')
    if not 1 <= int(environment['IBB_GOAL_MAX_ACTIVE']) <= 20 or any(int(environment[k]) < 1 for k in ('IBB_GOAL_USER_DAILY_REQUESTS','IBB_GOAL_GLOBAL_DAILY_REQUESTS')):
        raise ValueError('invalid_cloud_allowances')
    for key in ('api_image', 'app_image'):
        if not getattr(args, key) or '\n' in getattr(args, key):
            raise ValueError('invalid_container_image')
    commands = []
    def run(command):
        commands.append(command)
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
        api_env.write_text(json.dumps({**environment,'IBB_SERVICE':'goal-api'}))
        run(prefix + ['run', 'deploy', 'ibb-goals-api', '--image', args.api_image, '--service-account', args.runtime_account,
            '--port', '8000', '--concurrency', str(limits['api_concurrency']), '--max-instances', str(limits['api_max_instances']), '--timeout', '120', '--command', 'uvicorn',
            '--args', 'inspectbeforebuy_api.goals_entry:app,--host,0.0.0.0,--port,8000,--no-access-log',
            '--env-vars-file', str(api_env), *common, *revision_flags('ibb-goals-api')])
        worker_env.write_text(json.dumps({**environment,'IBB_SERVICE':'goal-worker', 'IBB_GOAL_INTERNAL_AUTH': 'iam',
            'IBB_GOAL_TASK_QUEUE': f'projects/{args.project}/locations/{args.region}/queues/{args.queue}',
            'IBB_GOAL_TASK_ACCOUNT': args.task_account}))
        run(prefix + ['run', 'deploy', 'ibb-goals-worker', '--image', args.api_image, '--service-account', args.runtime_account,
            '--port', '8000', '--concurrency', '1', '--max-instances', str(limits['worker_max_instances']), '--timeout', '600', '--command', 'uvicorn',
            '--args', 'inspectbeforebuy_api.goal_worker_app:build_app,--factory,--host,0.0.0.0,--port,8000,--no-access-log',
            '--env-vars-file', str(worker_env), *common, *revision_flags('ibb-goals-worker')])
        worker_url, api_url = url('ibb-goals-worker'), url('ibb-goals-api')
        run(prefix + ['run', 'services', 'update', 'ibb-goals-worker', '--region', args.region,
            '--update-env-vars', 'IBB_GOAL_WORKER_URL=' + worker_url, *revision_flags('ibb-goals-worker')])
        redirect_env = Path(temporary) / 'redirect.json'
        redirect_env.write_text(json.dumps({'API_URL':api_url,'IBB_SERVICE':'listing-redirect','IBB_CODE_REF':environment['IBB_CODE_REF']}))
        run(prefix + ['run','deploy','ibb-goals-redirect','--image',args.api_image,'--service-account',args.ui_account,
            '--region',args.region,'--port','8000','--allow-unauthenticated','--max-instances',str(limits['redirect_max_instances']),'--timeout','30',
            '--command','uvicorn','--args','inspectbeforebuy_api.goal_redirect_app:build_app,--factory,--host,0.0.0.0,--port,8000,--no-access-log',
            '--env-vars-file',str(redirect_env), *revision_flags('ibb-goals-redirect')])
        app_env = Path(temporary) / 'app.json'
        app_env.write_text(json.dumps({'IBB_GOALS_UI': '1', 'API_URL': api_url, 'IBB_GOAL_API_IAM': '1',
            'GOALS_PUBLIC_API_URL':url('ibb-goals-redirect'),'IBB_GOAL_REDIRECT_FRAGMENT':'1','IBB_CODE_REF':environment['IBB_CODE_REF']}))
        run(prefix + ['run', 'deploy', 'ibb-goals-app', '--image', args.app_image, '--service-account', args.ui_account,
            '--region', args.region, '--port', '8501', '--allow-unauthenticated', '--max-instances', '1',
            '--timeout','3600','--session-affinity',
            '--env-vars-file', str(app_env), *revision_flags('ibb-goals-app')])
        for service, account in [('ibb-goals-api', args.ui_account), ('ibb-goals-worker', args.task_account)]:
            run(prefix + ['run', 'services', 'add-iam-policy-binding', service, '--region', args.region,
                '--member', 'serviceAccount:' + account, '--role', 'roles/run.invoker'])
        vision_service = getattr(args,'vision_service',None)
        if vision_service:
            run(prefix + ['run','services','add-iam-policy-binding',vision_service,'--region',getattr(args,'vision_region',None) or args.region,
                '--member','serviceAccount:' + args.runtime_account,'--role','roles/run.invoker'])
        if not getattr(args,'skip_scheduler',False):
            configure_scheduler(args, worker_url, run)
        if output:
            path = Path(output)
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps({'applied':args.apply,'commands':commands,
                'environment':{p.name:json.loads(p.read_text()) for p in (api_env,worker_env,redirect_env,app_env)}},indent=2)+'\n')


def argument_parser():
    parser = argparse.ArgumentParser()
    for name in ('project', 'api-image', 'app-image', 'sql-instance', 'bucket', 'database-secret', 'users-secret', 'runtime-account', 'ui-account', 'task-account'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--region', default='us-central1')
    parser.add_argument('--queue', default='ibb-goals')
    parser.add_argument('--model', default='deepseek-ai/deepseek-v4.1-flash-maas')
    parser.add_argument('--model-config', type=Path)
    for role in ('llm','goal','planner','reviewer'):
        parser.add_argument('--' + role + '-api-key-secret')
    parser.add_argument('--code-ref', default='unknown')
    parser.add_argument('--plan-output',type=Path)
    parser.add_argument('--max-active-goals', type=int, default=3)
    parser.add_argument('--user-daily-requests', type=int, default=72)
    parser.add_argument('--global-daily-requests', type=int, default=1000)
    parser.add_argument('--rag-url', default='')
    parser.add_argument('--vision-url', default='')
    parser.add_argument('--vision-service')
    parser.add_argument('--vision-region')
    parser.add_argument('--vision-audience', default='')
    parser.add_argument('--vision-predict-path', default='/predict')
    parser.add_argument('--vision-timeout-seconds', type=int, default=30)
    parser.add_argument('--vision-manifest', type=Path)
    parser.add_argument('--ebay-client-secret-name')
    parser.add_argument('--ebay-key-secret-name')
    parser.add_argument('--account-key-secret')
    parser.add_argument('--allow-short-test-tokens', action='store_true')
    parser.add_argument('--secret-version', default='latest')
    parser.add_argument('--api-concurrency', type=int, default=4)
    parser.add_argument('--api-max-instances', type=int, default=1)
    parser.add_argument('--worker-max-instances', type=int, default=2)
    parser.add_argument('--redirect-max-instances', type=int, default=1)
    parser.add_argument('--revision-tag', default='')
    parser.add_argument('--stage-existing-service', action='append', default=[])
    parser.add_argument('--skip-scheduler', action='store_true')
    parser.add_argument('--apply', action='store_true')
    return parser


if __name__ == '__main__':
    deploy(argument_parser().parse_args())
