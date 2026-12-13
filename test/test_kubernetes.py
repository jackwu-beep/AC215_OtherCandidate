"""GKE configuration boundaries, independent workers, rollout and cost controls."""
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
import yaml
from fastapi.testclient import TestClient

from inspectbeforebuy_api.goal_redirect_app import create_redirect_app
from inspectbeforebuy_api.goal_worker_loop import WorkerLoop, create_app
from inspectbeforebuy_api.kubernetes_entry import configure, internal_api, proxy_database_url
from inspectbeforebuy_api import kubernetes_check, kubernetes_entry
from scripts import gke_setup, k8s_deploy, k8s_images, k8s_render, k8s_scaling

ROOT = Path(__file__).resolve().parents[1]


def configuration():
    value = k8s_render.load_config(ROOT / 'deploy/k8s/course.example.json', allow_example=True)
    value['public_host'] = 'app.fixture.test'
    return value


def images(config, revision):
    return {'schema': 'ibb-k8s-images-v1', 'revision': revision,
            'images': {name: config['registry'] + '/k8s-' + name + '@sha256:' + 'a'*64 for name in k8s_render.SERVICES}}


class KubernetesEntryTests(unittest.TestCase):
    def test_proxy_adapts_cloud_run_socket_without_changing_encoded_credentials(self):
        source = 'postgresql://buyer:p%40ss%2Fword@/goals?host=%2Fcloudsql%2Fproject%3Aregion%3Adb&sslmode=require&application_name=ibb'
        target = proxy_database_url(source)
        parsed = urlsplit(target)
        self.assertEqual(parsed.netloc, 'buyer:p%40ss%2Fword@127.0.0.1:5432')
        self.assertEqual(parsed.path, '/goals')
        self.assertEqual(parse_qs(parsed.query), {'sslmode': ['disable'], 'application_name': ['ibb']})
        for source in ('sqlite:///local.db', 'postgresql:///goals', 'postgresql://secret:password@db/goals#fragment'):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, '^invalid_mounted_database_url$'):
                proxy_database_url(source)

    def test_cluster_entry_refuses_ephemeral_database_and_does_not_enable_embedded_workers(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            (path / 'database-url').write_text('postgresql://user:secret@/goals?host=/cloudsql/instance\n')
            (path / 'users').write_text(json.dumps({'one': 'x'*32, 'two': 'y'*32}))
            env = {'IBB_DEPLOYMENT_PLATFORM': 'kubernetes', 'IBB_GCS_BUCKET': 'fixture-bucket',
                   'IBB_GOAL_LOCAL_WORKERS': '2', 'IBB_GOAL_TASK_QUEUE': 'old-cloud-tasks-queue'}
            configure('api', path, env)
            self.assertEqual(env['IBB_GOAL_LOCAL_WORKERS'], '0')
            self.assertEqual(env['IBB_GOAL_TASK_QUEUE'], '')
            self.assertEqual(urlsplit(env['IBB_DATABASE_URL']).hostname, '127.0.0.1')
            with self.assertRaisesRegex(ValueError, 'durable_storage'):
                configure('api', path, {'IBB_DEPLOYMENT_PLATFORM': 'kubernetes'})

    def test_only_the_configured_cluster_service_can_replace_cloud_run_iam(self):
        env = {'IBB_DEPLOYMENT_PLATFORM': 'kubernetes', 'POD_NAMESPACE': 'inspectbeforebuy'}
        self.assertTrue(internal_api('http://api.inspectbeforebuy.svc.cluster.local:8000', env))
        for target in ('http://evil.test:8000', 'http://api.other.svc.cluster.local:8000',
                       'http://127.0.0.1:8000', 'http://api.inspectbeforebuy.svc.cluster.local:8000/other'):
            with self.subTest(target=target), self.assertRaises(ValueError):
                internal_api(target, env)
        self.assertFalse(internal_api('https://cloud-run.fixture.test', {}))

    def test_kubernetes_redirect_preserves_capability_contract_without_metadata_iam(self):
        sent = []
        def answer(request):
            sent.append(request)
            return httpx.Response(302, headers={'location': 'https://www.ebay.com/itm/123456789010'})
        with patch.dict(os.environ, {'IBB_DEPLOYMENT_PLATFORM': 'kubernetes', 'POD_NAMESPACE': 'inspectbeforebuy'}):
            app = create_redirect_app('http://api.inspectbeforebuy.svc.cluster.local:8000',
                token_provider=lambda _: self.fail('cluster redirect must not request a Cloud Run identity token'), transport=httpx.MockTransport(answer))
            with TestClient(app) as client:
                self.assertEqual(client.get('/outbound/health').status_code, 200)
                self.assertIn('location.hash', client.get('/outbound').text)
                response = client.post('/outbound', json={'token': 'a'*43})
                self.assertEqual(response.json(), {'target': 'https://www.ebay.com/itm/123456789010'})
                self.assertEqual(client.get('/v1/goals').status_code, 404)
        self.assertNotIn('authorization', sent[0].headers)

    def test_database_startup_retries_and_closes_the_probe_connection(self):
        import psycopg2
        connection = MagicMock()
        with patch.object(kubernetes_entry, 'os') as environment, \
             patch('psycopg2.connect', side_effect=[psycopg2.OperationalError('fixture'), connection]) as connect, \
             patch.object(kubernetes_entry.time, 'sleep'):
            environment.environ = {'IBB_DATABASE_URL': 'fixture-DSN'}
            kubernetes_entry.wait_database()
        self.assertEqual(connect.call_count, 2)
        connection.close.assert_called_once()
        connection.cursor.return_value.__enter__.return_value.execute.assert_called_once_with('SELECT 1')

    def test_readonly_cluster_check_never_sends_models_or_marketplace_requests(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'database-url').write_text('postgresql://user:secret@/goals?host=/cloudsql/instance')
            (root / 'users').write_text(json.dumps({'one': 'x'*32, 'two': 'y'*32}))
            methods = []
            def respond(request):
                methods.append(request.method)
                if request.url.path == '/v1/me':
                    return httpx.Response(200, json={'owner_id': 'one' if request.headers['x-ibb-user-token']=='x'*32 else 'two',
                        'model_roles': {role: {'configured': True, 'mode': 'live'} for role in ('goal','planner','reviewer')},
                        'marketplace_configured': True, 'investigation_enabled': True, 'local_demo': False})
                if request.url.path == '/v1/goals':
                    return httpx.Response(401)
                if request.url.host == 'vision':
                    return httpx.Response(200, json={'model_version': 'approved'})
                return httpx.Response(200, json={'database': 'postgres', 'artifacts': 'gcs'})
            client = httpx.Client(transport=httpx.MockTransport(respond))
            with patch.dict(os.environ, {'IBB_DEPLOYMENT_PLATFORM': 'kubernetes', 'IBB_GCS_BUCKET': 'fixture-bucket',
                    'IBB_GOAL_VISION_MANIFEST_JSON': '{"model_version":"approved"}',
                    'IBB_SECRETS_DIR': str(root), 'VISION_URL': 'http://vision:8080', 'RAG_URL': 'http://rag:8001'}), \
                 patch.object(kubernetes_check.httpx, 'Client', return_value=client):
                report = kubernetes_check.check()
            self.assertTrue(report['passed'])
            self.assertEqual(report['vision_model'], 'approved')
            self.assertEqual(report['model_requests'], 0)
            self.assertEqual(set(methods), {'GET'})


class WorkerLoopTests(unittest.TestCase):
    def test_cost_pause_keeps_heartbeat_without_claims_or_maintenance(self):
        heartbeat = threading.Event()
        worker = SimpleNamespace(pulse=heartbeat.set, run_once=MagicMock())
        service, messaging = SimpleNamespace(tick=MagicMock()), SimpleNamespace(poll_due=MagicMock())
        loop = WorkerLoop(worker, service=service, messaging=messaging, maintenance_interval=.01, paused=True)
        loop.start()
        self.assertTrue(heartbeat.wait(1))
        loop.shutdown(timeout=1)
        worker.run_once.assert_not_called()
        service.tick.assert_not_called()
        messaging.poll_due.assert_not_called()

    def test_shutdown_finishes_current_step_and_does_not_claim_another(self):
        entered, release = threading.Event(), threading.Event()
        calls = []
        def step():
            calls.append('claimed')
            entered.set()
            release.wait(2)
            calls.append('checkpointed')
            return True
        loop = WorkerLoop(SimpleNamespace(run_once=step), service=SimpleNamespace(tick=lambda: None),
                          messaging=SimpleNamespace(poll_due=lambda: None), maintenance_interval=.01)
        loop.start()
        self.assertTrue(entered.wait(1))
        shutdown = threading.Thread(target=loop.shutdown, kwargs={'timeout': 2})
        shutdown.start()
        self.assertTrue(loop.stop.wait(1))
        self.assertEqual(calls, ['claimed'])
        release.set()
        shutdown.join(3)
        self.assertFalse(shutdown.is_alive())
        self.assertEqual(calls, ['claimed', 'checkpointed'])
        self.assertFalse(loop.healthy())

    def test_real_saved_goal_runs_without_api_threads_or_browser(self):
        from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
        from inspectbeforebuy_api.research_sources import FixtureSources
        from inspectbeforebuy_api.staging import StagingModel
        from inspectbeforebuy_api.tracking_store import Store
        from test.test_purchase_goal_worker import GoalFixture, MarketFixture
        with tempfile.TemporaryDirectory() as temporary:
            worker = GoalWorker(Store(temporary, database_url=''), goal_model=GoalFixture(), planner_model=StagingModel(),
                reviewer_model=StagingModel(), market=MarketFixture(), sources=FixtureSources([]))
            goal = worker.repo.create('alice', {'event_id': 'k8s-worker', 'request': 'A phone'})
            with TestClient(create_app(worker)) as client:
                deadline = time.monotonic() + 5
                while not worker.repo.get('alice', goal['goal_id']).get('plan') and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertIsNotNone(worker.repo.get('alice', goal['goal_id'])['plan'])
                self.assertEqual(client.get('/health').status_code, 200)
                self.assertEqual(client.get('/ready').status_code, 200)
                self.assertEqual(client.post('/internal/step', json={}).status_code, 404)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.config, self.revision = configuration(), 'a'*40
        self.objects = k8s_render.render(self.config, images(self.config, self.revision), self.revision)
        self.by_name = {(item['kind'], item['metadata']['name']): item for item in self.objects}

    def test_all_services_storage_probes_and_private_boundary_are_wired(self):
        k8s_render.validate(self.objects, self.config)
        api = self.by_name['Deployment', 'api']['spec']['template']['spec']
        self.assertEqual(api['initContainers'][0]['restartPolicy'], 'Always')
        self.assertEqual(api['containers'][0]['command'][-1], 'api')
        worker = self.by_name['Deployment', 'worker']['spec']['template']['spec']
        self.assertGreater(worker['terminationGracePeriodSeconds'], 210)
        rag = self.by_name['Deployment', 'rag']['spec']
        self.assertEqual(rag['strategy']['type'], 'Recreate')
        self.assertEqual(rag['replicas'], 1)
        self.assertEqual(rag['template']['spec']['initContainers'][0]['image'], rag['template']['spec']['containers'][0]['image'])
        self.assertIn(('PersistentVolumeClaim', 'rag-workspace'), self.by_name)
        self.assertEqual(self.by_name['StatefulSet', 'qdrant']['spec']['volumeClaimTemplates'][0]['spec']['accessModes'], ['ReadWriteOnce'])
        edge = self.by_name['Ingress', 'ibb-public']['spec']['rules'][0]['http']['paths']
        self.assertEqual({route['backend']['service']['name'] for route in edge}, {'app', 'redirect'})
        self.assertEqual(self.by_name['Service', 'api']['spec']['type'], 'ClusterIP')
        app_env = {item['name']: item['value'] for item in self.by_name['Deployment', 'app']['spec']['template']['spec']['containers'][0]['env']}
        self.assertEqual(app_env['IBB_GOAL_REDIRECT_FRAGMENT'], '1')
        self.assertEqual(app_env['IBB_GOAL_API_IAM'], '0')
        worker_ingress = self.by_name['NetworkPolicy', 'allow-worker']['spec']['ingress'][0]['from'][0]['podSelector']['matchExpressions'][0]['values']
        self.assertIn('api', worker_ingress)

    def test_secrets_are_references_and_workers_do_not_mount_user_tokens(self):
        for role in ('api', 'worker'):
            provider = self.by_name['SecretProviderClass', 'ibb-' + role + '-secrets']
            refs = yaml.safe_load(provider['spec']['parameters']['secrets'])
            self.assertTrue(all(ref['resourceName'].endswith('/versions/1') for ref in refs))
            self.assertEqual('users' in {ref['path'] for ref in refs}, role == 'api')
        self.assertFalse(any(item['kind'] == 'Secret' for item in self.objects))
        self.assertEqual(self.by_name['ConfigMap', 'ibb-runtime']['data']['IBB_GOAL_WORKER_PAUSED'], '1')

    def test_only_changed_images_roll_and_stale_or_mutable_images_are_rejected(self):
        next_revision = 'b'*40
        later = k8s_render.render(self.config, images(self.config, next_revision), next_revision)
        before = [item for item in self.objects if item['kind'] in ('Deployment', 'StatefulSet')]
        after = [item for item in later if item['kind'] in ('Deployment', 'StatefulSet')]
        self.assertEqual(before, after)
        receipt = images(self.config, self.revision)
        receipt['images']['vision'] = self.config['registry'] + '/k8s-vision:latest'
        with self.assertRaisesRegex(ValueError, 'digest'):
            k8s_render.render(self.config, receipt, self.revision)
        with self.assertRaisesRegex(ValueError, 'tested source revision'):
            k8s_render.render(self.config, images(self.config, 'b'*40), self.revision)

    def test_selector_mismatch_and_example_live_domain_fail_before_deployment(self):
        changed = deepcopy(self.objects)
        next(item for item in changed if item['kind'] == 'Deployment')['spec']['template']['metadata']['labels']['app'] = 'wrong'
        with self.assertRaisesRegex(ValueError, 'selector'):
            k8s_render.validate(changed, self.config)
        with self.assertRaisesRegex(ValueError, 'example hostname'):
            k8s_render.load_config(ROOT / 'deploy/k8s/course.example.json')

    def test_new_resources_require_cost_approval_before_any_command(self):
        with patch('subprocess.run') as run:
            with self.assertRaisesRegex(ValueError, 'approval'):
                gke_setup.provision(self.config, run=run)
            with self.assertRaisesRegex(ValueError, 'approval'):
                k8s_scaling.demonstrate(self.config, Path('unused'), run=run)
            run.assert_not_called()

    def test_gke_identity_is_separate_and_matches_the_actual_workflow(self):
        operations = gke_setup.plan(self.config)['operations']
        provider = next(item for item in operations if item['name'] == 'gke-github-oidc-provider')
        command = ' '.join(provider['command'])
        self.assertIn('ibb-gke-github', command)
        self.assertIn('.github/workflows/pr-checks.yml@refs/heads/main', command)
        self.assertIn('.github/workflows/pr-checks.yml@refs/heads/milestone5', command)
        self.assertNotIn('cloud-run.yml', command)
        names = [item['name'] for item in operations]
        self.assertLess(names.index(self.config['cluster_mode'] + '-cluster'), names.index('api-workload-identity'))

    def test_course_cluster_is_one_zonal_node_without_surge_nodes(self):
        operations = gke_setup.plan(self.config)['operations']
        command = next(item['command'] for item in operations if item['name'] == 'standard-cluster')
        self.assertIn('--num-nodes=1', command)
        self.assertIn('--machine-type=e2-standard-2', command)
        self.assertIn('--zone', command)
        self.assertIn('--node-locations=' + self.config['zone'], command)
        self.assertIn('--max-surge-upgrade=0', command)
        self.assertNotIn('--enable-autoscaling', command)
        self.assertNotIn('create-auto', command)
        self.assertEqual(k8s_render.cluster_location(self.config), 'us-east1-b')

    def test_demo_requests_and_second_vision_pod_leave_node_headroom(self):
        totals = {'cpu': 0.0, 'memory': 0.0}
        def amount(value):
            if value.endswith('m'):
                return float(value[:-1])/1000
            if value.endswith('Mi'):
                return float(value[:-2])/1024
            if value.endswith('Gi'):
                return float(value[:-2])
            return float(value)
        for item in self.objects:
            if item['kind'] not in ('Deployment', 'StatefulSet'):
                continue
            pod = item['spec']['template']['spec']
            if item['kind'] == 'Deployment':
                self.assertEqual(item['spec']['strategy']['type'], 'Recreate')
            containers = pod['containers'] + [c for c in pod.get('initContainers', []) if c.get('restartPolicy') == 'Always']
            for key in totals:
                request = sum(amount(c['resources']['requests'][key]) for c in containers)
                request = max([request] + [amount(c['resources']['requests'][key]) for c in pod.get('initContainers', [])
                                          if c.get('restartPolicy') != 'Always'])
                if item['metadata']['name'] == 'vision':
                    request *= self.config['scaling_replicas']
                totals[key] += request
        # Reserve room for the OS, GKE agents and burst memory. These are request
        # budgets, not a claim about measured peak runtime memory.
        self.assertLessEqual(totals['cpu'], 1.2)
        self.assertLessEqual(totals['memory'], 4)
        self.assertEqual(self.config['scaling_replicas'], 2)

    def test_demo_scaling_changes_pods_without_resizing_the_node_pool(self):
        count, calls = 1, []
        def run(command, **options):
            nonlocal count
            calls.append(command)
            if 'scale' in command:
                count = int(next(value.split('=',1)[1] for value in command if value.startswith('--replicas=')))
            if 'get' in command and 'deployment' in command:
                output = json.dumps({'spec': {'replicas': count}, 'status': {'readyReplicas': count}})
            else:
                output = '{"items":[]}'
            return subprocess.CompletedProcess(command, 0, output, '')
        with tempfile.TemporaryDirectory() as temporary:
            report = k8s_scaling.demonstrate(self.config, Path(temporary)/'evidence', approved=True, run=run)
            self.assertTrue(report['successful'])
            self.assertEqual([step['replicas'] for step in report['steps']], [2,1])
            self.assertTrue(report['original_replica_count_restored'])
        self.assertTrue(all(command[0]=='kubectl' for command in calls))
        self.assertFalse(any('nodes' in command or 'node-pools' in command for command in calls))

    def test_missing_existing_storage_blocks_provisioning_before_mutation(self):
        calls = []
        def run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 1, '', 'NOT_FOUND')
        with self.assertRaisesRegex(RuntimeError, 'existing database'):
            gke_setup.provision(self.config, approved=True, run=run)
        self.assertTrue(calls)
        self.assertTrue(all('describe' in command for command in calls))

    def test_registry_transfer_preserves_digests_and_never_builds(self):
        calls = []
        def run(command, **kwargs):
            calls.append(command)
            if 'print-access-token' in command:
                out = 'fixture-google-token'
            elif 'inspect' in command:
                out = 'sha256:' + 'a'*64
            else:
                out = ''
            self.assertNotIn('fixture-google-token', command)
            self.assertNotIn('fixture-github-token', command)
            return subprocess.CompletedProcess(command, 0, out, '')
        references = {name: 'ghcr.io/team/project/runtime-' + name + '@sha256:' + 'a'*64 for name in k8s_render.SERVICES}
        with patch.dict(os.environ, {'GH_TOKEN': 'fixture-github-token', 'GITHUB_ACTOR': 'fixture-user'}):
            receipt = k8s_images.mirror(self.config, references, self.revision, run=run)
        self.assertEqual(set(receipt['images']), set(k8s_render.SERVICES))
        copies = [command for command in calls if command[:2] == ['skopeo', 'copy']]
        self.assertEqual(len(copies), 4)
        self.assertTrue(all('--preserve-digests' in command for command in copies))
        self.assertFalse(any('build' in command for command in calls))


