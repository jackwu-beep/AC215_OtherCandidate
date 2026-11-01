import json
import os
import re

from .llm import Completion, ModelSettings
from .observability import emit


def enabled():
    if os.getenv('IBB_STAGING_FIXTURES') != '1':
        return False
    if (os.getenv('LLM_PROVIDER') != 'offline' or os.getenv('IBB_INVESTIGATOR_LIVE_MESSAGES') == '1'
            or not re.fullmatch(r'[a-z0-9-]{6,80}', os.getenv('IBB_STAGING_ID', ''))):
        raise ValueError('staging_requires_offline_model_disabled_production_messages_and_named_environment')
    return True


class FixtureSettings(ModelSettings):
    def public(self):
        return {**super().public(), 'provider': 'fixture', 'mode': 'fixture'}


class StagingModel:
    settings = FixtureSettings('openai_compatible', 'https://fixture.invalid', 'staging-contract-fixture', 'fixture')

    def complete(self, messages):
        state = json.loads(messages[-1]['content'])
        output = {'schema_version': 'investigation-decision-v1', 'checks': [], 'assertions': [],
            'assumptions': [], 'actions': [], 'disposition': 'FINISH', 'reason': 'Deterministic staging execution fixture, not a real model response.', 'review': None}
        if 'REVIEW ONLY.' in messages[0]['content']:
            output['review'] = {'coverage_complete': True, 'unsupported_claims': [], 'unresolved_conflicts': [],
                'unverified_assumptions': [], 'reasonable_actions': True, 'reason': 'Fixture contract review, not model quality evidence.'}
        else:
            for req in state['intent']['requirements']:
                output['checks'].append({'attribute': req['attribute'], 'requirement_id': req['requirement_id'],
                    'question': 'Does the offered unit meet ' + req['attribute'] + '?', 'why_material': 'Explicit buyer requirement.',
                    'importance': 'required', 'applicability': 'APPLICABLE', 'origin': 'buyer', 'evidence_kind': req['evidence_kind']})
                observations = [e for e in state['evidence'] if e['attribute'] == req['attribute'] and e['kind'] == req['evidence_kind']
                    and e['subject'] == state['product']['subject'] and e['time'] == 'current' and e['certainty'] == 'asserted']
                values = []
                for entry in state['evidence']:
                    if entry['kind'] != 'seller_statement':
                        continue
                    match = re.search(re.escape(req['attribute']) + r' is (-?\d+(?:\.\d+)?%?)(?:\.|$)', entry['text'])
                    if match:
                        number = float(match[1].rstrip('%'))
                        output['assertions'].append({'attribute': req['attribute'], 'source_id': entry['evidence_id'],
                            'quote': entry['text'], 'number_quote': match[1] if '%' in match[1] else None, 'value': number, 'support': 'SUPPORTED',
                            'unit': 'offered', 'time': 'current', 'certainty': 'asserted'})
                        values.append(number)
                conflict = bool(values and observations and values[-1] != observations[-1]['value'])
                if not observations or conflict:
                    output.update(disposition='WAIT', actions=[{'tool': 'prepare_seller_question', 'params': {
                        'check_attributes': [req['attribute']],
                        'question': 'Could you clarify the current unit ' + req['attribute'] + ' and send matching evidence, if available?'
                            if conflict else 'Could you confirm the current unit ' + req['attribute'] + ' and send supporting evidence, if available?'}}])
        emit('model.fixture_completed', origin='fixture', dispatched=False, status='SUCCEEDED', usage_known=False)
        return Completion(output, 'fixture', 'staging-contract-fixture', {}, 'staging-fixture',
            telemetry={'origin': 'fixture', 'dispatched': False})
