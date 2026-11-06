import json
import unittest
from unittest.mock import patch

import httpx

from scripts import goal_cloud_preflight as preflight
from scripts.check_goal_deployment import check


class CloudCheckTests(unittest.TestCase):
    def test_403_distinguishes_disabled_service_from_a_missing_permission(self):
        disabled=httpx.Response(403,json={'error':{'status':'PERMISSION_DENIED','details':[{'@type':'type.googleapis.com/google.rpc.ErrorInfo',
            'reason':'SERVICE_DISABLED','metadata':{'service':'run.googleapis.com'}}]}})
        denied=httpx.Response(403,json={'error':{'message':"Permission 'storage.buckets.list' denied on resource"}})
        self.assertEqual(preflight.error_detail(disabled)['reasons'],['SERVICE_DISABLED'])
        self.assertEqual(preflight.error_detail(denied)['missing_permissions'],['storage.buckets.list'])

    def test_service_inventory_follows_pagination_and_honors_region(self):
        seen=[]
        def handle(request):
            seen.append(request)
            if request.url.host=='serviceusage.googleapis.com':
                page=request.url.params.get('pageToken')
                names=preflight.SERVICES[6:] if page else preflight.SERVICES[:6]
                return httpx.Response(200,json={'services':[{'config':{'name':name}} for name in names],**({} if page else {'nextPageToken':'page-2'})})
            return httpx.Response(200,json={})
        client=httpx.Client(transport=httpx.MockTransport(handle))
        with patch.object(preflight,'GoogleToken',return_value=lambda:'fixture-token'),\
            patch.object(preflight.httpx,'Client',return_value=client):
            report=preflight.check('fixture-project','europe-west1')
        self.assertTrue(report['ready_for_resource_review'])
        self.assertEqual(len([r for r in seen if r.url.host=='serviceusage.googleapis.com']),2)
        self.assertTrue(any('/locations/europe-west1/' in str(r.url) for r in seen))

    def test_inaccessible_inventory_is_unknown_rather_than_disabled_services(self):
        client=httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(403)))
        with patch.object(preflight,'GoogleToken',return_value=lambda:'fixture-token'),\
            patch.object(preflight.httpx,'Client',return_value=client):
            report=preflight.check('fixture-project')
        self.assertFalse(report['ready_for_resource_review'])
        self.assertFalse(report['inventory_checked'])
        self.assertEqual(report['missing_services'],[])

    def test_hosted_readiness_is_zero_model_calls_and_never_claims_full_acceptance(self):
        seen=[]
        def handle(request):
            seen.append(request)
            if request.url.host=='redirect.test':
                if request.url.path=='/outbound':
                    return httpx.Response(200,text='location.hash',headers={'cache-control':'no-store'})
                return httpx.Response(200,json={}) if request.url.path=='/health' else httpx.Response(404)
            if request.url.host=='app.test':
                return httpx.Response(200,text='ok')
            if request.url.path=='/ready':
                return httpx.Response(200,json={'database':'postgres','artifacts':'gcs'})
            if request.url.path=='/v1/me':
                return httpx.Response(200,json={'model_roles':{r:{'configured':True,'mode':'live'} for r in ('goal','planner','reviewer')},
                    'marketplace_configured':True,'investigation_enabled':True})
            if request.headers.get('x-ibb-user-token')=='invalid-deployment-check-token':
                return httpx.Response(401)
            return httpx.Response(200,json=[])
        report=check('https://api.test','https://app.test','https://redirect.test','user-secret','service-secret',
            require_cloud=True,transport=httpx.MockTransport(handle))
        self.assertTrue(report['readiness_checks_passed'])
        self.assertFalse(report['hosted_journey_accepted'])
        self.assertEqual(report['model_requests'],0)
        self.assertTrue(all(r.method=='GET' for r in seen))
        self.assertNotIn('user-secret',json.dumps(report))
        self.assertNotIn('service-secret',json.dumps(report))