class RolloutTests(unittest.TestCase):
    def fixture(self, root, revision):
        config = configuration()
        objects = k8s_render.render(config, images(config, revision), revision)
        bundle = yaml.safe_dump_all(objects, sort_keys=False)
        (root / 'bundle.yaml').write_text(bundle)
        (root / 'render.json').write_text(json.dumps({'schema': 'ibb-k8s-render-v1', 'revision': revision,
            'check_only': False, 'project': config['project'], 'namespace': config['namespace'],
            'images': images(config, revision)['images'], 'bundle_sha256': hashlib.sha256(bundle.encode()).hexdigest()}))
        return config, bundle

    def test_healthy_release_is_published_only_after_private_and_public_checks(self):
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config, bundle = self.fixture(root, revision)
            calls = []
            def run(command, **kwargs):
                calls.append((command, kwargs.get('input', '')))
                if command[1:] == ['config', 'current-context']:
                    out = k8s_render.context_name(config)
                elif 'namespace' in command and 'get' in command:
                    out = json.dumps({'metadata': {'labels': {'app.kubernetes.io/part-of': 'inspectbeforebuy'}}})
                elif 'ibb-release' in command:
                    out = ''
                elif 'exec' in command:
                    out = json.dumps({'passed': True})
                else:
                    out = '{}'
                return subprocess.CompletedProcess(command, 0, out, '')
            with redirect_stdout(io.StringIO()):
                result = k8s_deploy.deploy(config, root, run=run, check_public=lambda _: {'https_verified': True})
            self.assertTrue(result['successful'])
            writes = [(command, value) for command, value in calls if 'apply' in command]
            self.assertIn('--dry-run=server', writes[0][0])
            self.assertEqual(writes[1][1], bundle)
            self.assertEqual(json.loads(writes[-1][1])['metadata']['name'], 'ibb-release')

    def test_public_failure_restores_previous_bundle_and_stays_failed(self):
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config, current = self.fixture(root, revision)
            previous = current.replace('sha256:' + 'a'*64, 'sha256:' + 'b'*64)
            writes, probes = [], []
            def run(command, **kwargs):
                if command[1:] == ['config', 'current-context']:
                    out = k8s_render.context_name(config)
                elif 'namespace' in command and 'get' in command:
                    out = json.dumps({'metadata': {'labels': {'app.kubernetes.io/part-of': 'inspectbeforebuy'}}})
                elif 'ibb-release' in command:
                    out = json.dumps({'data': {'bundle.yaml': previous}})
                elif 'exec' in command:
                    out = '{"passed":true}'
                else:
                    out = '{}'
                if 'apply' in command and '--dry-run=server' not in command:
                    writes.append(kwargs['input'])
                return subprocess.CompletedProcess(command, 0, out, '')
            def public(host):
                probes.append(host)
                if len(probes) == 1:
                    raise RuntimeError('fixture failure')
                return {'https_verified': True}
            with redirect_stdout(io.StringIO()):
                result = k8s_deploy.deploy(config, root, run=run, check_public=public)
            self.assertFalse(result['successful'])
            self.assertTrue(result['rollback_successful'])
            self.assertEqual(writes, [current, previous])


