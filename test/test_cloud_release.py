from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import urllib.error
from unittest.mock import patch

from scripts.deploy_purchase_goals import deploy
from scripts.release_purchase_goals import SERVICES, candidate, probe, release, traffic
from scripts.setup_github_cloud import setup
from test.test_goal_cloud_deploy import arguments


def service(name, revision, tag=None):
    return {'metadata':{'name':name}, 'status':{'url':'https://' + name + '.run.app',
        'latestReadyRevisionName':revision, 'traffic':[
            {'revisionName':revision,'percent':100},
            *([{'tag':tag,'revisionName':revision,'url':'https://' + tag + '---' + name + '.run.app'}] if tag else [])]}}


class CloudReleaseTests(unittest.TestCase):
    def args(self):
        return arguments(api_image='us-east1-docker.pkg.dev/p/r/api@sha256:'+'a'*64,
            app_image='us-east1-docker.pkg.dev/p/r/app@sha256:'+'b'*64)

    def test_updates_are_checked_before_traffic_and_scheduler_changes(self):
        events=[]
        previous=[service(name,name+'-old') for name in SERVICES]
        args=self.args()
        def deployed(selected):
            self.assertEqual(set(selected.stage_existing_service),set(SERVICES))
            self.assertTrue(selected.skip_scheduler)
            events.append('deploy')
        with tempfile.TemporaryDirectory() as folder,\
            patch('scripts.release_purchase_goals.subprocess.check_output',return_value=json.dumps(previous)),\
            patch('scripts.release_purchase_goals.deploy',side_effect=deployed),\
            patch('scripts.release_purchase_goals.describe',side_effect=lambda a,n:service(n,n+'-new',a.revision_tag)),\
            patch('scripts.release_purchase_goals.probe',side_effect=lambda a,n,t:events.append('probe-'+n)),\
            patch('scripts.release_purchase_goals.subprocess.run',side_effect=lambda c,**k:events.append(c)),\
            patch('scripts.release_purchase_goals.configure_scheduler',side_effect=lambda *a:events.append('scheduler')):
            report=release(args,Path(folder)/'release.json')
        self.assertEqual(report['status'],'released')
        self.assertEqual(events[1:5],['probe-'+n for n in SERVICES])
        self.assertEqual(events[-1],'scheduler')
        self.assertTrue(all('update-traffic' in command for command in events[5:9]))
        self.assertFalse(report['hosted_journey_accepted'])

    def test_failed_probe_restores_previous_traffic_without_deleting_new_services_or_data(self):
        previous=[service('ibb-goals-api','api-old')]
        commands=[]
        with tempfile.TemporaryDirectory() as folder,\
            patch('scripts.release_purchase_goals.subprocess.check_output',return_value=json.dumps(previous)),\
            patch('scripts.release_purchase_goals.deploy'),\
            patch('scripts.release_purchase_goals.describe',side_effect=lambda a,n:service(n,n+'-new',a.revision_tag)),\
            patch('scripts.release_purchase_goals.probe',side_effect=ValueError('not-ready')),\
            patch('scripts.release_purchase_goals.subprocess.run',side_effect=lambda c,**k:commands.append(c)),\
            patch('scripts.release_purchase_goals.configure_scheduler') as scheduler:
            output=Path(folder)/'release.json'
            with self.assertRaisesRegex(ValueError,'not-ready'):
                release(self.args(),output)
            report=json.loads(output.read_text())
            scheduler.assert_not_called()
        self.assertEqual(report['rollback'],{'ibb-goals-api':'traffic_restored'})
        self.assertEqual(len(commands),1)
        self.assertIn('api-old=100',commands[0])
        self.assertNotIn('delete',commands[0])

    def test_inventory_permission_failure_stops_before_deployment(self):
        with tempfile.TemporaryDirectory() as folder,\
            patch('scripts.release_purchase_goals.subprocess.check_output',side_effect=RuntimeError('denied')),\
            patch('scripts.release_purchase_goals.deploy') as deployed:
            with self.assertRaisesRegex(RuntimeError,'denied'):
                release(self.args(),Path(folder)/'release.json')
            deployed.assert_not_called()

    def test_private_probe_uses_canonical_audience_and_checks_unauthenticated_denial(self):
        seen=[]
        def respond(request, **kwargs):
            seen.append(request)
            if isinstance(request,str):
                raise urllib.error.HTTPError(request,403,'denied',{},None)
            return BytesIO(json.dumps({'database':'postgres','artifacts':'gcs'}).encode())
        target={'url':'https://candidate---api.run.app','service_url':'https://api.run.app'}
        with patch('scripts.release_purchase_goals.subprocess.check_output',return_value='fixture-token') as identity,\
            patch('scripts.release_purchase_goals.urllib.request.urlopen',side_effect=respond):
            probe(self.args(),'ibb-goals-api',target)
        self.assertIn('https://api.run.app',identity.call_args.args[0])
        self.assertIn('--include-email',identity.call_args.args[0])
        self.assertNotIn(target['url'],identity.call_args.args[0])
        self.assertEqual(seen[0].get_header('Authorization'),'Bearer fixture-token')
        self.assertEqual(len(seen),2)

    def test_publicly_accessible_private_service_is_not_promotable(self):
        payload=json.dumps({'database':'postgres','artifacts':'gcs'}).encode()
        with patch('scripts.release_purchase_goals.subprocess.check_output',return_value='fixture-token'),\
            patch('scripts.release_purchase_goals.urllib.request.urlopen',side_effect=lambda *a,**k:BytesIO(payload)),\
            self.assertRaisesRegex(ValueError,'unauthenticated'):
            probe(self.args(),'ibb-goals-api',{'url':'https://candidate.run.app','service_url':'https://api.run.app'})

    def test_mutable_images_and_mismatched_revision_tags_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            args=self.args();args.api_image='registry/api:latest'
            with patch('scripts.release_purchase_goals.subprocess.check_output') as cloud,self.assertRaisesRegex(ValueError,'digests'):
                release(args,Path(folder)/'release.json')
            cloud.assert_not_called()
        selected=service('api','new','candidate')
        selected['status']['latestReadyRevisionName']='another'
        with self.assertRaises(ValueError):
            candidate(selected,'candidate')
        self.assertEqual(traffic(service('api','old')),'old=100')

    def test_worker_update_stays_staged_and_secrets_are_versioned(self):
        with tempfile.TemporaryDirectory() as folder,redirect_stdout(StringIO()):
            output=Path(folder)/'plan.json'
            deploy(arguments(plan_output=output,revision_tag='candidate',
                stage_existing_service=list(SERVICES),skip_scheduler=True,secret_version='1'))
            commands=json.loads(output.read_text())['commands']
        mutations=[c for c in commands if c[3:5] in (['run','deploy'],['run','services']) and ('deploy' in c or 'update' in c)]
        self.assertEqual(len(mutations),5)
        self.assertTrue(all('--no-traffic' in c and '--tag' in c for c in mutations))
        worker=next(c for c in commands if c[3:6]==['run','deploy','ibb-goals-worker'])
        self.assertEqual(worker[worker.index('--max-instances')+1],'2')
        self.assertNotIn(':latest',worker[worker.index('--set-secrets')+1])
        self.assertFalse(any('scheduler' in c for c in commands))

    def test_wif_setup_is_dry_by_default_and_restricted_to_repository_branch_and_workflow(self):
        args=SimpleNamespace(project='ac215-507917',project_number='721196866177',
            repository='jackwu-beep/AC215_OtherCandidate',apply=False)
        with redirect_stdout(StringIO()) as output,patch('scripts.setup_github_cloud.subprocess.run') as cloud:
            provider=setup(args)
        cloud.assert_not_called()
        self.assertEqual(provider,'projects/721196866177/locations/global/workloadIdentityPools/ibb-github/providers/github-main-prod')
        self.assertIn('refs/heads/main',output.getvalue())
        self.assertNotIn('refs/heads/milestone3',output.getvalue())
        self.assertIn('assertion.workflow_ref',output.getvalue())
        self.assertNotIn('roles/owner',output.getvalue())
        self.assertNotIn('roles/secretmanager.secretAccessor',output.getvalue())


if __name__ == '__main__':
    unittest.main()
