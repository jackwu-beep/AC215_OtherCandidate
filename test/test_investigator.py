import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from contracts.investigation import InvestigationInput
from inspectbeforebuy_api.investigator import Investigator, assess, numeric_anchor
from inspectbeforebuy_api.llm import Completion, ModelSettings
from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.research_sources import FixtureSources, SourceBackend, SourceError, source_card
from inspectbeforebuy_api.tracking_store import Conflict
from scripts.benchmark_autonomy import ContractFixtureModel


def payload():
    return {'product': {'title': 'Camera model-z', 'category': 'camera', 'model': 'model-z', 'subject': 'unit-a'},
        'intent': {'use': 'Record indoor events', 'requirements': [{'requirement_id': 'r1',
            'attribute': 'recording_minutes', 'operator': 'gte', 'target': 30, 'evidence_kind': 'observation'}]},
        'evidence': [{'evidence_id': 'e1', 'attribute': 'recording_minutes', 'value': 45,
            'text': 'The offered unit recorded continuously for 45 minutes.', 'kind': 'observation',
            'subject': 'unit-a', 'time': 'current', 'certainty': 'asserted'}], 'is_simulated': True}


class ScriptModel(ContractFixtureModel):
    def __init__(self, outputs):
        super().__init__()
        self.outputs = list(outputs)

    def complete(self, messages):
        self.calls.append(copy.deepcopy(messages))
        value = self.outputs.pop(0)
        value = value(messages) if callable(value) else value
        return Completion(value, 'fixture', 'script-model', {}, 'fixture-' + str(len(self.calls)))


def proposal(**changes):
    return {'schema_version': 'investigation-plan-v1', 'checks': [], 'assertions': [],
        'assumptions': [], 'actions': [], 'disposition': 'FINISH', 'reason': 'Scripted decision', **changes}


def check(attribute='recording_minutes', requirement='r1'):
    return {'attribute': attribute, 'question': 'Does the offered unit meet this recording need?',
        'why_material': 'The buyer needs uninterrupted recordings.', 'requirement_id': requirement,
        'importance': 'required' if requirement else 'material', 'applicability': 'APPLICABLE',
        'origin': 'buyer' if requirement else 'model_prior', 'source_ids': [], 'evidence_kind': 'observation'}


def reviewed(**changes):
    reason = changes.pop('reason', 'Reviewed the supplied input.')
    issues = []
    for field, kind in [('unsupported_claims', 'evidence'), ('unresolved_conflicts', 'conflict'), ('unverified_assumptions', 'assumption')]:
        issues.extend({'kind': kind, 'reason': item, 'required_fix': item} for item in changes.pop(field, []))
    for field, kind in [('coverage_complete', 'coverage'), ('reasonable_actions', 'action')]:
        if not changes.pop(field, True):
            issues.append({'kind': kind, 'reason': reason, 'required_fix': reason})
    issues = changes.pop('issues', issues)
    return {'schema_version': 'investigation-review-v1', 'decision': 'REVISE' if issues else 'APPROVE',
        'issues': issues, 'reason': reason, **changes}


