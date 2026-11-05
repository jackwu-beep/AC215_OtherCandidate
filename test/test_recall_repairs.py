import copy
import json
from pathlib import Path
import unittest

from contracts.investigation import ReviewerDecision
from inspectbeforebuy_api.investigator import assess, numeric_anchor
from inspectbeforebuy_api.investigation_prompts import reviewer_messages
from scripts.check_role_recall_live import scenario
from scripts.check_role_recall_sensitivity import evaluate
from test import test_investigator as fixtures

proposal, reviewed, check, ScriptModel = fixtures.proposal, fixtures.reviewed, fixtures.check, fixtures.ScriptModel


class NumericEvidenceTests(unittest.TestCase):
    def test_literal_numbers_units_currencies_and_written_percentages(self):
        examples = [(128, 'Storage settings show 128 GB.', '128 GB', 'storage_gb'),
            (160, 'The total is USD 160 including shipping.', 'USD 160', 'total_price_usd'),
            (160, 'The total is $160.', '$160', 'total_price_usd'),
            (128, 'Capacity is 128.0 GB.', '128.0 GB', 'storage_gb'),
            (20000, 'The body has 20,000 actuations.', '20,000 actuations', 'shutter_count'),
            (86, 'Battery health is eighty-six percent.', 'eighty-six percent', 'battery_health_pct'),
            (86, '电池健康百分之八十六。', '百分之八十六', 'battery_health_pct'),
            (93, 'Battery health is 93%.', '93%', 'battery_health_pct')]
        for value, quote, span, attribute in examples:
            with self.subTest(span=span):
                numeric_anchor(value, quote, span, attribute=attribute)

    def test_wrong_numbers_units_ranges_and_negations_are_rejected(self):
        examples = [(128, 'Capacity is 256 GB.', '256 GB', 'storage_gb'),
            (128, 'Capacity is 128 MB.', '128 MB', 'storage_gb'),
            (128, 'Capacity is 128 MB.', '128', 'storage_gb'),
            (160, 'Price is EUR 160.', '160', 'total_price_usd'),
            (160, 'Price is EUR 160.', 'EUR 160', 'total_price_usd'),
            (64, 'The figure is 64%.', '64%', 'storage_gb'),
            (128, 'Capacity is not 128 GB.', '128 GB', 'storage_gb'),
            (160, 'Price is not USD 160.', '160', 'total_price_usd'),
            (128, 'Capacity is 128 GB or 256 GB.', '128 GB or 256 GB', 'storage_gb'),
            (128, 'Capacity is 128 GB; 128 GB is not independently confirmed.', '128 GB', 'storage_gb'),
            (93, 'Battery is 93% typed by mistake.', '93%', 'battery_health_pct')]
        for value, quote, span, attribute in examples:
            with self.subTest(span=span, quote=quote), self.assertRaises(ValueError):
                numeric_anchor(value, quote, span, attribute=attribute)


class ReviewerSchemaTests(unittest.TestCase):
    def test_cross_field_rule_is_visible_in_schema(self):
        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import ValidationError as SchemaValidationError
        validator = Draft202012Validator(ReviewerDecision.model_json_schema())
        validator.validate(reviewed())
        validator.validate({**reviewed(), 'notes': ['Battery evidence is sufficient.']})
        for data in [reviewed(decision='REVISE'), reviewed(coverage_complete=False, decision='APPROVE')]:
            with self.subTest(data=data), self.assertRaises(SchemaValidationError):
                validator.validate(data)
            with self.assertRaises(ValueError):
                ReviewerDecision.model_validate(data)

    def test_reviewer_instructions_distinguish_blockers_from_notes(self):
        system = reviewer_messages({})[0]['content']
        self.assertIn('APPROVE MUST have issues=[]', system)
        self.assertIn('non-blocking', system)
        self.assertIn('duplicate inspection requests', system)


