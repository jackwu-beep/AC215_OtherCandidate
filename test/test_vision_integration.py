"""Vision transport, provenance, and conservative evidence workflow regressions.

Images and HTTP classifier responses in this module are explicitly synthetic
unit inputs. No model accuracy is measured here. phase3_workflow_smoke executes
the existing frozen classifier and Tesseract in the isolated Docker stack.
"""

import base64
import copy
import hashlib
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'services/api/src'))

from contracts.vision_evidence import VisionEvidenceObservation
from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.vision_evidence import EXPECTED_MODEL, LAYER4_MODEL, inspect_vision
from test.agent_helpers import payload, picture
from test.phase3_workflow_smoke import synthetic_front
from test.test_evidence_assessment import criterion, finding


def image_metadata(entry):
    digest = hashlib.sha256(base64.b64decode(entry['data_base64'])).hexdigest()
    return {key: entry[key] for key in ('view', 'association', 'relevance', 'coverage')} | {
        'image_id': 'img_' + digest[:24], 'sha256': digest}


def prediction(image, finding='no_crack', score=0.96, **changes):
    probabilities = ({finding: score, 'crack' if finding == 'no_crack' else 'no_crack': 1 - score}
                     if finding in ('crack', 'no_crack') and score is not None else None)
    body = {**EXPECTED_MODEL, 'image_id': image['image_id'], 'image_sha256': image['sha256'],
            'scope': 'image', 'finding': finding, 'model_score': score,
            'score_type': 'softmax_uncalibrated', 'probabilities': probabilities,
            'reason': None, 'independent_device_verification': False}
    return {**body, **changes}


def response(body, status=200):
    return httpx.Response(status, json=body, request=httpx.Request('POST', 'http://vision.test/predict'))