class InvestigatorTests(unittest.TestCase):
    def test_grouped_numeric_intent_is_covered_by_its_full_threshold(self):
        from inspectbeforebuy_api.staging import StagingModel
        data=payload()
        data['intent']={'use':'A camera with shutter count at most 50,000.', 'requirements':[
            {'requirement_id':'count','attribute':'shutter_count','operator':'lte','target':50000,'evidence_kind':'observation'}]}
        data['evidence'][0].update(attribute='shutter_count',value=12000,text='The offered camera shows shutter count 12,000.')
        self.engine.model=StagingModel()
        self.create(data)
        self.engine.run_once()
        self.assertEqual(self.current()['result']['uncovered_intent_constraints'],[])
        self.assertEqual(self.current()['result']['suitability'],'SUITABLE')
        record=self.current()
        record['intent']['requirements'][0]['target']=50
        self.assertIn('at most 50,000',assess(record)['uncovered_intent_constraints'])

    def setUp(self):
        self.env = patch.dict('os.environ', {'LLM_PROVIDER': 'offline', 'LLM_AUTH_MODE': 'api_key',
            'IBB_DATABASE_URL': '', 'IBB_GCS_BUCKET': '', 'IBB_PROVIDER_BUDGET_DB': ''})
        self.env.start()
        self.directory = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.directory.name), 'http://127.0.0.1:9', 'http://127.0.0.1:9', agent_background=False)
        self.client = TestClient(self.app)
        self.engine = self.app.state.investigator
        self.engine.model = ContractFixtureModel()
        self.engine.sources = FixtureSources([])

    def tearDown(self):
        self.directory.cleanup()
        self.env.stop()

    def create(self, data=None, event='case'):
        self.record = self.engine.repo.create(data or payload(), event)
        return self.record

    def current(self):
        return self.engine.repo.get(self.record['case_id'])

    def test_generic_contract_does_not_need_an_iphone_model_or_registered_field(self):
        value = InvestigationInput.model_validate(payload())
        self.assertEqual(value.product.model, 'model-z')
        self.assertEqual(value.intent.requirements[0].attribute, 'recording_minutes')
        self.create()
        self.engine.run_once()
        self.assertEqual(self.current()['result']['suitability'], 'SUITABLE')
        self.assertEqual(len(self.engine.model.calls), 2)

    def test_new_material_check_outside_explicit_requirements_is_retained(self):
        data = payload()
        data['intent']['requirements'] = []
        self.engine.model = ScriptModel([proposal(checks=[check('weather_sealing', None)]), reviewed()])
        self.create(data)
        self.engine.run_once()
        self.assertEqual(next(iter(self.current()['checks'].values()))['attribute'], 'weather_sealing')
        self.assertEqual(self.current()['result']['suitability'], 'INSUFFICIENTLY_VERIFIED')

    def test_freeform_buyer_constraint_can_be_required_only_with_exact_intent_quote(self):
        for anchored in (False, True):
            data = payload()
            data['intent'] = {'use': 'I need continuous recording for this purchase.', 'requirements': []}
            row = {**check('recording_minutes', None), 'importance': 'required', 'origin': 'buyer',
                'buyer_quote': data['intent']['use'] if anchored else 'I require a different feature.'}
            self.engine.model = ScriptModel([proposal(checks=[row]), reviewed()])
            self.create(data, str(anchored))
            self.engine.run_once()
            self.assertEqual(bool(self.current()['result_fresh']), anchored)
            if anchored:
                self.assertEqual(self.current()['result']['suitability'], 'SUITABLE')

    def test_buyer_intent_resolves_premise_but_never_proves_device_fact(self):
        from contracts.investigation import PlannerDecision
        self.create()
        record = self.current()
        premise = {'assumption_id': 'buyer-use', 'text': 'The buyer wants indoor recording.',
            'material': True, 'resolved': True, 'source_id': 'intent', 'quote': record['intent']['use']}
        self.engine.apply(record, PlannerDecision.model_validate(proposal(assumptions=[premise])))
        self.assertTrue(record['assumptions']['buyer-use']['resolved'])
        with self.assertRaises(ValueError):
            self.engine.apply(record, PlannerDecision.model_validate(proposal(assertions=[{
                'attribute': 'recording_minutes', 'source_id': 'intent', 'quote': record['intent']['use'],
                'value': 45, 'support': 'SUPPORTED', 'unit': 'offered', 'time': 'current', 'certainty': 'asserted'}])))

    def test_empty_checklist_cannot_become_a_suitable_result(self):
        self.engine.model = ScriptModel([proposal(), reviewed(), proposal(disposition='WAIT')])
        self.create()
        self.engine.run_once()
        self.assertNotEqual(self.current()['result']['suitability'], 'SUITABLE')
        self.assertEqual(self.current()['result']['uncovered_requirement_ids'], ['r1'])

    def test_incomplete_coverage_review_blocks_an_otherwise_passing_result(self):
        def repair(messages):
            state = json.loads(messages[-1]['content'])
            self.assertEqual(state['review_feedback']['decision'], 'REVISE')
            return proposal(disposition='WAIT')
        self.engine.model = ScriptModel([proposal(checks=[check()]), reviewed(coverage_complete=False), repair])
        self.create()
        self.engine.run_once()
        self.assertEqual(self.current()['status'], 'WAITING')
        self.assertEqual(self.current()['result']['suitability'], 'INSUFFICIENTLY_VERIFIED')

    def test_model_cannot_change_explicit_requirement_attribute_or_strength(self):
        for changes in ({'attribute': 'different_metric'}, {'importance': 'preferred'}, {'applicability': 'NOT_APPLICABLE'}):
            with self.subTest(changes=changes):
                self.engine.model = ScriptModel([proposal(checks=[{**check(), **changes}])])
                self.create(event=str(changes))
                self.engine.run_once()
                self.assertEqual(self.current()['status'], 'NEEDS_REVIEW')
                self.assertEqual(self.current()['checks'], {})

    def test_quote_fabrication_is_rejected_without_partial_writeback(self):
        self.engine.model = ScriptModel([proposal(checks=[check()], assertions=[{'attribute': 'recording_minutes',
            'source_id': 'e1', 'quote': 'A fabricated source quote', 'value': 45, 'support': 'SUPPORTED'}])])
        self.create()
        self.engine.run_once()
        self.assertEqual(self.current()['assertions'], [])
        self.assertEqual(self.current()['checks'], {})
        self.assertIn('research_quote_anchor', self.current()['last_error'])

    def test_foreign_or_past_evidence_never_satisfies_this_unit(self):
        for changes in ({'subject': 'another-unit'}, {'time': 'past'}, {'certainty': 'uncertain'}):
            data = payload()
            data['evidence'][0].update(changes)
            self.create(data, str(changes))
            self.engine.run_once()
            self.assertNotEqual(self.current()['result']['suitability'], 'SUITABLE')

    def test_conflict_stays_unknown_and_has_a_real_next_question(self):
        data = payload()
        data['evidence'].append({**data['evidence'][0], 'evidence_id': 'e2', 'kind': 'seller_statement',
            'value': 10, 'text': 'The current offered unit records only 10 minutes.'})
        self.create(data)
        self.engine.run_once()
        current = self.current()
        self.assertEqual(next(iter(current['checks'].values()))['evidence_status'], 'CONFLICTING')
        self.assertEqual(len(current['pending_tasks']), 1)
        self.assertIn('Hi,', current['pending_tasks'][0]['text'])
        self.assertEqual(current['result']['suitability'], 'INSUFFICIENTLY_VERIFIED')

    def test_refusal_prevents_repeated_seller_questions(self):
        data = payload()
        data['evidence'] = []
        data['context'] = {'declined_attributes': ['recording_minutes']}
        self.create(data)
        self.engine.run_once()
        self.assertEqual(self.current()['status'], 'WAITING')
        self.assertEqual(self.current()['pending_tasks'], [])
        count = len(self.engine.model.calls)
        self.assertFalse(self.engine.run_once())
        self.assertEqual(len(self.engine.model.calls), count)

    def test_actual_retrieved_text_enters_next_model_context_and_decision(self):
        data = payload()
        data['intent']['requirements'][0]['evidence_kind'] = 'manufacturer_spec'
        data['evidence'] = []
        self.engine.sources = FixtureSources([{'url': 'https://support.example.test/camera',
            'text': 'Model model-z records continuously for 45 minutes.', 'kind': 'manufacturer_spec',
            'model': 'model-z', 'category': 'camera', 'fresh': True}])
        self.create(data)
        self.engine.run_once()
        self.assertEqual(self.current()['result']['suitability'], 'SUITABLE')
        state = json.loads(self.engine.model.calls[1][-1]['content'])
        self.assertIn('45 minutes', next(iter(state['sources'].values()))['text'])
        self.assertEqual(len(self.engine.model.calls), 3)
        self.assertTrue(self.engine.repo.trace(self.record['case_id'])['calls'])

    def test_model_sees_unavailable_search_and_persisted_remaining_request_budget(self):
        self.create()
        self.engine.sources = SourceBackend()
        self.engine.sources.env['WEB_SEARCH_PROVIDER'] = 'disabled'
        self.engine.sources.env['BRAVE_SEARCH_API_KEY'] = ''
        state = json.loads(self.engine.messages(self.current())[-1]['content'])
        self.assertFalse(state['capabilities']['sources']['search_web'])
        self.assertFalse(state['capabilities']['direct_seller_send'])
        self.assertEqual(state['model_requests_remaining'], 6)
        job = self.engine.repo.claim('budget-view')
        self.engine.repo.reserve(job, 'one-reservation', [], {})
        state = json.loads(self.engine.messages(self.current())[-1]['content'])
        self.assertEqual(state['model_requests_remaining'], 5)

    def test_old_or_wrong_model_sources_do_not_support_a_passing_result(self):
        for change in ({'fresh': False}, {'model': 'other-model'}, {'category': 'different-category'}):
            data = payload()
            data['intent']['requirements'][0]['evidence_kind'] = 'manufacturer_spec'
            data['evidence'] = []
            self.engine.sources = FixtureSources([{'url': 'https://support.example.test/camera',
                'text': 'Model model-z records continuously for 45 minutes.', 'kind': 'manufacturer_spec',
                'model': 'model-z', 'category': 'camera', 'fresh': True, **change}])
            self.create(data, str(change))
            self.engine.run_once()
            self.assertNotEqual(self.current()['result']['suitability'], 'SUITABLE')

    def test_duplicate_event_does_not_enqueue_work_or_change_state(self):
        self.create()
        self.engine.run_once()
        before = self.current()
        self.assertEqual(self.engine.repo.create(payload(), 'case'), before)
        self.assertFalse(self.engine.run_once())
        with self.assertRaises(Conflict):
            self.engine.repo.create({**payload(), 'intent': {'use': 'A different goal'}}, 'case')

    def test_existing_check_id_is_readonly_and_foreign_identity_is_rejected(self):
        from contracts.investigation import PlannerDecision
        self.create()
        record = self.current()
        self.engine.apply(record, PlannerDecision.model_validate(proposal(checks=[check()])))
        identity = next(iter(record['checks']))
        self.engine.apply(record, PlannerDecision.model_validate(proposal(checks=[{**check(), 'check_id': identity}])))
        self.assertEqual(list(record['checks']), [identity])
        with self.assertRaises(ValueError):
            self.engine.apply(record, PlannerDecision.model_validate(proposal(checks=[{**check(), 'check_id': 'check_' + '0' * 24}])))

    def test_new_evidence_invalidates_result_and_reassesses_without_resetting_budget(self):
        self.create()
        self.engine.run_once()
        current = self.current()
        evidence = {**payload()['evidence'][0], 'evidence_id': 'e2', 'value': 5,
            'text': 'The offered unit now records only 5 minutes.'}
        changed = self.engine.repo.evidence(current['case_id'], 1, 'update', [evidence])
        self.assertFalse(changed['result_fresh'])
        self.engine.run_once()
        self.assertEqual(self.current()['result']['suitability'], 'INSUFFICIENTLY_VERIFIED')
        self.assertEqual(len(self.engine.repo.trace(current['case_id'])['model_requests']), 3)
        before = self.current()
        self.assertEqual(self.engine.repo.evidence(current['case_id'], 1, 'update', [evidence]), before)

    def test_expired_worker_cannot_publish_after_another_generation_claims(self):
        self.create()
        old = self.engine.repo.claim('old')
        with self.app.state.store.connect() as db:
            db.execute('UPDATE research_jobs SET lease_until=0')
        new = self.engine.repo.claim('new')
        self.assertEqual(new['generation'], old['generation'] + 1)
        self.assertFalse(self.engine.repo.save(old, self.current(), done=True))
        self.assertTrue(self.engine.repo.save(new, self.current(), done=True))

    def test_crash_after_known_model_receipt_reuses_response_on_restart(self):
        self.create()
        with patch.object(self.engine, 'apply', side_effect=SystemExit('crash after response')):
            with self.assertRaises(SystemExit):
                self.engine.run_once()
        with self.app.state.store.connect() as db:
            db.execute('UPDATE research_jobs SET lease_until=0')
        self.engine.run_once()
        self.assertEqual(self.current()['result']['suitability'], 'SUITABLE')
        self.assertEqual(len(self.engine.model.calls), 2)

    def test_input_change_while_model_runs_fences_late_result(self):
        self.create()
        def late(messages):
            self.engine.repo.evidence(self.record['case_id'], 1, 'during-call', [])
            return proposal(checks=[check()])
        self.engine.model = ScriptModel([late])
        self.engine.run_once()
        self.assertFalse(self.current()['result_fresh'])
        trace = self.engine.repo.trace(self.record['case_id'])
        self.assertEqual(trace['model_requests'][0]['status'], 'LATE_RESULT')

    def test_unknown_model_result_is_not_blindly_requested_again(self):
        self.create()
        job = self.engine.repo.claim('old')
        record = self.current()
        from inspectbeforebuy_api.agent.tools import digest
        from inspectbeforebuy_api.investigator import PROMPT_VERSION
        key = digest([PROMPT_VERSION, record['input_fingerprint'], 0, False])
        self.engine.repo.reserve(job, key, [], {})
        with self.app.state.store.connect() as db:
            db.execute('UPDATE research_jobs SET lease_until=0')
        self.engine.run_once()
        self.assertEqual(self.engine.model.calls, [])
        self.assertEqual(self.current()['status'], 'NEEDS_REVIEW')

    def test_model_offline_and_get_do_not_make_model_calls_or_recommend_purchase(self):
        self.engine.model.settings = ModelSettings()
        self.create()
        self.engine.run_once()
        for _ in range(3):
            self.assertEqual(self.client.get('/investigations/' + self.record['case_id']).status_code, 200)
        self.assertEqual(self.current()['status'], 'MODEL_UNAVAILABLE')
        self.assertEqual(self.engine.model.calls, [])
        self.assertEqual(self.client.post('/investigations/' + self.record['case_id'] + '/decision',
            json={'expected_revision': 1, 'decision': 'purchased'}).status_code, 422)

    def test_numeric_anchors_reject_negation_substrings_and_accept_sentence_punctuation(self):
        numeric_anchor(45, 'The unit records for 45.')
        numeric_anchor(86, 'The battery reads eighty-six percent.', 'eighty-six percent')
        numeric_anchor(86, '电池健康只剩百分之八十六。', '百分之八十六')
        with self.assertRaises(ValueError):
            numeric_anchor(92, 'The battery is not ninety-two percent.', 'ninety-two percent')
        for value, quote in ((45, 'The unit records for 145 minutes.'), (45, 'It is not 45 minutes.')):
            with self.assertRaises(ValueError):
                numeric_anchor(value, quote)

    def test_explicit_correction_resolves_conflict_without_deleting_history(self):
        data = payload()
        data['evidence'].append({**data['evidence'][0], 'evidence_id': 'seller', 'kind': 'seller_statement', 'value': 10,
            'text': 'The offered unit records for only 10 minutes.'})
        self.create(data)
        self.engine.run_once()
        correction = {**data['evidence'][0], 'evidence_id': 'correction', 'supersedes': ['e1'], 'value': 10,
            'text': 'Corrected observation: the offered unit recorded for 10 minutes.'}
        self.engine.repo.evidence(self.record['case_id'], 1, 'correction', [correction])
        self.engine.run_once()
        current = self.current()
        self.assertEqual(current['result']['suitability'], 'UNSUITABLE')
        self.assertEqual(len(current['evidence']), 3)
        self.assertNotIn('e1', next(iter(current['checks'].values()))['evidence_ids'])
        with self.assertRaises(ValueError):
            self.engine.repo.evidence(current['case_id'], 2, 'bad-correction', [{**correction,
                'evidence_id': 'bad', 'kind': 'seller_statement', 'supersedes': ['correction']}])

    def test_material_boolean_function_false_is_not_passing(self):
        data = payload()
        data['intent']['requirements'] = []
        data['evidence'][0].update(attribute='autofocus_works', value=False)
        self.engine.model = ScriptModel([proposal(checks=[{**check('autofocus_works', None), 'expected_boolean': True}]), reviewed()])
        self.create(data)
        self.engine.run_once()
        self.assertEqual(self.current()['result']['suitability'], 'UNSUITABLE')

    def test_freeform_numeric_constraint_is_not_reduced_to_a_known_value(self):
        for use, quote in [('I need at least 60 minutes of recording.', 'at least 60'), ('连续录像至少60分钟', '至少60')]:
            for constrained in (False, True):
                data = payload()
                data['intent'].update(use=use, requirements=[])
                row = check('recording_minutes', None)
                if constrained:
                    row.update(operator='gte', target=60, buyer_quote=quote)
                self.engine.model = ScriptModel([proposal(checks=[row]), reviewed(), proposal(disposition='WAIT')])
                self.create(data, use + str(constrained))
                self.engine.run_once()
                self.assertEqual(self.current()['result']['suitability'], 'UNSUITABLE' if constrained else 'INSUFFICIENTLY_VERIFIED')

    def test_invented_numeric_buyer_constraint_is_rejected(self):
        data = payload()
        data['intent']['requirements'] = []
        self.engine.model = ScriptModel([proposal(checks=[{**check('recording_minutes', None),
            'operator': 'gte', 'target': 60, 'buyer_quote': 'at least 60 minutes'}])])
        self.create(data)
        self.engine.run_once()
        self.assertIn('buyer_constraint_anchor', self.current()['last_error'])
        self.assertEqual(self.current()['checks'], {})

    def test_replanning_cannot_hide_a_known_material_failure_by_relaxing_a_check(self):
        for changes in ({'importance': 'preferred'}, {'expected_boolean': None}):
            data = payload()
            data['intent']['requirements'] = []
            data['evidence'][0].update(attribute='autofocus_works', value=False)
            original = {**check('autofocus_works', None), 'expected_boolean': True}
            self.engine.model = ScriptModel([proposal(checks=[original], disposition='CONTINUE'),
                proposal(checks=[{**original, **changes}])])
            self.create(data, str(changes))
            self.engine.run_once()
            self.assertFalse(self.current()['result_fresh'])
            self.assertEqual(next(iter(self.current()['checks'].values()))['expected_boolean'], True)
            self.assertEqual(next(iter(self.current()['checks'].values()))['importance'], 'material')

    def test_ocr_text_does_not_prove_visual_function(self):
        data = payload()
        data['evidence'][0].update(attribute='image_ocr', value=None, text='No cracks and autofocus works.')
        self.engine.model = ScriptModel([proposal(assertions=[{'attribute': 'autofocus_works', 'value': True,
            'source_id': 'e1', 'quote': data['evidence'][0]['text'], 'support': 'SUPPORTED',
            'unit': 'offered', 'time': 'current', 'certainty': 'asserted'}])])
        self.create(data)
        self.engine.run_once()
        self.assertEqual(self.current()['assertions'], [])
        self.assertIn('ocr_not_visual', self.current()['last_error'])

    def test_negated_or_unknown_unrelated_fact_does_not_reject_supported_fact(self):
        for certainty, support in [('negated', 'SUPPORTED'), ('unknown', 'UNKNOWN')]:
            data = payload()
            text = 'The battery is not 92%. The offered unit records for 45 minutes.'
            data['evidence'] = [{'evidence_id': 'reply', 'attribute': 'seller_reply', 'kind': 'seller_statement',
                'text': text, 'subject': 'unit-a'}]
            negative = {'attribute': 'battery_capacity_pct', 'source_id': 'reply', 'quote': text,
                'number_quote': '92%', 'value': 92, 'support': support, 'unit': 'offered', 'time': 'current', 'certainty': certainty}
            valid = {'attribute': 'recording_minutes', 'source_id': 'reply', 'quote': text, 'value': 45,
                'support': 'SUPPORTED', 'unit': 'offered', 'time': 'current', 'certainty': 'asserted'}
            self.engine.model = ScriptModel([proposal(checks=[check()], assertions=[negative, valid]), reviewed()])
            self.create(data, certainty)
            self.engine.run_once()
            self.assertIsNone(self.current()['last_error'])
            self.assertEqual([(a['attribute'], a['value']) for a in self.current()['assertions']], [('recording_minutes', 45)])

    def test_pause_and_resume_preserve_risks_and_budget(self):
        self.create()
        self.engine.run_once()
        count = len(self.engine.model.calls)
        paused = self.engine.repo.pause(self.record['case_id'], 1, True)
        self.assertFalse(paused['result_fresh'])
        self.assertTrue(paused['checks'])
        self.assertFalse(self.engine.run_once())
        self.engine.repo.pause(self.record['case_id'], 2, False)
        self.engine.run_once()
        self.assertEqual(len(self.engine.model.calls), count + 2)
        self.assertEqual(len(self.engine.repo.trace(self.record['case_id'])['model_requests']), count + 2)

    def test_backup_restore_and_migration_retain_research_trace_and_fence_jobs(self):
        from scripts.runtime_backup import backup_local, restore_local
        from inspectbeforebuy_api.tracking_store import Store
        from inspectbeforebuy_api.investigation_store import InvestigationRepository
        from inspectbeforebuy_api.storage_migration import migrate, compare
        self.create()
        self.engine.run_once()
        self.engine.repo.resume(self.record['case_id'], 1, 'backup-window')
        old = self.engine.repo.claim('pre-backup')
        base = Path(self.directory.name)
        backup_local(self.app.state.store.root, base / 'backup', 'research-test', 'test-revision')
        restore_local(base / 'backup', base / 'restore', 'test-revision')
        restored = InvestigationRepository(Store(base / 'restore', database_url=''))
        self.assertEqual(restored.get(self.record['case_id']), self.current())
        self.assertEqual(restored.trace(self.record['case_id']), self.engine.repo.trace(self.record['case_id']))
        self.assertFalse(restored.workflow_live(old, 1))
        self.assertTrue(restored.claim('post-restore'))
        target = Store(base / 'migrated', database_url='')
        migrate(self.app.state.store.root, target)
        self.assertTrue(compare(self.app.state.store.root, target)['matches'])
        self.assertEqual(InvestigationRepository(target).trace(self.record['case_id']), restored.trace(self.record['case_id']))


