import base64
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from inspectbeforebuy_api.goal_media import GoalMedia, battery_reading
from inspectbeforebuy_api.goal_messages import GoalMessages
from inspectbeforebuy_api.tracking_store import Store
from test.test_goal_input import InputServiceTests
from test.test_goal_messages import GoalMessageTests, FakeAccount


def photo():
    stream = BytesIO()
    Image.new('RGB', (100, 160), 'white').save(stream, format='PNG')
    return stream.getvalue()


def words(label='Maximum Capacity', value='95%', *, value_top=100):
    result = [{'text': '73%', 'left': 850, 'top': 10, 'width': 60, 'height': 30}]
    for index, text in enumerate(label.split()):
        result.append({'text': text, 'left': 50 + 150 * index, 'top': 100, 'width': 140, 'height': 30})
    result.append({'text': value, 'left': 800, 'top': value_top, 'width': 80, 'height': 30})
    return result


def inspected(raw, rows):
    return {'sha256': hashlib.sha256(raw).hexdigest(), 'ocr_text': ' '.join(row['text'] for row in rows),
        'ocr_attempts': [{'mode': 6, 'words': rows}], 'error': None}


class GeometryTests(unittest.TestCase):
    def test_iphone_and_pixel_capacity_match_same_row_not_charge(self):
        for label in ('Maximum Capacity', 'Battery capacity'):
            result = battery_reading({'ocr_attempts': [{'mode': 6, 'words': words(label)}]})
            self.assertEqual(result['value'], 95)

    def test_charge_only_distant_percent_unreadable_and_conflicting_values_stay_unknown(self):
        for rows in (words('Battery charge'), words(value_top=400), [],
                words() + [{'text': '89%', 'left': 900, 'top': 100, 'width': 70, 'height': 30}]):
            self.assertIsNone(battery_reading({'ocr_attempts': [{'mode': 6, 'words': rows}]}))

    def test_separate_percent_token_and_range_validation(self):
        rows = words(value='90') + [{'text': '%', 'left': 880, 'top': 100, 'width': 20, 'height': 30}]
        self.assertEqual(battery_reading({'ocr_attempts': [{'mode': 6, 'words': rows}]})['value'], 90)
        rows[-1]['top'] = 400
        self.assertIsNone(battery_reading({'ocr_attempts': [{'mode': 6, 'words': rows}]}))
        self.assertIsNone(battery_reading({'ocr_attempts': [{'mode': 6, 'words': words(value='195%')}]}))

    def test_label_words_on_different_lines_and_unread_chinese_do_not_establish_capacity(self):
        rows = words(value_top=150)
        rows[2]['top'] = 200
        for candidate in (rows, words('最大容量')):
            self.assertIsNone(battery_reading({'ocr_attempts': [{'mode': 6, 'words': candidate}]}))


class GoalMediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.raw = photo()
        self.entry = {'data_base64': base64.b64encode(self.raw).decode(), 'view': 'other', 'association': 'unknown'}
        self.calls = []
        def inspector(entry, root, **kwargs):
            self.calls.append(entry)
            return inspected(self.raw, words())
        self.media = GoalMedia(self.store, inspector=inspector)

    def tearDown(self):
        self.temp.cleanup()

    def process(self, message='one', text=''):
        return self.media.process('alice', 'goal', 'candidate', 'item', message, [self.entry], text=text)

    def test_raw_bytes_binding_and_sha_cache_across_distinct_messages(self):
        first = self.process()
        second = self.process('two')
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(first['images'][0]['cache_hit'])
        self.assertTrue(second['images'][0]['cache_hit'])
        self.assertEqual(first['evidence'][0]['attribute'], 'battery_health_pct')
        self.assertEqual(first['evidence'][0]['value'], 95)
        self.assertEqual(self.store.artifacts.read(first['images'][0]['sha256']), self.raw)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM purchase_goal_message_images').fetchone()[0], 2)
            self.assertIsNotNone(db.execute("SELECT 1 FROM artifact_references WHERE owner_kind='goal_photo'").fetchone())

    def test_wrong_unit_text_prevents_current_unit_observation_even_with_cached_ocr(self):
        self.process()
        result = self.process('two', 'This is another phone, not the offered unit.')
        self.assertEqual(result['evidence'][0]['attribute'], 'image_review_required')
        self.assertEqual(result['evidence'][0]['certainty'], 'uncertain')
        self.assertIsNone(result['images'][0]['reading'])
        self.assertEqual(len(self.calls), 1)

    def test_historical_screenshot_captions_do_not_promote_cached_ocr_to_current_evidence(self):
        self.process()
        captions = [
            'This is an old screenshot; current battery health is unknown.',
            'This is the previous screenshot of this phone.',
            "This is last year's screenshot of this phone.",
            'This screenshot was taken last month; I cannot check it now.',
            '这是去年截的图，现在的电池健康度不确定。',
        ]
        for index, caption in enumerate(captions):
            with self.subTest(caption=caption):
                result = self.process('historical-' + str(index), caption)
                self.assertEqual(result['evidence'][0]['attribute'], 'image_review_required')
                self.assertEqual(result['evidence'][0]['time'], 'unknown')
                self.assertEqual(result['images'][0]['association'], 'review_required')
                self.assertIsNone(result['images'][0]['reading'])
                self.assertEqual(self.store.artifacts.read(result['images'][0]['sha256']), self.raw)
        current = self.process('current-again', 'Here is the current screenshot.')
        self.assertEqual(current['evidence'][0]['value'], 95)
        self.assertEqual(len(self.calls), 1)

    def test_phone_history_does_not_disqualify_a_current_screenshot(self):
        for index, caption in enumerate([
                'I bought this phone last year. Here is the current screenshot.',
                'I replaced the battery last month; this screenshot was taken today.',
                '去年买的手机，这是刚截的图。']):
            with self.subTest(caption=caption):
                result = self.process('current-' + str(index), caption)
                self.assertEqual(result['evidence'][0]['attribute'], 'battery_health_pct')
                self.assertEqual(result['evidence'][0]['value'], 95)

    def test_invalid_but_downloaded_bytes_are_preserved_for_review(self):
        self.entry['data_base64'] = base64.b64encode(b'not an image').decode()
        result = self.process()
        self.assertEqual(result['evidence'][0]['attribute'], 'image_review_required')
        self.assertEqual(self.calls, [])
        self.assertEqual(self.store.artifacts.read(result['images'][0]['sha256']), b'not an image')

    def test_one_invalid_attachment_keeps_other_image_and_review_signal(self):
        result = self.media.process('alice', 'goal', 'candidate', 'item', 'mixed',
            [{'data_base64': 'not base64'}, self.entry])
        self.assertEqual(len(result['images']), 1)
        self.assertEqual(len(result['errors']), 1)
        self.assertEqual({entry['attribute'] for entry in result['evidence']}, {'image_review_required', 'battery_health_pct'})

    def test_unreadable_front_photo_does_not_claim_battery_or_screen_condition(self):
        self.media.inspector = lambda entry, root, **kwargs: inspected(self.raw, [])
        self.entry['view'] = 'front_screen'
        result = self.process()
        self.assertEqual(result['images'][0]['processing_status'], 'image_review_required')
        self.assertEqual([entry['attribute'] for entry in result['evidence']], ['image_review_required'])

    def test_real_local_ocr_from_fixture_does_not_require_manifest_or_expected_values(self):
        raw = (Path(__file__).parent / 'fixtures/golden_v1/battery_92.png').read_bytes()
        media = GoalMedia(self.store)
        result = media.process('alice', 'goal', 'candidate', 'item', 'real-ocr',
            [{'data_base64': base64.b64encode(raw).decode()}])
        self.assertEqual(result['evidence'][0]['attribute'], 'battery_health_pct')
        self.assertEqual(result['evidence'][0]['value'], 92)
        historical = media.process('alice', 'goal', 'candidate', 'item', 'real-ocr-historical',
            [{'data_base64': base64.b64encode(raw).decode()}], text='This is an old screenshot of this phone.')
        self.assertTrue(historical['images'][0]['cache_hit'])
        self.assertEqual(historical['evidence'][0]['attribute'], 'image_review_required')
        self.assertIsNone(historical['images'][0]['reading'])


