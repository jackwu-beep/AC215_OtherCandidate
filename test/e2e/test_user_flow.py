import base64
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import time
import unittest
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
from PIL import Image
from playwright.sync_api import expect, sync_playwright

from scripts.run_local import LocalStack, ROOT


ASSETS = ROOT / 'services/app/src/inspectbeforebuy_app/demo_assets'
MAX_PHOTO = 4 * 1024 * 1024


class UserFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = Path(os.environ['IBB_E2E_STATE_DIR'])
        cls.config = json.loads((cls.state / 'config.json').read_text())
        cls.stack = LocalStack(cls.state, cls.config['project'])
        cls.urls = cls.stack.urls()
        cls.output = Path(os.environ['IBB_E2E_OUTPUT'])
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()
        expect.set_options(timeout=45000)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.goals = []
        self.client = httpx.Client(base_url=self.urls['api'], trust_env=False, timeout=30,
            headers={'Authorization': 'Bearer ' + self.config['tokens']['demo']})
        self.addCleanup(self.client.close)
        self.addCleanup(self.close_goals)
        self.context = self.browser.new_context(viewport={'width': 1440, 'height': 1100})
        self.context.tracing.start(screenshots=True, snapshots=True, sources=True)
        self.page = self.context.new_page()
        self.page.set_default_timeout(45000)

    def tearDown(self):
        name = self._testMethodName
        self.capture(name)
        self.context.tracing.stop(path=str(self.output / (name + '.zip')))
        self.context.close()

    def capture(self, name):
        self.page.screenshot(path=str(self.output / (name + '.png')), full_page=True,
            mask=[self.page.get_by_label('Private access token', exact=True)], mask_color='#dce5df')

    def call(self, method, path, data=None, status=200, **kwargs):
        response = self.client.request(method, path, json=data, **kwargs)
        self.assertEqual(response.status_code, status, response.text[:1000])
        return response.json()

    def goal(self, identity):
        return self.call('GET', '/v1/goals/' + identity)

    def wait_goal(self, identity, predicate):
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            result = self.goal(identity)
            if predicate(result):
                return result
            time.sleep(.5)
        self.fail('Goal did not reach expected state: ' + json.dumps({
            **{key: result.get(key) for key in ('phase', 'last_error', 'recommendations', 'quota_wait')},
            'candidates': [{key: row.get(key) for key in ('candidate_id', 'status', 'failure_reason')}
                for row in result['candidates']]}))

    def ready(self, identity):
        return self.wait_goal(identity, lambda goal: len(goal['recommendations']) == 2)

    def close_goals(self):
        for identity in self.goals:
            for attempt in range(8):
                goal = self.goal(identity)
                if goal['lifecycle'] != 'OPEN':
                    break
                response = self.client.post('/v1/goals/' + identity + '/actions',
                    json={'event_id': uuid4().hex, 'expected_revision': goal['revision'], 'action': 'cancel'})
                if response.status_code == 409 and response.json().get('detail') == 'purchase_goal_changed':
                    time.sleep(.05)
                    continue
                self.assertEqual(response.status_code, 200, response.text[:1000])
                self.assertEqual(self.goal(identity)['lifecycle'], 'CANCELLED')
                break
            else:
                self.fail('Goal kept changing during cancellation: ' + identity)

    def create(self, request='iPhone 13 at most USD 200 before tax', **values):
        data = {'event_id': uuid4().hex, 'request': request, 'category': 'phone', 'budget_scope': 'before_tax',
            'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd',
                'operator': 'lte', 'target': 200, 'evidence_kind': 'seller_statement'}], **values}
        result = self.call('POST', '/v1/goals', data, status=201)
        self.goals.append(result['goal_id'])
        return result

    def login(self, identity=None, owner='demo'):
        self.page.goto(self.urls['app'] + ('/?goal_id=' + identity if identity else '/'))
        token = self.page.get_by_label('Private access token', exact=True)
        # Streamlit streams the input before the form's submit button. Enter can
        # only submit after the form has a mounted, enabled submit control.
        submit = self.page.get_by_role('button', name='Continue', exact=True)
        expect(submit).to_be_visible()
        expect(submit).to_be_enabled()
        token.fill(self.config['tokens'][owner])
        token.press('Enter')
        expect(self.page.get_by_text('Local demo · fixed iPhone 13', exact=False)).to_be_visible()

    def open_photo(self, identity, candidate=None):
        self.login(identity)
        self.page.get_by_role('tab', name='Meets conditions', exact=False).click()
        card = self.page.locator('.st-key-candidate_card_' + candidate['candidate_id']) if candidate else self.page
        card.get_by_role('button', name='Review investigation', exact=True).first.click()
        expect(self.page.get_by_role('dialog')).to_be_visible()
        self.page.get_by_text('Questions and evidence', exact=True).click()
        self.page.get_by_text('Inspect a phone screen photo', exact=True).click()
        expect(self.page.get_by_role('group', name='Photo of the offered unit')).to_be_visible()

    def selected_candidate(self, goal):
        headings = self.page.get_by_role('dialog').get_by_role('heading').all_text_contents()
        return next(row for row in goal['candidates'] if row['title'] in headings)

    def upload(self, name, raw, mime='image/jpeg'):
        picker = self.page.get_by_role('group', name='Photo of the offered unit')
        remove = picker.get_by_role('button', name='Remove', exact=True)
        if remove.count():
            remove.click()
            expect(remove).to_have_count(0)
            expect(self.page.get_by_text('Model finding:', exact=False)).to_have_count(0)
        picker.locator('input[type=file]').set_input_files(
            {'name': name, 'mimeType': mime, 'buffer': raw})

    def photo_path(self, goal, candidate, sha=None):
        path = '/v1/goals/' + goal['goal_id'] + '/candidates/' + candidate['candidate_id']
        return path + ('/photos/' + sha if sha else '/inspect-photo')

    def assert_original(self, goal, candidate, raw):
        sha = hashlib.sha256(raw).hexdigest()
        result = self.client.get(self.photo_path(goal, candidate, sha))
        self.assertEqual(result.status_code, 200, result.text[:200] if result.status_code != 200 else '')
        self.assertEqual(result.content, raw)
        self.assertEqual(result.headers['cache-control'], 'private, no-store')
        return sha

    def test_browser_purchase_photo_inference_and_restart(self):
        self.login()
        request = self.page.get_by_label('What do you want to buy, and what matters?', exact=True)
        request.fill('iPhone 13 at most USD 200 before tax')
        expect(request).to_be_focused()
        self.page.get_by_role('button', name='Start search', exact=True).click()
        self.page.wait_for_url(re.compile(r'.*[?&]goal_id=.+'))
        identity = parse_qs(urlparse(self.page.url).query)['goal_id'][0]
        self.goals.append(identity)
        expect(self.page.get_by_role('button', name='Apply confirmed instruction', exact=True)).to_have_count(0)
        goal = self.ready(identity)
        self.assertEqual(goal['budget_scope'], 'before_tax')
        self.assertEqual(goal['requirements'][0]['evidence_kind'], 'seller_statement')
        self.assertTrue(goal['model_guidance'])
        self.assertNotIn('error_type', goal['catalog_receipt'])
        expect(self.page.get_by_text('2 options have enough reviewed evidence.', exact=False)).to_be_visible()
        self.page.get_by_text('Reference guidance', exact=True).click()
        expect(self.page.get_by_role('link', name=goal['model_guidance'][0]['title'], exact=True).first).to_be_visible()
        self.page.get_by_role('tab', name='Meets conditions', exact=False).click()
        self.page.locator('[class*="st-key-candidate_card_"]').first.scroll_into_view_if_needed()
        self.capture('purchase-board')
        self.page.get_by_role('button', name='Review investigation', exact=True).first.click()
        self.page.get_by_text('Questions and evidence', exact=True).click()
        self.page.get_by_text('Inspect a phone screen photo', exact=True).click()
        candidate = self.selected_candidate(goal)
        jpg = (ASSETS / 'screen_cracked.jpg').read_bytes()
        png_stream = BytesIO()
        png = Image.open(BytesIO(jpg))
        png.thumbnail((1600, 1600))
        png.save(png_stream, format='PNG')
        self.assertLessEqual(len(png_stream.getvalue()), MAX_PHOTO)
        cases = [('screen.png', png_stream.getvalue(), 'image/png', 'crack'),
            ('screen.jpg', jpg, 'image/jpeg', 'crack'),
            ('screen.jpeg', (ASSETS / 'screen_intact.jpeg').read_bytes(), 'image/jpeg', 'no_crack')]
        for name, raw, mime, finding in cases:
            with self.subTest(name=name):
                self.upload(name, raw, mime)
                button = self.page.get_by_role('button', name='Check screen photo', exact=True)
                expect(button).to_be_visible()
                button.click()
                expect(self.page.get_by_text('Model finding: ' + finding, exact=True)).to_be_visible()
                self.assert_original(goal, candidate, raw)
                self.page.get_by_text('Model finding: ' + finding, exact=True).scroll_into_view_if_needed()
                self.capture('prediction-' + name.replace('.', '-'))
        before = self.goal(identity)
        self.page.reload()
        self.login(identity)
        self.stack.run('restart', 'db', 'qdrant', 'rag', 'vision', 'api', 'app')
        # The supported startup entry refreshes dynamic ports and browser URLs.
        self.stack.up()
        bootstrap = self.stack.run('exec', '-T', 'rag', 'cat', '/workspace/bootstrap.json', capture_output=True, text=True)
        self.assertTrue(json.loads(bootstrap.stdout)['reused'])
        self.urls.update(self.stack.urls())
        self.client.base_url = self.urls['api']
        self.assert_public_api_url()
        after = self.goal(identity)
        self.assertEqual(before['recommendations'], after['recommendations'])
        self.assertEqual(before['model_requests_used'], after['model_requests_used'])
        self.assertEqual(self.config, self.stack.config())
        self.assert_original(goal, candidate, jpg)
        self.open_photo(identity, candidate)
        self.page.get_by_text('Optional purchase history', exact=True).click()
        self.page.get_by_text('I bought this item on eBay', exact=True).click()
        expect(self.page.get_by_role('checkbox', name='I bought this item on eBay', exact=True)).to_be_checked()
        self.page.get_by_role('button', name='Save purchase outcome', exact=True).click()
        purchased = self.wait_goal(identity, lambda value: value['lifecycle'] == 'PURCHASED')
        self.assertEqual(purchased['selected_candidate_id'], candidate['candidate_id'])

    def test_mobile_login_is_visible_and_sidebar_reopens_after_login(self):
        self.page.set_viewport_size({'width': 375, 'height': 667})
        self.page.goto(self.urls['app'])
        token = self.page.get_by_label('Private access token', exact=True)
        expect(token).to_be_in_viewport()
        submit = self.page.get_by_role('button', name='Continue', exact=True)
        expect(submit).to_be_in_viewport()
        token.fill('00000000')
        submit.click()
        expect(self.page.get_by_text('That code didn’t work.', exact=False)).to_be_visible()
        expect(token).to_be_in_viewport()
        token.fill(self.config['tokens']['demo'])
        submit.click()
        expect(self.page.get_by_text('Local demo · fixed iPhone 13', exact=False)).to_be_visible()
        request = self.page.get_by_label('What do you want to buy, and what matters?', exact=True)
        expect(request).to_be_in_viewport()
        for width, height in [(375, 667), (768, 1024), (1024, 768)]:
            self.page.set_viewport_size({'width': width, 'height': height})
            expect(request).to_be_in_viewport()
            expect(self.page.get_by_role('button', name='Start search', exact=True)).to_be_visible()
            bounds = request.bounding_box()
            self.assertGreaterEqual(bounds['x'], 0)
            self.assertLessEqual(bounds['x'] + bounds['width'], width + 1)
        self.page.get_by_role('button', name='Start search', exact=True).click()
        expect(self.page.get_by_text('Enter at least 3 characters to describe your purchase.', exact=True)).to_be_visible()
        self.page.set_viewport_size({'width': 1440, 'height': 1100})
        self.login()
        sidebar = self.page.get_by_test_id('stSidebar')
        if sidebar.get_attribute('aria-expanded') == 'false':
            self.page.get_by_test_id('stExpandSidebarButton').click()
        sidebar.hover()
        self.page.get_by_test_id('stSidebarCollapseButton').get_by_role('button').click()
        # The sidebar must reopen without rendering a second password field.
        logout = sidebar.get_by_role('button', name='Sign out', exact=True)
        expect(token).to_have_count(0)
        expect(self.page.get_by_test_id('stSidebar')).to_have_attribute('aria-expanded', 'false')
        expect(logout).not_to_be_in_viewport()
        reopen = self.page.get_by_test_id('stExpandSidebarButton')
        expect(reopen).to_be_visible()
        reopen.click()
        expect(logout).to_be_in_viewport()
        self.capture('login-sidebar-restored')
        self.assert_public_api_url()
        self.login()

    def assert_public_api_url(self):
        # Check the actual running UI configuration rather than only its seed file.
        result = self.stack.run('exec', '-T', 'app', 'python', '-c',
            'import os; print(os.environ["GOALS_PUBLIC_API_URL"])', capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), self.urls['api'])

    def test_upload_limits_invalid_images_and_owner_isolation(self):
        goal = self.ready(self.create()['goal_id'])
        self.open_photo(goal['goal_id'])
        candidate = self.selected_candidate(goal)
        jpg = (ASSETS / 'screen_cracked.jpg').read_bytes()
        for name, raw, error in [('bad.gif', jpg, 'Choose a PNG, JPG, or JPEG photo.'),
                ('large.jpg', jpg + b'\0' * (MAX_PHOTO + 1 - len(jpg)), 'Choose a photo up to 4,194,304 bytes (4 MiB).'),
                ('empty.jpg', b'', 'This photo is empty.')]:
            self.upload(name, raw)
            expect(self.page.get_by_text(error, exact=True)).to_be_visible()
            expect(self.page.get_by_role('button', name='Check screen photo', exact=True)).to_have_count(0)
        exact = jpg + b'\0' * (MAX_PHOTO - len(jpg))
        self.upload('limit.JPG', exact)
        self.page.get_by_role('button', name='Check screen photo', exact=True).click()
        expect(self.page.get_by_text('Model finding: crack', exact=True)).to_be_visible()
        sha = self.assert_original(goal, candidate, exact)
        path = self.photo_path(goal, candidate)
        for encoded in ['%%%invalid', base64.b64encode(b'not an image').decode(),
                base64.b64encode(exact + b'\0').decode()]:
            self.call('POST', path, {'data_base64': encoded}, status=422)
        with httpx.Client(base_url=self.urls['api'], trust_env=False) as anonymous:
            self.assertEqual(anonymous.get('/v1/goals').status_code, 401)
        other = {'Authorization': 'Bearer ' + self.config['tokens']['other']}
        self.assertEqual(self.call('GET', '/v1/goals', headers=other), [])
        for route in ['/v1/goals/' + goal['goal_id'], self.photo_path(goal, candidate, sha)]:
            self.call('GET', route, status=404, headers=other)
        self.call('POST', path, {'data_base64': base64.b64encode(jpg).decode()}, status=404, headers=other)
        self.page.get_by_role('dialog').get_by_role('button', name='Close', exact=True).click()
        self.page.get_by_test_id('stSidebar').get_by_role('button', name='Sign out', exact=True).click()
        expect(self.page.get_by_label('Private access token', exact=True)).to_have_count(1)
        expect(self.page.get_by_role('button', name='Continue', exact=True)).to_be_enabled()
        self.page.get_by_label('Private access token', exact=True).fill(self.config['tokens']['other'])
        self.page.get_by_label('Private access token', exact=True).press('Enter')
        expect(self.page.get_by_text('Local demo · fixed iPhone 13', exact=False)).to_be_visible()
        expect(self.page.get_by_role('dialog')).to_have_count(0)
        expect(self.page.get_by_text('Apple iPhone 13 128GB Unlocked', exact=False)).to_have_count(0)

    def test_vision_failure_is_visible_and_recovery_preserves_evidence(self):
        goal = self.ready(self.create()['goal_id'])
        self.open_photo(goal['goal_id'])
        self.stack.run('stop', 'vision')
        try:
            self.upload('screen.jpg', (ASSETS / 'screen_cracked.jpg').read_bytes())
            self.page.get_by_role('button', name='Check screen photo', exact=True).click()
            expect(self.page.get_by_text('Photo model is unavailable.', exact=False)).to_be_visible()
            self.page.get_by_text('Photo model is unavailable.', exact=False).scroll_into_view_if_needed()
            self.capture('vision-unavailable')
            current = self.goal(goal['goal_id'])
            self.assertEqual(goal['recommendations'], current['recommendations'])
            self.assertEqual(goal['model_requests_used'], current['model_requests_used'])
        finally:
            self.stack.run('up', '-d', '--no-deps', '--wait', 'vision')
        self.page.get_by_role('button', name='Check screen photo', exact=True).click()
        expect(self.page.get_by_text('Model finding: crack', exact=True)).to_be_visible()

    def test_empty_results_rag_failure_and_recovery(self):
        self.stack.run('stop', 'rag')
        try:
            goal = self.wait_goal(self.create('Sony camera', category='camera', requirements=[])['goal_id'],
                lambda value: value.get('catalog_receipt', {}).get('error_type') and value.get('plan'))
            self.assertEqual(goal['candidates'], [])
            self.login(goal['goal_id'])
            expect(self.page.get_by_text('Reference guidance is temporarily unavailable.', exact=False)).to_be_visible()
            expect(self.page.get_by_text('No listings', exact=False).first).to_be_visible()
            self.page.get_by_text('No listings', exact=False).first.scroll_into_view_if_needed()
            self.capture('rag-unavailable-empty-results')
        finally:
            self.stack.run('up', '-d', '--no-deps', '--wait', 'rag')
        recovered = self.ready(self.create()['goal_id'])
        self.assertTrue(recovered['model_guidance'])
        self.assertNotIn('error_type', recovered['catalog_receipt'])

    def test_duplicate_submission_and_stale_revision(self):
        event = uuid4().hex
        first = self.create(event_id=event)
        duplicate = self.create(event_id=event)
        self.assertEqual(first['goal_id'], duplicate['goal_id'])
        goal = self.ready(first['goal_id'])
        data = {'event_id': uuid4().hex, 'expected_revision': goal['revision'] - 1, 'action': 'pause'}
        self.call('POST', '/v1/goals/' + goal['goal_id'] + '/actions', data, status=409)
        self.assertEqual(self.goal(goal['goal_id'])['lifecycle'], 'OPEN')