class SourceBackendTests(unittest.TestCase):
    def resolver(self, host, port, **kwargs):
        return [(None, None, None, None, ('8.8.8.8', port))]

    def test_source_read_pins_public_address_and_never_sends_credentials(self):
        calls = []
        def handle(request):
            calls.append(request)
            self.assertNotIn('authorization', request.headers)
            self.assertNotIn('cookie', request.headers)
            self.assertEqual(request.url.host, '8.8.8.8')
            self.assertEqual(request.headers['host'], 'support.apple.com')
            self.assertEqual(request.extensions['sni_hostname'], 'support.apple.com')
            return httpx.Response(200, headers={'content-type': 'text/html'}, content=b'<h1>Battery health</h1><p>Read Maximum Capacity.</p>')
        backend = SourceBackend(transport=httpx.MockTransport(handle), resolver=self.resolver)
        result = backend.read_source('https://support.apple.com/en-us/example')
        self.assertEqual(len(calls), 1)
        self.assertIn('Maximum Capacity', result['sources'][0]['text'])
        self.assertTrue(result['sources'][0]['fresh'])

    def test_private_addresses_and_unsafe_urls_are_rejected_before_network(self):
        def handle(request):
            raise AssertionError('network forbidden')
        backend = SourceBackend(transport=httpx.MockTransport(handle), resolver=lambda *a, **k: [(None, None, None, None, ('127.0.0.1', 443))])
        for url in ('https://example.com/', 'http://example.com/', 'https://user:password@example.com/', 'https://example.com:8443/'):
            with self.assertRaises(SourceError):
                backend.read_source(url)

    def test_redirect_to_private_address_and_binary_response_are_not_accepted(self):
        def resolver(host, port, **kwargs):
            return [(None, None, None, None, ('127.0.0.1' if host == 'internal.test' else '8.8.8.8', port))]
        backend = SourceBackend(resolver=resolver, transport=httpx.MockTransport(lambda r:
            httpx.Response(302, headers={'location': 'https://internal.test/secret'})))
        with self.assertRaises(SourceError):
            backend.read_source('https://public.test/')
        backend = SourceBackend(resolver=self.resolver, transport=httpx.MockTransport(lambda r:
            httpx.Response(200, headers={'content-type': 'application/pdf'}, content=b'%PDF')))
        with self.assertRaisesRegex(SourceError, 'pdf_parse_failed'):
            backend.read_source('https://public.test/manual')

    def test_brave_adapter_requires_configuration_and_does_not_treat_snippets_as_evidence(self):
        def handle(request):
            self.assertEqual(request.url.host, 'api.search.brave.com')
            self.assertEqual(request.headers['X-Subscription-Token'], 'fixture-key')
            return httpx.Response(200, json={'web': {'results': [{'url': 'https://official.test/', 'title': 'Manual', 'description': 'A snippet'}]}})
        backend = SourceBackend(transport=httpx.MockTransport(handle))
        backend.env['WEB_SEARCH_PROVIDER'] = 'brave'
        backend.env['BRAVE_SEARCH_API_KEY'] = 'fixture-key'
        result = backend.search_web('camera manual')
        self.assertFalse(result['candidates'][0]['is_evidence'])
        backend.env['BRAVE_SEARCH_API_KEY'] = ''
        with self.assertRaisesRegex(SourceError, 'configuration_missing'):
            backend.search_web('camera manual')