class WorkflowTests(unittest.TestCase):
    def test_gke_deployment_requires_full_ci_main_and_explicit_activation(self):
        workflow = yaml.load((ROOT / '.github/workflows/pr-checks.yml').read_text(), Loader=yaml.BaseLoader)
        deploy = workflow['jobs']['deploy-gke']
        self.assertEqual(deploy['needs'], 'ci')
        self.assertIn("github.ref == 'refs/heads/main'", deploy['if'])
        self.assertIn("vars.IBB_GKE_DEPLOY_ENABLED == 'true'", deploy['if'])
        self.assertFalse(any('build-push-action' in step.get('uses', '') for step in deploy['steps']))
        auth = next(step for step in deploy['steps'] if step.get('uses', '').startswith('google-github-actions/auth@'))
        self.assertEqual(auth['with']['workload_identity_provider'], '${{ vars.GKE_WIF_PROVIDER }}')
        self.assertIn('inputs.deploy_gke', workflow['concurrency']['group'])
        self.assertIn("github.ref != 'refs/heads/main'", workflow['concurrency']['cancel-in-progress'])
        legacy = yaml.load((ROOT / '.github/workflows/cloud-run.yml').read_text(), Loader=yaml.BaseLoader)
        self.assertIn("vars.IBB_GKE_DEPLOY_ENABLED != 'true'", legacy['jobs']['deploy']['if'])