class RecommendationRegressionTests(unittest.TestCase):
    setUp = fixtures.InvestigatorTests.setUp
    tearDown = fixtures.InvestigatorTests.tearDown
    create = fixtures.InvestigatorTests.create
    current = fixtures.InvestigatorTests.current

    def positive(self):
        world, update, gold = scenario()
        world['evidence'].append(update)
        rows = [{**r, 'importance': 'required', 'applicability': 'APPLICABLE', 'origin': 'buyer',
            'question': 'Does the offered unit satisfy this requirement?', 'why_material': 'Buyer requirement.'}
            for r in world['intent']['requirements']]
        return world, rows

    def run_positive(self):
        world, rows = self.positive()
        self.engine.model = ScriptModel([proposal(checks=rows), reviewed(notes=['All required observations are supported.'])])
        self.create(world)
        self.engine.run_once()
        return self.current()

    def test_numeric_storage_and_price_assertions_no_longer_quarantine_valid_evidence(self):
        world, rows = self.positive()
        facts = [{'attribute': e['attribute'], 'source_id': e['evidence_id'], 'quote': e['text'],
            'number_quote': '128 GB' if e['attribute'] == 'storage_gb' else 'USD 160', 'value': e['value'],
            'support': 'SUPPORTED', 'unit': 'offered', 'time': 'current', 'certainty': 'asserted'}
            for e in world['evidence'] if e['attribute'] in ('storage_gb', 'total_price_usd')]
        self.engine.model = ScriptModel([proposal(checks=rows, assertions=facts), reviewed()])
        self.create(world)
        self.engine.run_once()
        state = self.current()
        self.assertEqual(state['result']['suitability'], 'SUITABLE')
        self.assertEqual(state.get('reconciliation_blockers'), [])
        self.assertTrue(state['result']['coverage_reviewed'])

    def test_qualifying_price_battery_grid_remains_recommendable(self):
        state = self.run_positive()
        for battery in (90, 93, 97, 100):
            for price in (140, 160, 180, 200):
                with self.subTest(battery=battery, price=price):
                    self.assertEqual(evaluate(state, {'battery_health_pct': battery, 'total_price_usd': price})['suitability'], 'SUITABLE')

    def test_misquoted_duplicate_does_not_block_trusted_observation_or_write_an_assertion(self):
        world, rows = self.positive()
        proof = next(e for e in world['evidence'] if e['evidence_id'] == 'battery-observed')
        fact = {'attribute': proof['attribute'], 'source_id': proof['evidence_id'], 'quote': proof['text'],
            'number_quote': '93 percent', 'value': 93, 'support': 'SUPPORTED', 'unit': 'offered', 'time': 'current', 'certainty': 'asserted'}
        self.engine.model = ScriptModel([proposal(checks=rows, assertions=[fact]), reviewed()])
        self.create(world)
        self.engine.run_once()
        state = self.current()
        self.assertEqual(state['assertions'], [])
        self.assertEqual(state['reconciliation_blockers'], [])
        self.assertTrue(any(n['kind'] == 'redundant_assertion_ignored' for n in state['decision_reconciliation']))
        self.assertEqual(state['result']['suitability'], 'SUITABLE')
        self.assertTrue(state['result_fresh'])

    def test_mismatched_untrusted_superseded_or_negated_proposals_cannot_bypass_validation(self):
        from contracts.investigation import PlannerDecision
        from inspectbeforebuy_api.investigation_reconciliation import reconcile
        changes = [{'kind': 'seller_statement'}, {'value': 87}, {'value': True}, {'subject': 'another-unit'}, {'time': 'past'},
            {'certainty': 'uncertain'}, {'attribute': 'storage_gb'}, {'text': 'Battery health is not 93%.'}, {'superseded': True}]
        for n, change in enumerate(changes):
            with self.subTest(change=change):
                world, rows = self.positive()
                proof = next(e for e in world['evidence'] if e['evidence_id'] == 'battery-observed')
                if change.get('superseded'):
                    world['evidence'].append({**proof, 'evidence_id': 'new-proof', 'supersedes': ['battery-observed']})
                else:
                    proof.update(change)
                fact = {'attribute': 'battery_health_pct', 'source_id': proof['evidence_id'], 'quote': proof['text'],
                    'number_quote': '93 percent', 'value': 93, 'support': 'SUPPORTED', 'unit': 'offered', 'time': 'current', 'certainty': 'asserted'}
                self.create(world, 'bad-duplicate-' + str(n))
                state, effective, notes = reconcile(self.engine, self.record,
                    PlannerDecision.model_validate(proposal(checks=rows, assertions=[fact])))
                self.assertEqual(effective.assertions, [])
                self.assertFalse(any(n['kind'] == 'redundant_assertion_ignored' for n in notes))
                self.assertEqual(state['assertions'], [])

    def test_failed_explicit_constraints_cannot_be_approved_into_suitability(self):
        state = self.run_positive()
        for attribute, value in [('battery_health_pct', 89), ('storage_gb', 64), ('total_price_usd', 201),
                ('carrier_unlocked', False), ('activation_lock_disabled', False), ('basic_functions_working', False)]:
            with self.subTest(attribute=attribute):
                self.assertEqual(evaluate(state, {attribute: value})['suitability'], 'UNSUITABLE')

    def test_unresolved_material_risk_is_not_silently_downgraded_at_review_checkpoint(self):
        world, rows = self.positive()
        self.engine.model = ScriptModel([proposal(checks=rows + [{**check('missing_condition', None), 'expected_boolean': True}],
            actions=[{'tool': 'inspect_evidence', 'params': {'evidence_ids': ['battery-observed']}}], disposition='CONTINUE'), reviewed()])
        self.record = self.engine.repo.create(world, 'risk-not-discarded', limits={
            'model_requests': 2, 'search_requests': 1, 'read_requests': 2, 'turns': 4})
        self.engine.run_once()
        self.assertEqual(self.current()['result']['suitability'], 'INSUFFICIENTLY_VERIFIED')
        self.assertFalse(self.client.post('/investigations/' + self.record['case_id'] + '/decision',
            json={'expected_revision': 1, 'decision': 'purchased'}).is_success)
        self.assertEqual(len(self.engine.model.calls), 2)

    def test_missing_boolean_predicate_and_observed_false_do_not_count_as_passes(self):
        for value in (False, True):
            world = fixtures.payload()
            world['intent']['requirements'] = []
            world['evidence'][0].update(attribute='working', value=value, text='The actual unit functional observation is recorded.')
            self.engine.model = ScriptModel([proposal(checks=[check('working', None)]), reviewed()])
            self.create(world, str(value))
            self.engine.run_once()
            self.assertEqual(self.current()['result']['suitability'], 'INSUFFICIENTLY_VERIFIED')


