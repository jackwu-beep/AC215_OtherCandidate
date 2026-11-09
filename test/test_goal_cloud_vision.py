import base64
import hashlib
from io import BytesIO
import json
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

from inspectbeforebuy_api.goal_vision import GoalVision
from inspectbeforebuy_api.vision_evidence import EXPECTED_MODEL, LAYER4_MODEL, PredictionResponse
from test import test_purchase_goal_api as fixtures


class CloudVisionTests(unittest.TestCase):
    def setUp(self):
        self.base=fixtures.GoalAPITests()
        self.base.setUp()
        goal=self.base.create();self.base.drain()
        self.goal=self.base.service.view(goal['owner_id'],goal['goal_id'])
        self.candidate=self.goal['candidates'][0]['candidate_id']
        self.path='/v1/goals/'+goal['goal_id']+'/candidates/'+self.candidate+'/inspect-photo'
        stream=BytesIO();Image.new('RGB',(12,12),'white').save(stream,format='PNG')
        self.raw=stream.getvalue()
        self.payload={'data_base64':base64.b64encode(self.raw).decode()}

    def tearDown(self):
        self.base.tearDown()

    def reply(self, url, **values):
        return httpx.Response(200,json={**self.expected,'image_id':values['json']['image_id'],
            'image_sha256':hashlib.sha256(self.raw).hexdigest(),'scope':'image','finding':'abstain','reason':'unsupported image',
            'model_score':None,'score_type':None,'probabilities':None,'independent_device_verification':False},request=httpx.Request('POST',url))

    def test_retrained_model_uses_configured_provenance_without_changing_the_frozen_adapter(self):
        self.expected={**EXPECTED_MODEL,'model_version':'retrained-v3','head_sha256':'b'*64}
        with patch.dict('os.environ',{'IBB_GOAL_VISION_MANIFEST_JSON':json.dumps(self.expected),'VISION_URL':'https://vision.test','IBB_GOAL_VISION_IAM':'1'}),\
            patch('inspectbeforebuy_api.goal_vision.identity_token',return_value='vision-identity') as identity,\
            patch('inspectbeforebuy_api.goal_vision.httpx.Client') as factory:
            factory.return_value.__enter__.return_value.post.side_effect=self.reply
            response=self.base.client.post(self.path,json=self.payload)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()['model_version'],'retrained-v3')
            self.assertEqual(response.json()['evidence_scope'],'provisional_image_signal')
            identity.assert_called_once_with('https://vision.test')
            sent=factory.return_value.__enter__.return_value.post.call_args
            self.assertEqual(sent.kwargs['headers']['Authorization'],'Bearer vision-identity')
            with self.assertRaises(ValueError):
                PredictionResponse.model_validate(self.reply('https://vision.test/predict',json={'image_id':'fixture'}).json())
        current=self.base.service.view(self.goal['owner_id'],self.goal['goal_id'])
        self.assertEqual(current['recommendations'],self.goal['recommendations'])
        self.assertEqual(current['model_requests_used'],self.goal['model_requests_used'])

    def test_metadata_failure_is_503_and_does_not_change_purchase_evidence(self):
        with patch.dict('os.environ',{'VISION_URL':'https://vision.test','IBB_GOAL_VISION_IAM':'1'}),\
            patch('inspectbeforebuy_api.goal_vision.identity_token',side_effect=httpx.ConnectError('metadata unavailable')):
            response=self.base.client.post(self.path,json=self.payload)
        self.assertEqual(response.status_code,503)
        self.assertIn('No purchase evidence was changed',response.json()['detail'])
        self.assertEqual(self.base.service.view(self.goal['owner_id'],self.goal['goal_id'])['recommendations'],self.goal['recommendations'])

    def test_default_adapter_accepts_registered_layer4_release_but_explicit_pin_remains_strict(self):
        self.expected = LAYER4_MODEL
        with patch.dict('os.environ', {'IBB_GOAL_VISION_MANIFEST_JSON': ''}), patch('inspectbeforebuy_api.goal_vision.httpx.Client') as factory:
            factory.return_value.__enter__.return_value.post.side_effect = self.reply
            result = self.base.client.post(self.path, json=self.payload)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()['model_version'], LAYER4_MODEL['model_version'])
        with patch.dict('os.environ', {'IBB_GOAL_VISION_MANIFEST_JSON': json.dumps(EXPECTED_MODEL)}), patch('inspectbeforebuy_api.goal_vision.httpx.Client') as factory:
            factory.return_value.__enter__.return_value.post.side_effect = self.reply
            self.assertEqual(self.base.client.post(self.path, json=self.payload).status_code, 503)

    def test_invalid_or_wrong_image_responses_fail_closed(self):
        self.expected=EXPECTED_MODEL
        valid=self.reply('https://vision.test/predict',json={'image_id':'other-image'}).json()
        for value in [{'finding':'no_crack'},valid,{**valid,'image_id':'other','model_version':'unapproved-model'}]:
            with self.subTest(value=value),patch('inspectbeforebuy_api.goal_vision.httpx.Client') as factory:
                factory.return_value.__enter__.return_value.post.return_value=httpx.Response(200,json=value,request=httpx.Request('POST','http://vision/predict'))
                self.assertEqual(self.base.client.post(self.path,json=self.payload).status_code,503)

    def test_disabled_or_bad_configuration_is_explicit(self):
        self.assertFalse(GoalVision(env={'VISION_URL':''}).public()['configured'])
        for env in [{'VISION_URL':'https://user:secret@vision.test'},{'VISION_URL':'http://vision.test','IBB_GOAL_VISION_IAM':'1'},
            {'VISION_TIMEOUT_SECONDS':'0'},{'VISION_PREDICT_PATH':'//evil.test/predict'},{'IBB_GOAL_VISION_MANIFEST_JSON':'{}'}]:
            with self.subTest(env=env),self.assertRaises(ValueError):
                GoalVision(env=env)