class GoalImageMessageTests(InputServiceTests):
    prepare = GoalMessageTests.prepare

    def image_setup(self, rows=None):
        self.goal_id, self.candidate_id, payload = self.prepare()
        self.raw = photo()
        self.image_reads, self.ocr_reads = [], []
        def images(reply):
            self.image_reads.append(reply['messageId'])
            return [{'data_base64': base64.b64encode(self.raw).decode()}]
        def inspector(entry, root, **kwargs):
            self.ocr_reads.append(entry)
            return inspected(self.raw, rows if rows is not None else words())
        self.provider.images = images
        self.messages = GoalMessages(self.service, accounts=FakeAccount(), client_factory=lambda _: self.provider,
            image_processor=inspector)
        self.messages.send('alice', self.goal_id, self.candidate_id, payload)

    def reply(self, identity, text=None):
        reply = {'messageId': identity, 'senderUsername': 'fixture-seller', 'recipientUsername': 'buyer-alice',
            'createdDate': datetime.now(timezone.utc).isoformat(), 'messageMedia': [{'mediaType': 'IMAGE', 'mediaUrl': 'https://i.ebayimg.com/image.png'}]}
        if text is not None:
            reply['messageBody'] = text
        self.provider.reply.append(reply)
        self.messages.poll('alice', self.goal_id, self.candidate_id)

    def latest_evidence(self):
        with self.repo.store.connect() as db:
            row = db.execute('SELECT payload FROM purchase_goal_jobs WHERE candidate_id=? ORDER BY rowid DESC LIMIT 1', (self.candidate_id,)).fetchone()
        return json.loads(row[0])['evidence']

    def drain(self):
        for _ in range(100):
            if not self.service.worker.run_once():
                return
        self.fail('worker did not become idle')

    def test_pure_image_reply_applies_local_ocr_and_duplicate_poll_does_no_more_work(self):
        self.image_setup()
        self.reply('image-only')
        evidence = self.latest_evidence()
        self.assertEqual(evidence[0]['attribute'], 'battery_health_pct')
        self.assertEqual(evidence[0]['value'], 95)
        self.messages.poll('alice', self.goal_id, self.candidate_id)
        self.assertEqual(len(self.image_reads), 1)
        self.assertEqual(len(self.ocr_reads), 1)
        self.drain()
        detail = self.service.detail('alice', self.goal_id, self.candidate_id)
        battery = next(check for check in detail['investigation']['checks'].values()
            if check['attribute'] == 'battery_health_pct')
        self.assertEqual(battery['requirement_status'], 'MET')
        self.assertIn(self.candidate_id, self.service.view('alice', self.goal_id)['recommendations'])
        saved = self.messages.list('alice', self.goal_id, self.candidate_id)['incoming'][0]
        self.assertEqual(saved['status'], 'APPLIED')
        self.assertFalse(saved['image_review_required'])

    def test_same_image_in_later_message_uses_cache_and_keeps_message_binding(self):
        self.image_setup()
        self.reply('first')
        self.drain()
        self.reply('second')
        self.assertEqual(len(self.image_reads), 2)
        self.assertEqual(len(self.ocr_reads), 1)
        with self.repo.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM purchase_goal_message_images').fetchone()[0], 2)

    def assert_image_review(self):
        entries = self.latest_evidence()
        self.assertTrue(any(e['attribute'] == 'image_review_required' for e in entries))
        self.assertFalse(any(e['attribute'] == 'battery_health_pct' and e['kind'] == 'observation' for e in entries))

    def test_charge_only_image_is_saved_for_review(self):
        self.image_setup(words('Battery charge'))
        self.reply('charge-only')
        self.assert_image_review()

    def test_wrong_unit_image_is_saved_for_review(self):
        self.image_setup()
        self.reply('wrong-unit', '这张是另一台手机的样例。')
        self.assert_image_review()

    def test_new_message_with_historical_screenshot_requires_review_and_replays_once(self):
        self.image_setup()
        self.reply('historical-screenshot', 'This screenshot was taken last year; current battery health is unknown.')
        self.assert_image_review()
        saved = self.messages.list('alice', self.goal_id, self.candidate_id)['incoming'][0]
        self.assertEqual(saved['status'], 'APPLIED')
        self.assertTrue(saved['image_review_required'])
        self.assertIsNone(saved['images'][0]['reading'])
        self.assertEqual(self.repo.store.artifacts.read(saved['images'][0]['sha256']), self.raw)
        self.messages.poll('alice', self.goal_id, self.candidate_id)
        self.assertEqual(len(self.image_reads), 1)
        self.assertEqual(len(self.ocr_reads), 1)
        self.drain()
        detail = self.service.detail('alice', self.goal_id, self.candidate_id)
        battery = next(check for check in detail['investigation']['checks'].values()
            if check['attribute'] == 'battery_health_pct')
        self.assertEqual(battery['requirement_status'], 'UNKNOWN')
        self.assertNotIn(self.candidate_id, self.service.view('alice', self.goal_id)['recommendations'])

    def test_text_and_pixel_image_keep_seller_statement_and_ocr_observation(self):
        self.image_setup(words('Battery capacity', '90%'))
        self.reply('pixel-image', 'Here is the battery information.')
        entries = self.latest_evidence()
        self.assertEqual(entries[0]['kind'], 'seller_statement')
        self.assertEqual(entries[1]['attribute'], 'battery_health_pct')
        self.assertEqual(entries[1]['value'], 90)

    def test_old_image_message_timestamp_is_rejected_before_download(self):
        self.image_setup()
        self.provider.reply = [{'messageId': 'old-image', 'senderUsername': 'fixture-seller',
            'recipientUsername': 'buyer-alice', 'createdDate': '2000-01-01T00:00:00Z',
            'messageMedia': [{'mediaType': 'IMAGE'}]}]
        with self.assertRaisesRegex(ValueError, 'timestamp_invalid'):
            self.messages.poll('alice', self.goal_id, self.candidate_id)
        self.assertEqual(self.image_reads, [])
        self.assertEqual(self.ocr_reads, [])

    def test_bad_media_keeps_review_signal_and_wrong_party_does_not_download(self):
        self.image_setup()
        def broken(reply):
            raise ValueError('message_image_download_failed')
        self.provider.images = broken
        self.reply('download-failed')
        self.assertEqual(self.latest_evidence()[0]['attribute'], 'image_review_required')
        self.drain()
        self.provider.reply = [{'messageId': 'bad-party', 'senderUsername': 'someone-else',
            'recipientUsername': 'buyer-alice', 'createdDate': datetime.now(timezone.utc).isoformat(),
            'messageMedia': [{'mediaType': 'IMAGE'}]}]
        with self.assertRaisesRegex(ValueError, 'party_mismatch'):
            self.messages.poll('alice', self.goal_id, self.candidate_id)