class EvidenceReviewTransitionTests(unittest.TestCase):
    setUp = fixtures.InvestigatorTests.setUp
    tearDown = fixtures.InvestigatorTests.tearDown
    create = fixtures.InvestigatorTests.create
    current = fixtures.InvestigatorTests.current

    def first_step(self, event='case'):
        world, update, gold = scenario()
        rows = [{**r, 'importance': 'required', 'applicability': 'APPLICABLE', 'origin': 'buyer',
            'question': 'Does the offered unit satisfy the requirement?', 'why_material': 'Explicit buyer requirement.'}
            for r in world['intent']['requirements']]
        self.engine.model = ScriptModel([proposal(checks=rows, disposition='WAIT')])
        self.create(world, event)
        self.engine.run_once()
        self.assertTrue(self.current()['plan_scope']['model_planned'])
        return update

    def add(self, entries, event, context=None):
        current = self.current()
        return self.engine.repo.evidence(current['case_id'], current['revision'], event, entries, context)

    def test_positive_evidence_then_adverse_correction_use_real_review_path_without_replanning(self):
        update = self.first_step()
        self.engine.model = ScriptModel([reviewed(), reviewed()])
        queued = self.add([update], 'battery-proof')
        self.assertFalse(queued['result_fresh'])
        self.assertIn('evidence_review_candidate', queued)
        self.engine.run_once()
        positive = self.current()
        self.assertEqual(positive['result']['suitability'], 'SUITABLE')
        self.assertTrue(positive['result']['coverage_reviewed'])
        negative = {**update, 'evidence_id': 'carrier-correction', 'attribute': 'carrier_unlocked', 'value': False,
            'supersedes': ['inspection-carrier_unlocked'], 'text': 'Follow-up inspection confirms this offered unit is carrier locked; the prior unlocked record was incorrect.'}
        queued = self.add([negative], 'adverse-correction')
        self.assertFalse(queued['result_fresh'])
        response = self.client.post('/investigations/' + queued['case_id'] + '/decision',
            json={'expected_revision': queued['revision'], 'decision': 'purchased'})
        self.assertEqual(response.status_code, 422)
        self.engine.run_once()
        final = self.current()
        self.assertEqual(final['result']['suitability'], 'UNSUITABLE')
        self.assertTrue(final['result']['coverage_reviewed'])
        roles = [r['config']['role'] for r in self.engine.repo.trace(final['case_id'])['model_requests']]
        self.assertEqual(roles, ['planner', 'reviewer', 'reviewer'])
        self.assertEqual(len(self.engine.model.calls), 2)

    def test_seller_statements_unknown_subjects_and_new_attributes_do_not_skip_planning(self):
        for n, change in enumerate([{'kind': 'seller_statement'}, {'subject': 'another-unit'},
                {'attribute': 'new_unreviewed_risk'}, {'certainty': 'uncertain'}, {'time': 'past'}]):
            with self.subTest(change=change):
                update = self.first_step('untrusted-input-' + str(n))
                self.engine.model = ScriptModel([proposal(disposition='WAIT')])
                queued = self.add([{**update, **change, 'evidence_id': 'different-' + str(n)}], 'nontrusted-' + str(n))
                self.assertNotIn('evidence_review_candidate', queued)
                self.engine.run_once()
                self.assertEqual(json.loads(self.engine.model.calls[0][-1]['content'])['model_role'], 'planner')

    def test_remaining_missing_material_evidence_keeps_the_case_unverified(self):
        update = self.first_step()
        self.engine.model = ScriptModel([proposal(disposition='WAIT')])
        update['attribute'] = 'storage_gb'
        update['value'] = 128
        update['evidence_id'] = 'new-storage'
        self.add([update], 'only-storage')
        self.engine.run_once()
        self.assertEqual(json.loads(self.engine.model.calls[0][-1]['content'])['model_role'], 'planner')
        self.assertNotEqual(self.current()['result']['suitability'], 'SUITABLE')

    def test_review_packet_separates_current_support_from_historical_tasks(self):
        update = self.first_step()
        self.add([update], 'resolved-battery')
        record = self.current()
        self.engine.review_goals(record)
        state = json.loads(self.engine.review_messages(record)[-1]['content'])
        battery = next(c for c in state['candidate_assessment']['findings'] if c['attribute'] == 'battery_health_pct')
        self.assertEqual(battery['evidence_ids'], ['battery-observed'])
        self.assertIn('battery-seller', battery['related_evidence_ids'])
        self.assertEqual(state['pending_tasks'], [])
        old_questions = [c for c in state['executed_actions'] if c['tool'] == 'prepare_seller_question']
        self.assertTrue(old_questions)
        self.assertEqual(old_questions[0]['current_task_status'], 'NO_LONGER_ACTIVE')
        self.assertEqual(old_questions[0]['output']['status'], 'PENDING')
        self.assertTrue(old_questions[0]['historical_snapshot'])

    def test_rejected_review_keeps_a_known_required_failure_visible_and_blocks_purchase(self):
        update = self.first_step()
        self.engine.model = ScriptModel([reviewed()])
        self.add([update], 'positive-battery')
        self.engine.run_once()
        self.engine.model = ScriptModel([reviewed(coverage_complete=False)])
        record = self.current()
        with self.app.state.store.connect() as db:
            record['limits']['model_requests'] = 3
            self.engine.repo._write(db, record)
        negative = {**update, 'evidence_id': 'locked-carrier', 'attribute': 'carrier_unlocked', 'value': False,
            'supersedes': ['inspection-carrier_unlocked'], 'text': 'This offered unit is carrier locked; the prior record was wrong.'}
        queued = self.add([negative], 'negative-carrier')
        packet = copy.deepcopy(queued)
        self.engine.review_goals(packet)
        state = json.loads(self.engine.review_messages(packet)[-1]['content'])
        self.assertEqual(state['current_conclusion']['suitability'], 'UNSUITABLE')
        self.assertTrue(state['current_conclusion']['failed_required_checks'])
        self.assertIn('inspection-carrier_unlocked', state['current_conclusion']['superseded_evidence_ids'])
        self.engine.run_once()
        final = self.current()
        self.assertEqual(final['result']['suitability'], 'UNSUITABLE')
        self.assertFalse(final['result_fresh'])
        self.assertEqual(self.client.post('/investigations/' + final['case_id'] + '/decision',
            json={'expected_revision': final['revision'], 'decision': 'purchased'}).status_code, 422)