class VisionEvidenceClientTests(unittest.TestCase):
    def setUp(self):
        self.entry = synthetic_front()
        self.image = image_metadata(self.entry)

    def inspect(self, body=None, status=200, error=None, image=None, entry=None):
        image, entry = image or self.image, entry or self.entry
        before = copy.deepcopy(image)
        with patch('inspectbeforebuy_api.vision_evidence.httpx.Client') as client:
            post = client.return_value.__enter__.return_value.post
            if error:
                post.side_effect = error
            else:
                post.return_value = response(body or prediction(image), status)
            result = inspect_vision(image, entry['data_base64'], 'http://vision.test/', 'listing', True)
            self.assertEqual(image, before, 'inspection must not mutate image provenance')
            VisionEvidenceObservation.model_validate(result)
            return result, client, post

    def test_valid_predictions_keep_raw_image_and_model_provenance_and_remain_provisional(self):
        for label in ('crack', 'no_crack'):
            with self.subTest(label=label):
                result, client, post = self.inspect(prediction(self.image, finding=label))
                self.assertEqual(result['status'], 'provisional')
                self.assertEqual(result['value'], label == 'crack')
                self.assertEqual(result['finding'], label)
                self.assertEqual(result['image_sha256'], self.image['sha256'])
                self.assertEqual(result['model_provenance'], EXPECTED_MODEL)
                self.assertFalse(result['independent_device_verification'])
                self.assertEqual(result['source_id'], 'listing')
                self.assertTrue(result['is_simulated'])
                self.assertEqual(post.call_args.args[0], 'http://vision.test/predict')
                self.assertEqual(post.call_args.kwargs['json'], {
                    'data_base64': self.entry['data_base64'], 'image_id': self.image['image_id'],
                    'view_type': 'front_screen'})
                self.assertFalse(client.call_args.kwargs['trust_env'])
                self.assertIn('timeout', client.call_args.kwargs)

    def test_layer4_release_is_registered_and_mixed_release_identity_fails_closed(self):
        body = prediction(self.image, **LAYER4_MODEL)
        result, _, _ = self.inspect(body)
        self.assertEqual(result['model_provenance'], LAYER4_MODEL)
        self.assertEqual(result['status'], 'provisional')
        for field in ('head_sha256', 'preprocessing_version', 'dataset_version'):
            with self.subTest(field=field):
                result, _, _ = self.inspect({**body, field: EXPECTED_MODEL[field]})
                self.assertEqual(result['status'], 'invalid_response')

    def test_explicit_inspection_uses_live_release_and_records_its_identity(self):
        from inspectbeforebuy_api.inspections import InspectionService
        observation, _, _ = self.inspect(prediction(self.image, **LAYER4_MODEL))
        store = MagicMock()
        store.image_bytes.return_value = base64.b64decode(self.entry['data_base64'])
        store.cached_inspection_image.return_value = {**self.image, 'observations': []}
        reader = MagicMock(return_value={**self.image, 'observations': []})
        service = InspectionService(store, None, Path('/tmp'), 'http://vision.test', reader=reader)
        try:
            with patch('inspectbeforebuy_api.inspections.inspect_vision', return_value=observation) as vision:
                result = service.photo((None, self.image, True), 'inspection-fixture', time.monotonic() + 10)
            vision.assert_called_once()
            self.assertEqual(result['findings'][0]['engine_version'], LAYER4_MODEL['model_version'])
            store.cache_inspection_image.assert_not_called()
        finally:
            service.close()

    def test_conservative_floor_preserves_scores_without_making_uncertain_values_definitive(self):
        for score, expected in ((0.5, 'uncertain'), (0.89, 'uncertain'), (0.9, 'provisional')):
            with self.subTest(score=score):
                result, _, _ = self.inspect(prediction(self.image, score=score))
                self.assertEqual(result['status'], expected)
                self.assertEqual(result['model_score'], score)
                self.assertEqual(result['value'], False if expected == 'provisional' else None)

    def test_incomplete_coverage_remains_uncertain_even_with_large_softmax_score(self):
        for coverage in ('partial', 'unknown'):
            image = {**self.image, 'coverage': coverage}
            with self.subTest(coverage=coverage):
                result, _, _ = self.inspect(prediction(image, score=0.999), image=image)
                self.assertEqual(result['status'], 'uncertain')
                self.assertIsNone(result['value'])
                self.assertEqual(result['model_score'], 0.999)
                self.assertEqual(result['coverage'], coverage)

    def test_unrelated_unknown_relevance_or_wrong_view_are_skipped_without_http(self):
        for changes in ({'relevance': 'unrelated'}, {'relevance': 'unknown'}, {'view': 'back'},
                        {'view': 'other'}, {'view': 'exterior'}, {'view': 'battery_settings'}):
            image = {**self.image, **changes}
            with self.subTest(changes=changes):
                result, _, post = self.inspect(image=image)
                self.assertEqual(result['status'], 'skipped')
                self.assertIsNone(result['value'])
                self.assertIsNone(result['model_provenance'])
                post.assert_not_called()

    def test_seller_association_never_becomes_independent_verification(self):
        for association in ('unknown', 'sample', 'seller_asserted_unit'):
            image = {**self.image, 'association': association}
            with self.subTest(association=association):
                result, _, _ = self.inspect(image=image)
                self.assertEqual(result['association'], association)
                self.assertFalse(result['independent_device_verification'])

    def test_service_abstention_has_reason_and_verified_assets_but_no_score(self):
        body = prediction(self.image, finding='abstain', score=None, score_type=None,
                          probabilities=None, reason='blank_or_uninformative_image')
        result, _, _ = self.inspect(body)
        self.assertEqual(result['status'], 'abstained')
        self.assertEqual(result['finding'], 'abstain')
        self.assertIsNone(result['value'])
        self.assertIsNone(result['model_score'])
        self.assertEqual(result['model_provenance'], EXPECTED_MODEL)
        self.assertIn('blank', result['reason'])

    def test_timeout_or_non_success_response_is_unavailable_without_fabricated_prediction(self):
        cases = ({'error': httpx.ReadTimeout('synthetic timeout')}, {'status': 503}, {'status': 422})
        for changes in cases:
            with self.subTest(changes=changes):
                result, _, _ = self.inspect(**changes)
                self.assertEqual(result['status'], 'unavailable')
                for key in ('value', 'finding', 'model_score', 'probabilities', 'model_provenance'):
                    self.assertIsNone(result[key])
                self.assertTrue(result['reason'])

    def test_wrong_identity_hash_or_frozen_assets_is_rejected(self):
        for change in ({'image_id': 'different_image'}, {'image_sha256': 'f' * 64},
                       {'model_version': 'unapproved_model'}, {'dataset_version': 'different_dataset'},
                       {'head_sha256': 'b' * 64}, {'backbone_sha256': 'a' * 64},
                       {'preprocessing_version': 'unapproved_preprocess'}, {'threshold': 0.9},
                       {'execution_mode': 'mock'}, {'independent_device_verification': True}):
            with self.subTest(change=change):
                result, _, _ = self.inspect(prediction(self.image, **change))
                self.assertEqual(result['status'], 'invalid_response')
                self.assertIsNone(result['value'])
                self.assertIsNone(result['model_provenance'])

    def test_inconsistent_probabilities_labels_and_scores_are_rejected(self):
        for change in ({'model_score': True}, {'model_score': float('nan')},
                       {'model_score': '0.96'}, {'model_score': 1.01},
                       {'probabilities': {'crack': 0.96, 'no_crack': 0.04}},
                       {'probabilities': {'crack': 0.7, 'no_crack': 0.96}},
                       {'probabilities': {'unexpected': 0.96, 'crack': 0.04}},
                       {'probabilities': {'no_crack': 0.96, 'crack': -0.04}},
                       {'probabilities': {'no_crack': '0.96', 'crack': 0.04}},
                       {'scope': 'device'}, {'future_decision': 'MET'}):
            with self.subTest(change=change):
                body = prediction(self.image, **change)
                if change.get('model_score') != change.get('model_score'):
                    # httpx deliberately refuses serializing NaN; emulate a corrupt
                    # JSON parser result from a remote service for this unit input.
                    with patch('inspectbeforebuy_api.vision_evidence.httpx.Client') as client:
                        remote = client.return_value.__enter__.return_value.post.return_value
                        remote.status_code = 200
                        remote.json.return_value = body
                        result = inspect_vision(self.image, self.entry['data_base64'], 'http://vision.test', 'listing', True)
                else:
                    result, _, _ = self.inspect(body)
                self.assertEqual(result['status'], 'invalid_response')
                self.assertIsNone(result['value'])

    def test_runtime_contract_rejects_prediction_promoted_to_device_fact(self):
        result, _, _ = self.inspect()
        for change in ({'independent_device_verification': True}, {'status': 'SUPPORTED'},
                       {'scope': 'device'}, {'status': 'uncertain'}, {'coverage': 'partial'},
                       {'value': True}, {'model_score': 0.7}, {'model_provenance': None}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                VisionEvidenceObservation.model_validate({**result, **change})

    def test_invalid_encoding_or_local_hash_mismatch_never_calls_remote_service(self):
        for entry in ({**self.entry, 'data_base64': 'not base64'},
                      {**self.entry, 'data_base64': base64.b64encode(b'different bytes').decode()}):
            with self.subTest(encoding=entry['data_base64'][:20]):
                result, _, post = self.inspect(entry=entry)
                self.assertEqual(result['status'], 'invalid_response')
                self.assertIsNone(result['value'])
                post.assert_not_called()

    def test_identical_processing_is_deterministic_and_distinct_source_attempts_keep_attribution(self):
        first, _, _ = self.inspect()
        second, _, _ = self.inspect()
        self.assertEqual(first, second)
        with patch('inspectbeforebuy_api.vision_evidence.httpx.Client') as client:
            client.return_value.__enter__.return_value.post.return_value = response(prediction(self.image))
            later = inspect_vision(self.image, self.entry['data_base64'], 'http://vision.test', 'reply_later', True)
        self.assertNotEqual(first['evidence_id'], later['evidence_id'])
        self.assertEqual(later['source_id'], 'reply_later')
        self.assertEqual(first['image_sha256'], later['image_sha256'])

    def test_malformed_json_or_missing_response_fields_cannot_create_prediction(self):
        with patch('inspectbeforebuy_api.vision_evidence.httpx.Client') as client:
            remote = client.return_value.__enter__.return_value.post.return_value
            remote.raise_for_status.return_value = None
            remote.json.side_effect = ValueError('synthetic invalid JSON')
            result = inspect_vision(self.image, self.entry['data_base64'], 'http://vision.test', 'listing', True)
        self.assertEqual(result['status'], 'invalid_response')
        self.assertIsNone(result['model_provenance'])
        incomplete = prediction(self.image)
        del incomplete['head_sha256']
        result, _, _ = self.inspect(incomplete)
        self.assertEqual(result['status'], 'invalid_response')
        self.assertIsNone(result['value'])


class VisionWorkflowApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='inspectbeforebuy-vision-tests-')
        self.root = Path(self.directory.name)
        self.app = create_app(self.root, 'http://127.0.0.1:9', 'http://vision.test')
        self.client = TestClient(self.app)
        self.guidance = patch('inspectbeforebuy_api.main.add_guidance', side_effect=lambda record, _: record)
        self.guidance.start()
        self.transport = patch('inspectbeforebuy_api.vision_evidence.httpx.Client')
        self.remote = self.transport.start()
        self.post = self.remote.return_value.__enter__.return_value.post
        self.post.side_effect = self.mock_prediction
        self.label, self.score = 'no_crack', 0.96

    def tearDown(self):
        self.transport.stop()
        self.guidance.stop()
        self.client.close()
        self.directory.cleanup()

    def mock_prediction(self, _, json):
        image = image_metadata({'data_base64': json['data_base64'], 'view': 'front_screen',
                                'association': 'seller_asserted_unit', 'relevance': 'phone_front', 'coverage': 'full'})
        image['image_id'] = json['image_id']
        return response(prediction(image, finding=self.label, score=self.score))

    def profile(self, **changes):
        body = {'name': 'Synthetic Vision unit profile', 'requirements': {
            'screen': criterion('no_visible_crack'), **changes}}
        result = self.client.post('/buyer-profiles', json=body)
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    def create(self, profile=None, **changes):
        body = payload(**{'goals': {}, **changes})
        if profile:
            body.update(buyer_profile_id=profile['profile_id'], buyer_profile_revision=profile['revision'])
        result = self.client.post('/trackers', json=body)
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    def action(self, record, route, event, **changes):
        body = {'event_id': event, 'expected_revision': record['revision'], **changes}
        result = self.client.post(f"/trackers/{record['tracker_id']}/{route}", json=body)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json(), body

    def send(self, record):
        draft = next(item for item in reversed(record['requests']) if item['status'] == 'DRAFT')
        return self.action(record, 'sent', 'send', request_id=draft['request_id'], mode='simulation', confirmation=True)[0]

    def predictions(self, record):
        return [row for row in record['observations'] if row['method'] == 'resnet18_classifier']

    def assert_unknown(self, record):
        row = finding(record['analysis'], 'screen')
        self.assertEqual(row['requirement_status'], 'UNKNOWN')
        self.assertIn(row['evidence_status'], ('UNKNOWN', 'CONFLICTING'))
        self.assertEqual(record['analysis']['suitability'], 'INSUFFICIENTLY_VERIFIED')

    def test_listing_creation_infers_front_image_and_preserves_provenance_without_false_recommendation(self):
        profile = self.profile()
        entry = synthetic_front()
        record = self.create(profile, images=[entry])
        self.post.assert_called_once()
        observed = self.predictions(record)
        self.assertEqual(len(observed), 1)
        VisionEvidenceObservation.model_validate(observed[0])
        self.assertEqual(observed[0]['source_id'], 'listing')
        self.assertEqual(observed[0]['image_sha256'], image_metadata(entry)['sha256'])
        self.assertEqual(observed[0]['model_provenance'], EXPECTED_MODEL)
        self.assert_unknown(record)
        self.assertTrue(record['analysis']['screen_vision']['review_needed'])
        self.assertFalse(record['analysis']['all_device_facts_independently_verified'])
        path = self.root / 'attachments' / image_metadata(entry)['sha256']
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), observed[0]['image_sha256'])

    def test_even_confident_predicted_crack_does_not_hard_fail_a_profile(self):
        self.label, self.score = 'crack', 0.999
        record = self.create(self.profile(), images=[synthetic_front()])
        self.assertEqual(self.predictions(record)[0]['finding'], 'crack')
        self.assert_unknown(record)
        self.assertNotEqual(record['status'], 'REQUIREMENT_UNMET')

    def test_wrong_views_unrelated_and_unknown_relevance_do_not_trigger_classifier(self):
        for changes in ({'view': 'back'}, {'view': 'exterior'}, {'view': 'other'},
                        {'relevance': 'unrelated'}, {'relevance': 'unknown'}):
            with self.subTest(changes=changes):
                record = self.create(self.profile(), images=[{**synthetic_front(), **changes}])
                self.assert_unknown(record)
        self.post.assert_not_called()

    def test_partial_and_low_score_results_are_retained_but_uncertain(self):
        profile = self.profile()
        for entry, score in ((synthetic_front(coverage='partial'), 0.99), (synthetic_front(), 0.65)):
            self.score = score
            with self.subTest(coverage=entry['coverage'], score=score):
                record = self.create(profile, images=[entry])
                row = self.predictions(record)[0]
                self.assertEqual(row['status'], 'uncertain')
                self.assertIsNone(row['value'])
                self.assert_unknown(record)

    def test_sample_or_unlinked_predictions_cannot_satisfy_screen(self):
        profile = self.profile()
        for association in ('sample', 'unknown'):
            with self.subTest(association=association):
                record = self.create(profile, images=[synthetic_front(association=association)])
                self.assert_unknown(record)
                rows = self.predictions(record)
                if rows:
                    self.assertEqual(rows[0]['association'], association)

    def test_seller_reply_infers_attached_front_image_and_replay_does_not_reinfer(self):
        initial = self.create(self.profile())
        sent = self.send(initial)
        replied, body = self.action(sent, 'reply', 'vision-reply', request_id=sent['requests'][-1]['request_id'],
            message='This front photo is of the offered phone.', images=[synthetic_front()])
        self.post.assert_called_once()
        self.assert_unknown(replied)
        prediction_row = self.predictions(replied)[0]
        self.assertEqual(prediction_row['source_id'], 'reply_vision-reply')
        self.assertIn(prediction_row['image_id'], replied['replies'][-1]['image_ids'])
        replay = self.client.post(f"/trackers/{replied['tracker_id']}/reply", json=body)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json(), replied)
        self.post.assert_called_once()
        history = self.client.get(f"/trackers/{replied['tracker_id']}/history").json()
        self.assertEqual(history[0], initial)
        self.assertEqual(history[-1], replied)
        self.assertEqual(self.predictions(history[0]), [])

    def test_identical_listing_images_are_deduplicated_before_inference(self):
        entry = synthetic_front()
        record = self.create(self.profile(), images=[entry, entry])
        self.post.assert_called_once()
        self.assertEqual(len(record['images']), 1)
        self.assertEqual(len(self.predictions(record)), 1)
        self.assert_unknown(record)

    def test_repeated_seller_photo_reuses_existing_prediction_and_preserves_prior_association_history(self):
        entry = synthetic_front(association='unknown')
        initial = self.create(self.profile(), images=[entry])
        self.post.assert_called_once()
        sent = self.send(initial)
        linked, _ = self.action(sent, 'reply', 'reuse-front-photo', request_id=sent['requests'][-1]['request_id'],
            message='That front photo is of this offered phone.',
            images=[{**entry, 'association': 'seller_asserted_unit'}])
        self.post.assert_called_once()
        self.assertEqual(len(linked['images']), 1)
        self.assertEqual(len(self.predictions(linked)), 1)
        self.assertEqual(self.predictions(linked)[0]['evidence_id'], self.predictions(initial)[0]['evidence_id'])
        self.assertEqual(self.predictions(linked)[0]['association'], 'seller_asserted_unit')
        self.assert_unknown(linked)
        history = self.client.get(f"/trackers/{linked['tracker_id']}/history").json()
        self.assertEqual(self.predictions(history[0])[0]['association'], 'unknown')

    def test_same_image_conflicting_view_metadata_is_rejected_without_new_inference(self):
        initial = self.create(self.profile(), images=[synthetic_front(association='unknown')])
        sent = self.send(initial)
        body = {'event_id': 'conflicting-view', 'expected_revision': sent['revision'],
            'request_id': sent['requests'][-1]['request_id'], 'message': 'This is actually a back photo.',
            'images': [{**synthetic_front(), 'view': 'back'}]}
        rejected = self.client.post(f"/trackers/{sent['tracker_id']}/reply", json=body)
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.post.assert_called_once()
        self.assertEqual(self.client.get(f"/trackers/{sent['tracker_id']}").json(), sent)

    def test_reply_can_upgrade_unknown_front_metadata_and_preserve_skipped_prediction_history(self):
        original_image = synthetic_front(relevance='unknown', coverage='unknown')
        initial = self.create(self.profile(), images=[original_image])
        self.post.assert_not_called()
        skipped = copy.deepcopy(self.predictions(initial)[0])
        self.assertEqual(skipped['status'], 'skipped')
        sent = self.send(initial)
        upgraded, body = self.action(sent, 'reply', 'confirm-front-metadata',
            request_id=sent['requests'][-1]['request_id'], message='This is the complete front of the offered phone.',
            images=[{**original_image, 'relevance': 'phone_front', 'coverage': 'full'}])
        self.post.assert_called_once()
        observed = self.predictions(upgraded)
        self.assertEqual(len(observed), 2)
        self.assertIn(skipped, observed)
        accepted = next(row for row in observed if row['status'] == 'provisional')
        self.assertEqual(accepted['source_id'], 'reply_confirm-front-metadata')
        self.assertEqual(accepted['image_sha256'], skipped['image_sha256'])
        self.assertEqual(len(upgraded['images']), 1)
        self.assert_unknown(upgraded)
        replay = self.client.post(f"/trackers/{upgraded['tracker_id']}/reply", json=body)
        self.assertEqual(replay.json(), upgraded)
        self.post.assert_called_once()
        history = self.client.get(f"/trackers/{upgraded['tracker_id']}/history").json()
        self.assertEqual(history[0], initial)
        self.assertEqual(self.predictions(history[0]), [skipped])

    def test_legacy_exterior_photo_can_be_explicitly_relabelled_front_in_seller_reply(self):
        original_image = {key: value for key, value in synthetic_front().items()
                          if key not in ('relevance', 'coverage')} | {'view': 'exterior'}
        initial = self.create(goals={'no_cracks': True}, images=[original_image])
        self.post.assert_not_called()
        self.assertEqual(self.predictions(initial), [])
        sent = self.send(initial)
        upgraded, _ = self.action(sent, 'reply', 'legacy-photo-front',
            request_id=sent['requests'][-1]['request_id'], message='This supplied exterior photo shows the complete front.',
            images=[{**original_image, 'view': 'front_screen', 'relevance': 'phone_front', 'coverage': 'full'}])
        self.post.assert_called_once()
        self.assertEqual(len(upgraded['images']), 1)
        self.assertEqual(upgraded['images'][0]['view'], 'front_screen')
        metadata_history = upgraded['images'][0]['metadata_history']
        self.assertEqual(metadata_history[-1]['previous_view'], 'exterior')
        self.assertEqual(metadata_history[-1]['source_id'], 'reply_legacy-photo-front')
        self.assertEqual(self.predictions(upgraded)[0]['source_id'], 'reply_legacy-photo-front')
        self.assertEqual(upgraded['snapshot'], initial['snapshot'])
        self.assertEqual(finding(upgraded['analysis'], 'screen')['requirement_status'], 'UNKNOWN')
        history = self.client.get(f"/trackers/{upgraded['tracker_id']}/history").json()
        self.assertEqual(history[0]['images'][0]['view'], 'exterior')
        self.assertEqual(self.predictions(history[0]), [])

    def test_settings_image_cannot_be_relabelled_front_or_mutate_reply_facts_and_history(self):
        original_image = picture('Battery Health\nMaximum Capacity 92%')
        initial = self.create(self.profile(battery=criterion(90)), images=[original_image])
        sent = self.send(initial)
        prior_history = self.client.get(f"/trackers/{sent['tracker_id']}/history").json()
        body = {'event_id': 'settings-relabeled-front', 'expected_revision': sent['revision'],
                'request_id': sent['requests'][-1]['request_id'], 'message': 'Now this is a front phone photo.',
                'images': [{**original_image, 'view': 'front_screen', 'relevance': 'phone_front', 'coverage': 'full'}],
                'listing_facts': {'model': 'iPhone 14', 'storage_gb': 256}}
        rejected = self.client.post(f"/trackers/{sent['tracker_id']}/reply", json=body)
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.post.assert_not_called()
        self.assertEqual(self.client.get(f"/trackers/{sent['tracker_id']}").json(), sent)
        self.assertEqual(self.client.get(f"/trackers/{sent['tracker_id']}/history").json(), prior_history)

    def test_unavailable_prediction_can_retry_in_reply_without_erasing_failure_or_repeating_event(self):
        self.post.side_effect = httpx.ReadTimeout('Synthetic initial Vision outage')
        entry = synthetic_front()
        initial = self.create(self.profile(battery=criterion(90)), images=[entry])
        failure = copy.deepcopy(self.predictions(initial)[0])
        self.assertEqual(failure['status'], 'unavailable')
        sent = self.send(initial)
        self.post.side_effect = self.mock_prediction
        retried, body = self.action(sent, 'reply', 'retry-vision',
            request_id=sent['requests'][-1]['request_id'], message='Please review this same complete front photo.', images=[entry])
        self.assertEqual(self.post.call_count, 2)
        observed = self.predictions(retried)
        self.assertEqual(len(observed), 2)
        self.assertIn(failure, observed)
        successful = next(row for row in observed if row['status'] == 'provisional')
        self.assertEqual(successful['source_id'], 'reply_retry-vision')
        self.assertNotEqual(failure['evidence_id'], successful['evidence_id'])
        self.assertEqual(failure['image_sha256'], successful['image_sha256'])
        self.assert_unknown(retried)
        replay = self.client.post(f"/trackers/{retried['tracker_id']}/reply", json=body)
        self.assertEqual(replay.json(), retried)
        self.assertEqual(self.post.call_count, 2)
        history = self.client.get(f"/trackers/{retried['tracker_id']}/history").json()
        self.assertEqual(self.predictions(history[0]), [failure])

    def test_complete_associated_front_suppresses_duplicate_seller_photo_for_both_labels(self):
        for label in ('crack', 'no_crack'):
            self.label = label
            with self.subTest(label=label):
                record = self.create(self.profile(), images=[synthetic_front()])
                self.assert_unknown(record)
                self.assertFalse(any(gap['field'] == 'visible_crack' for gap in record['analysis']['selected']))
                gap = next(gap for gap in record['analysis']['suppressed'] if gap['field'] == 'visible_crack')
                self.assertIn('buyer', gap['suppression_reason'])
                self.assertTrue(record['analysis']['screen_vision']['review_needed'])
                self.assertFalse(record['requests'])

    def test_duplicate_creation_images_merge_unknown_metadata_without_repeated_inference(self):
        unknown = synthetic_front(relevance='unknown', coverage='unknown')
        record = self.create(self.profile(), images=[unknown, synthetic_front()])
        self.post.assert_called_once()
        self.assertEqual(len(record['images']), 1)
        self.assertEqual(record['images'][0]['relevance'], 'phone_front')
        self.assertEqual(record['images'][0]['coverage'], 'full')
        self.assertEqual({row['status'] for row in self.predictions(record)}, {'skipped', 'provisional'})
        self.assert_unknown(record)

    def test_conflicting_known_coverage_is_rejected_without_overwriting_prior_evidence(self):
        initial = self.create(self.profile(battery=criterion(90)), images=[synthetic_front()])
        sent = self.send(initial)
        prior_history = self.client.get(f"/trackers/{sent['tracker_id']}/history").json()
        body = {'event_id': 'conflicting-coverage', 'expected_revision': sent['revision'],
                'request_id': sent['requests'][-1]['request_id'], 'message': 'The same image only covers part of the front.',
                'images': [synthetic_front(coverage='partial')]}
        rejected = self.client.post(f"/trackers/{sent['tracker_id']}/reply", json=body)
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.post.assert_called_once()
        self.assertEqual(self.client.get(f"/trackers/{sent['tracker_id']}").json(), sent)
        self.assertEqual(self.client.get(f"/trackers/{sent['tracker_id']}/history").json(), prior_history)

    def test_known_unit_and_sample_association_conflicts_are_rejected_without_history_changes(self):
        for prior, incoming in (('seller_asserted_unit', 'sample'), ('sample', 'seller_asserted_unit')):
            with self.subTest(prior=prior, incoming=incoming):
                self.post.reset_mock()
                initial = self.create(self.profile(battery=criterion(90)),
                    images=[synthetic_front(association=prior)])
                sent = self.send(initial)
                history = self.client.get(f"/trackers/{sent['tracker_id']}/history").json()
                body = {'event_id': 'conflicting-association', 'expected_revision': sent['revision'],
                        'request_id': sent['requests'][-1]['request_id'], 'message': 'Change association for this image.',
                        'images': [synthetic_front(association=incoming)]}
                rejected = self.client.post(f"/trackers/{sent['tracker_id']}/reply", json=body)
                self.assertEqual(rejected.status_code, 422, rejected.text)
                self.post.assert_called_once()
                self.assertEqual(self.client.get(f"/trackers/{sent['tracker_id']}").json(), sent)
                self.assertEqual(self.client.get(f"/trackers/{sent['tracker_id']}/history").json(), history)

    def test_seller_can_identify_unknown_photo_as_sample_without_rerunning_or_qualifying_evidence(self):
        initial = self.create(self.profile(), images=[synthetic_front(association='unknown')])
        original = copy.deepcopy(self.predictions(initial)[0])
        sent = self.send(initial)
        sampled, _ = self.action(sent, 'reply', 'photo-is-sample', request_id=sent['requests'][-1]['request_id'],
            message='That is a sample image, not the offered phone.', images=[synthetic_front(association='sample')])
        self.post.assert_called_once()
        self.assertEqual(sampled['images'][0]['association'], 'sample')
        self.assertEqual(sampled['images'][0]['association_history'][-1], {
            'source_id': 'reply_photo-is-sample', 'previous': 'unknown', 'current': 'sample'})
        observed = self.predictions(sampled)[0]
        self.assertEqual(observed['association'], 'sample')
        self.assertEqual(observed['evidence_id'], original['evidence_id'])
        self.assertEqual(observed['model_score'], original['model_score'])
        self.assert_unknown(sampled)
        self.assertFalse(sampled['analysis']['screen_vision']['observations'][0]['unit_associated'])
        history = self.client.get(f"/trackers/{sampled['tracker_id']}/history").json()
        self.assertEqual(self.predictions(history[0]), [original])
        self.assertEqual(history[0]['images'][0]['association'], 'unknown')

    def test_front_review_preserves_pending_profile_battery_request_and_accepts_real_ocr_reply(self):
        initial = self.create(self.profile(battery=criterion(90)), images=[synthetic_front()])
        sent = self.send(initial)
        pending = copy.deepcopy(next(request for request in sent['requests'] if request['status'] == 'AWAITING_REPLY'))
        reviewed, _ = self.action(sent, 'review-image', 'review-while-pending',
            image_id=initial['images'][0]['image_id'], visible_crack=False,
            front_screen_confirmed=True, sufficient_coverage=True)
        self.assertEqual(finding(reviewed['analysis'], 'screen')['requirement_status'], 'MET')
        self.assertEqual(reviewed['status'], 'AWAITING_REPLY')
        self.assertEqual(next(request for request in reviewed['requests'] if request['request_id'] == pending['request_id']), pending)
        replied, _ = self.action(reviewed, 'reply', 'pending-battery-ocr', request_id=pending['request_id'],
            message='This is the offered phone battery screen.', images=[picture('Battery Health\nMaximum Capacity 92%')])
        self.assertEqual(finding(replied['analysis'], 'battery')['requirement_status'], 'MET')
        self.assertEqual(finding(replied['analysis'], 'screen')['requirement_status'], 'MET')
        self.assertEqual(replied['analysis']['suitability'], 'SUITABLE')
        self.assertEqual(self.predictions(replied), self.predictions(initial))
        self.assertEqual(next(request for request in replied['requests'] if request['request_id'] == pending['request_id'])['status'], 'REPLIED')
        self.assertEqual(sum(bool(request['sent_at']) for request in replied['requests']), 1)

    def test_front_review_preserves_pending_legacy_battery_request_and_seller_reply(self):
        initial = self.create(goals={'minimum_battery': 90.0, 'no_cracks': True}, images=[synthetic_front()])
        sent = self.send(initial)
        pending = copy.deepcopy(next(request for request in sent['requests'] if request['status'] == 'AWAITING_REPLY'))
        reviewed, _ = self.action(sent, 'review-image', 'legacy-review-while-pending',
            image_id=initial['images'][0]['image_id'], visible_crack=False,
            front_screen_confirmed=True, sufficient_coverage=True)
        self.assertEqual(finding(reviewed['analysis'], 'screen')['requirement_status'], 'MET')
        self.assertEqual(reviewed['status'], 'AWAITING_REPLY')
        self.assertEqual(next(request for request in reviewed['requests'] if request['request_id'] == pending['request_id']), pending)
        replied, _ = self.action(reviewed, 'reply', 'legacy-pending-battery', request_id=pending['request_id'],
            message='This is the offered phone battery screen.', images=[picture('Battery Health\nMaximum Capacity 92%')])
        self.assertEqual(finding(replied['analysis'], 'battery')['requirement_status'], 'MET')
        self.assertEqual(finding(replied['analysis'], 'screen')['requirement_status'], 'MET')
        self.assertNotIn('buyer_profile', replied)
        self.assertEqual(self.predictions(replied), self.predictions(initial))

    def test_known_blank_or_invalid_image_abstention_cannot_be_overridden_by_full_human_flags(self):
        for reason in ('blank_or_uninformative_image', 'image dimensions are too small'):
            with self.subTest(reason=reason):
                entry = synthetic_front(blank=True)
                image = image_metadata(entry)
                self.post.side_effect = lambda *args, **kwargs: response(prediction(
                    image, finding='abstain', score=None, score_type=None, probabilities=None, reason=reason))
                initial = self.create(self.profile(), images=[entry])
                reviewed, _ = self.action(initial, 'review-image', 'blank-full-review',
                    image_id=initial['images'][0]['image_id'], visible_crack=False,
                    front_screen_confirmed=True, sufficient_coverage=True)
                self.assert_unknown(reviewed)
                self.assertEqual(self.predictions(reviewed)[0]['status'], 'abstained')
                selected = next(gap for gap in reviewed['analysis']['selected'] if gap['field'] == 'visible_crack')
                self.assertIsNotNone(selected['requested_artifact'])
                self.assertIsNone(selected['suppression_reason'])

    def test_low_confidence_abstention_does_not_prevent_explicit_valid_human_review(self):
        entry = synthetic_front()
        image = image_metadata(entry)
        self.post.side_effect = lambda *args, **kwargs: response(prediction(
            image, finding='abstain', score=None, score_type=None, probabilities=None,
            reason='below_validation_selected_threshold'))
        initial = self.create(self.profile(), images=[entry])
        reviewed, _ = self.action(initial, 'review-image', 'low-confidence-human-review',
            image_id=initial['images'][0]['image_id'], visible_crack=False,
            front_screen_confirmed=True, sufficient_coverage=True)
        self.assertEqual(finding(reviewed['analysis'], 'screen')['requirement_status'], 'MET')
        self.assertEqual(self.predictions(reviewed)[0]['status'], 'abstained')

    def test_failed_vision_keeps_tracking_and_screen_unknown(self):
        self.post.side_effect = httpx.ReadTimeout('Synthetic remote service timeout')
        record = self.create(self.profile(), images=[synthetic_front()])
        self.assert_unknown(record)
        observed = self.predictions(record)[0]
        self.assertEqual(observed['status'], 'unavailable')
        self.assertIsNone(observed['model_provenance'])
        self.assertTrue(record['tracker_id'])

    def test_legacy_reply_event_digest_replays_when_new_metadata_is_omitted(self):
        initial = self.create(goals={'no_cracks': True})
        sent = self.send(initial)
        old_image = {key: value for key, value in synthetic_front().items()
                     if key not in ('relevance', 'coverage')} | {'view': 'exterior'}
        # This is the exact Phase 2 wire digest shape. Seed an already-applied
        # event with that body to emulate upgrading an existing SQLite record.
        old_body = {'event_id': 'legacy-reply-digest', 'expected_revision': sent['revision'],
            'message': 'Attached photo.', 'request_id': sent['requests'][-1]['request_id'],
            'conversation_id': '', 'images': [old_image], 'context': None,
            'associated_image_ids': [], 'declined_fields': [], 'action': 'reply'}
        recorded = self.app.state.store.update(sent['tracker_id'], old_body['event_id'],
            sent['revision'], old_body, lambda record: record)
        submitted = {key: value for key, value in old_body.items() if key != 'action'}
        replay = self.client.post(f"/trackers/{sent['tracker_id']}/reply", json=submitted)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json(), recorded)
        self.post.assert_not_called()

    def test_legacy_review_event_digest_replays_without_new_false_flags(self):
        initial = self.create(goals={'no_cracks': True}, images=[{
            key: value for key, value in synthetic_front().items() if key not in ('relevance', 'coverage')
        } | {'view': 'exterior'}])
        old_body = {'event_id': 'legacy-review-digest', 'expected_revision': initial['revision'],
                    'image_id': initial['images'][0]['image_id'], 'visible_crack': False,
                    'action': 'human_image_review'}
        recorded = self.app.state.store.update(initial['tracker_id'], old_body['event_id'],
            initial['revision'], old_body, lambda record: record)
        submitted = {key: value for key, value in old_body.items() if key != 'action'}
        replay = self.client.post(f"/trackers/{initial['tracker_id']}/review-image", json=submitted)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json(), recorded)
        self.post.assert_not_called()

    def test_legacy_seller_statement_mode_does_not_promote_machine_observations(self):
        for label in ('crack', 'no_crack'):
            self.label = label
            with self.subTest(label=label):
                record = self.create(goals={'no_cracks': True, 'evidence': 'seller_statement'},
                                     images=[synthetic_front()])
                self.assertEqual(finding(record['analysis'], 'screen')['requirement_status'], 'UNKNOWN')
                self.assertEqual(len(self.predictions(record)), 1)

    def test_explicit_human_review_can_resolve_profile_screen_without_erasing_prediction(self):
        initial = self.create(self.profile(), images=[synthetic_front()])
        prior = copy.deepcopy(self.predictions(initial))
        reviewed, body = self.action(initial, 'review-image', 'review-front', image_id=initial['images'][0]['image_id'],
            visible_crack=False, front_screen_confirmed=True, sufficient_coverage=True)
        self.assertEqual(finding(reviewed['analysis'], 'screen')['requirement_status'], 'MET')
        self.assertEqual(self.predictions(reviewed), prior)
        self.assertFalse(reviewed['analysis']['all_device_facts_independently_verified'])
        replay = self.client.post(f"/trackers/{initial['tracker_id']}/review-image", json=body)
        self.assertEqual(replay.json(), reviewed)
        history = self.client.get(f"/trackers/{initial['tracker_id']}/history").json()
        self.assert_unknown(history[0])
        self.assertEqual(history[-1], reviewed)

    def test_human_observed_crack_is_authoritative_when_uncalibrated_classifier_suggests_no_crack(self):
        self.label, self.score = 'no_crack', 0.999
        initial = self.create(self.profile(), images=[synthetic_front()])
        reviewed, _ = self.action(initial, 'review-image', 'review-model-disagreement',
            image_id=initial['images'][0]['image_id'], visible_crack=True,
            front_screen_confirmed=True, sufficient_coverage=True)
        row = finding(reviewed['analysis'], 'screen')
        self.assertEqual(row['requirement_status'], 'UNMET')
        self.assertEqual(row['evidence_status'], 'SUPPORTED')
        self.assertEqual(reviewed['analysis']['suitability'], 'UNSUITABLE')
        self.assertEqual(self.predictions(reviewed), self.predictions(initial))
        self.assertTrue(reviewed['analysis']['screen_vision']['provisional_disagreement'])
        self.assertFalse(reviewed['analysis']['all_device_facts_independently_verified'])

    def test_negative_review_needs_explicit_front_confirmation_and_adequate_coverage(self):
        for entry, front, coverage in ((synthetic_front(), False, True),
                                      (synthetic_front(), True, False),
                                      (synthetic_front(coverage='partial'), True, False)):
            with self.subTest(entry_coverage=entry['coverage'], front=front, coverage=coverage):
                record = self.create(self.profile(), images=[entry])
                reviewed, _ = self.action(record, 'review-image', 'review-limited',
                    image_id=record['images'][0]['image_id'], visible_crack=False,
                    front_screen_confirmed=front, sufficient_coverage=coverage)
                self.assert_unknown(reviewed)

    def test_positive_human_review_can_identify_visible_crack_on_partial_front(self):
        initial = self.create(self.profile(), images=[synthetic_front(coverage='partial')])
        reviewed, _ = self.action(initial, 'review-image', 'review-crack', image_id=initial['images'][0]['image_id'],
            visible_crack=True, front_screen_confirmed=True, sufficient_coverage=False)
        self.assertEqual(finding(reviewed['analysis'], 'screen')['requirement_status'], 'UNMET')
        self.assertEqual(reviewed['analysis']['suitability'], 'UNSUITABLE')
        self.assertEqual(self.predictions(reviewed)[0]['status'], 'uncertain')

    def test_invalid_input_metadata_is_rejected_before_model_request(self):
        for change in ({'view': 'stock_photo'}, {'relevance': 'definitely_valid'}, {'coverage': 'complete'},
                       {'coverage': True}):
            with self.subTest(change=change):
                result = self.client.post('/trackers', json=payload(goals={}, images=[{**synthetic_front(), **change}]))
                self.assertEqual(result.status_code, 422, result.text)
        self.post.assert_not_called()

    def test_phase0_screen_cases_reuse_public_profiles_and_snapshots_without_gold_leakage(self):
        directory = ROOT / 'test/fixtures/p0_workflow_v1'
        before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.iterdir() if p.is_file()}
        wanted = {'p0-025-vision-crack-then-confirmed', 'p0-026-vision-no-crack-not-proof',
                  'p0-027-partial-screen-coverage', 'p0-030-vision-abstain-then-new-image'}
        count = 0
        for line in (directory / 'cases.jsonl').read_text().splitlines():
            case = json.loads(line)
            if case['case_id'] not in wanted:
                continue
            # Explicit public-input allowlist. Expected/truth/gold and fixture
            # Vision/OCR annotations are not sent to assessment or inference.
            profile = self.profile(screen=case['buyer_preferences']['screen'])
            snapshot = case['listing_snapshot']
            with self.subTest(case=case['case_id']):
                record = self.create(profile, title=snapshot['title'], description=snapshot['description'],
                    listing_id=snapshot['listing_id'], images=[synthetic_front()])
                self.assert_unknown(record)
                self.assertEqual(self.predictions(record)[0]['status'], 'provisional')
            count += 1
        self.assertEqual(count, len(wanted))
        self.assertEqual(before, {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                  for p in directory.iterdir() if p.is_file()})


if __name__ == '__main__':
    unittest.main()
