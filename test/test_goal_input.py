from datetime import datetime, timezone
import tempfile
import unittest

from inspectbeforebuy_api.goal_input import GoalInputService, analyze
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Conflict, Store
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


class InputParserTests(unittest.TestCase):
    def test_budget_is_optional_and_unknown_budget_does_not_capture_the_deadline(self):
        for request in ['sony a7c2','A camera; I do not know my budget, within 10 days','我想买相机，预算还不确定，10天内决定']:
            draft=analyze({'request':request,'category':'camera','decision_days':10})
            self.assertTrue(draft['ready'],draft['clarifications'])
            self.assertFalse(any(r['attribute']=='total_price_usd' for r in draft['requirements']))

    def test_explicit_budget_field_is_preserved_and_conflicts_require_review(self):
        draft=analyze({'request':'sony a7c2','category':'camera','decision_days':10,'budget_usd':1500.0})
        self.assertTrue(draft['ready'])
        self.assertIn('USD 1500',draft['request'])
        self.assertEqual(next(r['target'] for r in draft['requirements'] if r['attribute']=='total_price_usd'),1500)
        self.assertFalse(analyze({'request':'A camera at most USD 200 within 3 days','budget_usd':300.0})['ready'])
        self.assertTrue(analyze({'request':'A camera around USD 1,200 within 3 days','budget_usd':1200.0})['ready'])
        for value in [0.0,-5.0,float('inf')]:
            with self.assertRaises(ValueError):
                analyze({'request':'A camera','budget_usd':value})
    def test_literal_request_and_timezone_deadline(self):
        draft = analyze({'request': 'A phone at most USD 200 before tax, battery at least 90%, at least 128 GB, within 3 days.'},
            clock=datetime(2026, 11, 2, 1, tzinfo=timezone.utc))
        self.assertTrue(draft['ready'])
        self.assertEqual(draft['budget_scope'], 'before_tax')
        self.assertEqual({r['attribute']: r['target'] for r in draft['requirements']},
            {'total_price_usd': 200, 'battery_health_pct': 90, 'storage_gb': 128})
        self.assertEqual(datetime.fromisoformat(draft['deadline_at']).date().isoformat(), '2026-11-04')

    def test_ambiguity_negation_transcription_and_delivery_do_not_activate(self):
        for text in ['A phone under USD 200 within 3 days', 'A phone around USD 200 within 3 days',
                'A phone not USD 200 within 3 days', 'A phone at most USD 200 or USD 300 within 3 days',
                'A phone at most EUR 200 within 3 days', 'A phone at most USD 200 delivered within 3 days']:
            with self.subTest(text=text):
                self.assertFalse(analyze({'request': text})['ready'])
        self.assertFalse(analyze({'request': 'A phone at most USD 200 within 3 days', 'source_kind': 'transcript'})['ready'])
        self.assertTrue(analyze({'request': 'A phone at most USD 200 within 3 days', 'source_kind': 'transcript', 'transcript_reviewed': True})['ready'])
        self.assertFalse(analyze({'request': 'A phone at most USD 200 within 3 days', 'decision_days': 7})['ready'])


class InputServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        worker = GoalWorker(Store(self.temp.name), goal_model=GoalFixture(), planner_model=StagingModel(),
            reviewer_model=StagingModel(), market=MarketFixture(), sources=FixtureSources([]))
        self.repo = worker.repo
        self.service = GoalService(worker)
        self.inputs = GoalInputService(self.service)

    def tearDown(self):
        self.temp.cleanup()

    def test_preview_is_read_only_and_commits_once(self):
        draft = self.inputs.preview('alice', {'request': 'A phone at most USD 200 before tax within 3 days'})
        self.assertEqual(self.repo.list('alice'), [])
        self.assertTrue(draft['ready'])
        first = self.inputs.commit('alice', draft['draft_id'], 'one')
        self.assertEqual(first, self.inputs.commit('alice', draft['draft_id'], 'one'))
        self.assertEqual(len(self.repo.list('alice')), 1)
        with self.assertRaises(ValueError):
            self.inputs.commit('alice', draft['draft_id'], 'different')
        with self.assertRaises(KeyError):
            self.inputs.commit('bob', draft['draft_id'], 'one')

    def test_optional_budget_can_be_added_changed_and_removed_without_losing_other_requirements(self):
        draft=self.inputs.preview('alice',{'request':'A phone, battery at least 90%, within 3 days','budget_scope':'before_tax'})
        self.assertTrue(draft['ready'])
        goal_id=self.inputs.commit('alice',draft['draft_id'],'no-budget')['goal_id']
        original=self.repo.get('alice',goal_id)
        self.assertTrue(original['is_simulated'])
        for event,value,clear in [('add',1200.0,False),('change',180.0,False),('clear',None,True)]:
            update=self.inputs.preview('alice',{'request':'Update my purchase budget.','selected_goal_id':goal_id,'budget_usd':value,'clear_budget':clear})
            self.assertTrue(update['ready'],update['clarifications'])
            result=self.inputs.commit('alice',update['draft_id'],event)
            self.assertEqual(self.inputs.commit('alice',update['draft_id'],event),result)
            current=self.repo.get('alice',goal_id)
            requirements={r['attribute']:r['target'] for r in current['requirements']}
            self.assertEqual(requirements['battery_health_pct'],90)
            self.assertEqual(current['deadline_at'],original['deadline_at'])
            if clear:
                self.assertNotIn('total_price_usd',requirements)
                self.assertNotIn('USD 180',current['request'])
            else:
                self.assertEqual(requirements['total_price_usd'],value)
                self.assertIn('USD '+format(value,'g'),current['request'])
        self.assertEqual(self.repo.preferences('alice'),[])

    def test_clear_budget_does_not_affect_other_owners_and_preview_cannot_overwrite_a_later_edit(self):
        first=self.inputs.preview('alice',{'request':'A phone at most USD 200 within 3 days'})
        goal_id=self.inputs.commit('alice',first['draft_id'],'first')['goal_id']
        with self.assertRaises(KeyError):
            self.inputs.preview('bob',{'request':'Remove my budget.','selected_goal_id':goal_id,'clear_budget':True})
        stale=self.inputs.preview('alice',{'request':'Update my purchase budget.','selected_goal_id':goal_id,'clear_budget':True})
        newer=self.inputs.preview('alice',{'request':'Update my purchase budget.','selected_goal_id':goal_id,'budget_usd':250.0})
        self.inputs.commit('alice',newer['draft_id'],'newer')
        with self.assertRaises(Conflict):
            self.inputs.commit('alice',stale['draft_id'],'stale')

    def test_budget_update_replaces_old_constraint_without_touching_memory(self):
        draft = self.inputs.preview('alice', {'request': 'A phone at most USD 200 before tax, battery at least 90%, within 3 days'})
        result = self.inputs.commit('alice', draft['draft_id'], 'one')
        update = self.inputs.preview('alice', {'request': 'This time budget USD 250', 'selected_goal_id': result['goal_id']})
        self.assertTrue(update['ready'])
        self.assertNotIn('USD 200', update['request'])
        self.inputs.commit('alice', update['draft_id'], 'two')
        current = self.repo.get('alice', result['goal_id'])
        self.assertEqual(current['requirements_revision'], 2)
        self.assertEqual({r['attribute']: r['target'] for r in current['requirements']}, {'total_price_usd': 250, 'battery_health_pct': 90})
        self.assertEqual(self.repo.preferences('alice'), [])

    def test_memory_beneficiary_scope_and_stale_preview(self):
        draft = self.inputs.preview('alice', {'request': '以后买手机优先 Pixel'})
        self.assertEqual(draft['operation'], 'update_preference')
        self.inputs.commit('alice', draft['draft_id'], 'memory')
        self.repo.preference('alice', 'phone', 0, 'Prefer Galaxy', 'mother', beneficiary_id='mother')
        a = self.repo.create('alice', {'event_id': 'a', 'request': 'A phone', 'category': 'phone'})
        b = self.repo.create('alice', {'event_id': 'b', 'request': 'A phone', 'category': 'phone', 'beneficiary': 'other', 'beneficiary_id': 'mother'})
        self.assertEqual(a['preference_context'][0]['text'], '以后买手机优先 Pixel')
        self.assertEqual(b['preference_context'][0]['text'], 'Prefer Galaxy')
        self.assertEqual(self.repo.preferences('bob'), [])
        stale = self.inputs.preview('alice', {'request': '以后买手机优先 iPhone'})
        self.repo.preference('alice', 'phone', 1, 'Prefer small phones', 'newer')
        with self.assertRaises(ValueError):
            self.inputs.commit('alice', stale['draft_id'], 'stale')
        self.assertEqual(self.repo.get('alice', a['goal_id'])['preference_context'][0]['text'], '以后买手机优先 Pixel')

