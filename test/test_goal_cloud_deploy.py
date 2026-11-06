from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.llm import ModelSettings
from scripts.deploy_purchase_goals import deploy, model_environment


def arguments(**changes):
    return SimpleNamespace(**({'project':'fixture-project','region':'us-central1','sql_instance':'fixture-sql',
        'database_secret':'database','users_secret':'users','bucket':'fixture-bucket','model':'fixture-model',
        'api_image':'fixture/api:test','app_image':'fixture/app:test','runtime_account':'runtime@example.test',
        'ui_account':'ui@example.test','task_account':'tasks@example.test','queue':'fixture-queue',
        'rag_url':'','vision_url':'','apply':False,'code_ref':'a'*40} | changes))


class CloudDeployTests(unittest.TestCase):
    def test_dry_run_wires_public_redirect_private_services_and_external_workers(self):
        with tempfile.TemporaryDirectory() as folder:
            output=Path(folder)/'plan.json'
            with patch('builtins.print'),patch('scripts.deploy_purchase_goals.subprocess.run') as run:
                deploy(arguments(plan_output=output,user_daily_requests=100,global_daily_requests=2000))
                run.assert_not_called()
            plan=json.loads(output.read_text())
            env=plan['environment']
            self.assertTrue(env['app.json']['GOALS_PUBLIC_API_URL'].startswith('https://ibb-goals-redirect-'))
            self.assertEqual(env['app.json']['IBB_GOAL_REDIRECT_FRAGMENT'],'1')
            self.assertEqual(env['redirect.json']['API_URL'],env['app.json']['API_URL'])
            self.assertEqual(set(env['redirect.json']),{'API_URL','IBB_SERVICE','IBB_CODE_REF'})
            self.assertEqual(env['worker.json']['IBB_GOAL_LOCAL_WORKERS'],'0')
            self.assertEqual(env['worker.json']['IBB_GOAL_USER_DAILY_REQUESTS'],'100')
            commands=plan['commands']
            for name in ('ibb-goals-api','ibb-goals-worker'):
                command=next(c for c in commands if c[3:6]==['run','deploy',name])
                self.assertIn('--no-allow-unauthenticated',command)
            redirect=next(c for c in commands if c[3:6]==['run','deploy','ibb-goals-redirect'])
            self.assertIn('--allow-unauthenticated',redirect)
            self.assertNotIn('--set-secrets',redirect)
            self.assertNotIn('--add-cloudsql-instances',redirect)
            app=next(c for c in commands if c[3:6]==['run','deploy','ibb-goals-app'])
            self.assertEqual(app[app.index('--timeout')+1],'3600')
            self.assertIn('--session-affinity',app)
            self.assertNotIn('run_live_purchase_goals.py',json.dumps(plan))
            self.assertFalse(plan['applied'])

    def test_provider_and_role_switches_use_secret_references_and_do_not_mutate_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'models.json'
            path.write_text(json.dumps({'LLM_PROVIDER':'deepseek','LLM_MODEL':'candidate-model',
                'LLM_REVIEWER_PROVIDER':'openai_compatible','LLM_REVIEWER_MODEL':'review-model',
                'LLM_REVIEWER_BASE_URL':'https://review.test/v1'}))
            env,secrets=model_environment(arguments(model_config=path,llm_api_key_secret='candidate-key',reviewer_api_key_secret='review-key'))
            resolved={**env,**{k:'fixture-key' for k in secrets}}
            self.assertEqual(ModelSettings.from_env('planner',env=resolved).provider,'deepseek')
            self.assertEqual(ModelSettings.from_env('reviewer',env=resolved).provider,'openai_compatible')
            self.assertEqual(ModelSettings.from_env('goal',env=resolved).model,'candidate-model')
            self.assertEqual(resolved['LLM_MODEL'],'candidate-model')
            self.assertNotIn('LLM_API_KEY',env)
            self.assertEqual(secrets['LLM_REVIEWER_API_KEY'],'review-key')

    def test_missing_secrets_plaintext_keys_offline_and_nonmetadata_vertex_fail_before_deployment(self):
        for config in [{'LLM_API_KEY':'secret'},{'LLM_PROVIDER':'deepseek','LLM_MODEL':'test'},
            {'LLM_PROVIDER':'offline'},{'LLM_AUTH_MODE':'adc'},{'UNRELATED':'value'}]:
            with self.subTest(config=config),tempfile.TemporaryDirectory() as folder:
                path=Path(folder)/'models.json';path.write_text(json.dumps(config))
                with patch('scripts.deploy_purchase_goals.subprocess.run') as run,self.assertRaises(ValueError):
                    deploy(arguments(model_config=path))
                run.assert_not_called()

    def test_redeploy_updates_existing_scheduler_and_binds_optional_vision_identity(self):
        commands=[]
        def run(command,**kwargs):
            commands.append(command)
            return SimpleNamespace(returncode=0,stderr='')
        with patch('builtins.print'),patch('scripts.deploy_purchase_goals.subprocess.run',side_effect=run),\
            patch('scripts.deploy_purchase_goals.subprocess.check_output',return_value='https://service.test'):
            deploy(arguments(apply=True,vision_url='https://vision.test',vision_service='vision-predictor'))
        self.assertTrue(any(c[3:7]==['scheduler','jobs','update','http'] for c in commands))
        self.assertTrue(any('vision-predictor' in c and 'roles/run.invoker' in c for c in commands))

    def test_scheduler_permission_failure_is_not_misreported_as_missing_job(self):
        def run(command,**kwargs):
            return SimpleNamespace(returncode=1,stderr='PERMISSION_DENIED') if 'describe' in command else SimpleNamespace(returncode=0)
        with patch('builtins.print'),patch('scripts.deploy_purchase_goals.subprocess.run',side_effect=run),\
            patch('scripts.deploy_purchase_goals.subprocess.check_output',return_value='https://service.test'),\
            self.assertRaisesRegex(RuntimeError,'scheduler_access_check_failed'):
            deploy(arguments(apply=True))