class ObservationParserTests(unittest.TestCase):
    def test_compact_facts_keep_literal_source_and_do_not_accept_negation(self):
        from inspectbeforebuy_api.goal_input import observations
        text = 'Battery health 93%; storage 128 GB'
        facts = observations(text, 'observation', 'unit', 'event', {'battery_health_pct', 'storage_gb'})
        self.assertEqual([r['value'] for r in facts], [93, 128])
        self.assertTrue(all(r['text'] == text and r['subject'] == 'unit' for r in facts))
        for text in ['Battery health not 93%', 'Seller says battery health 93%', 'Battery health 193%',
                'Battery health 93% or battery health 87%', 'Storage 128 GB but locked']:
            with self.subTest(text=text), self.assertRaises(ValueError):
                observations(text, 'observation', 'unit', 'event', {'battery_health_pct', 'storage_gb'})

    def test_calendar_dates_require_clarification(self):
        self.assertFalse(analyze({'request': 'A phone at most USD 200, decide by 2026-11-04', 'decision_days': 3})['ready'])

class InputRecoveryTests(InputServiceTests):
    def test_commit_recovers_after_change_applies_before_draft_receipt(self):
        import json
        first = self.inputs.preview('alice', {'request': 'A phone at most USD 200 within 3 days'})
        goal_id = self.inputs.commit('alice', first['draft_id'], 'first')['goal_id']
        draft = self.inputs.preview('alice', {'request': 'This time budget USD 250', 'selected_goal_id': goal_id})
        result = self.inputs.commit('alice', draft['draft_id'], 'update')
        current = self.repo.get('alice', goal_id)
        with self.repo.store.connect() as db:
            value = json.loads(db.execute('SELECT payload FROM purchase_goal_drafts WHERE id=?', (draft['draft_id'],)).fetchone()[0])
            value.pop('committed'); value.pop('result'); value['expires_at'] = 0
            db.execute('UPDATE purchase_goal_drafts SET payload=? WHERE id=?', (json.dumps(value), draft['draft_id']))
        self.assertEqual(self.inputs.commit('alice', draft['draft_id'], 'update'), result)
        self.assertEqual(self.repo.get('alice', goal_id)['requirements_revision'], current['requirements_revision'])

    def test_future_preference_does_not_inherit_selected_beneficiary(self):
        goal = self.repo.create('alice', {'event_id': 'mother', 'request': 'A phone for mother', 'category': 'phone', 'beneficiary': 'other', 'beneficiary_id': 'mother'})
        draft = self.inputs.preview('alice', {'request': '以后买手机优先 Pixel', 'selected_goal_id': goal['goal_id']})
        self.assertTrue(draft['ready'])
        self.assertIsNone(draft['beneficiary_id'])
