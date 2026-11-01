"""Versioned procedures shared by the constrained planner and trace viewer."""
import hashlib
import json
import copy
import time

from .tools import CATALOG, STRING, STRINGS, ARRAY, ToolError, digest, obj, validate

SKILLS = {
    'battery_inspection': {'fields': ['battery_capacity_pct'],
        'procedure': 'Reuse readable maximum-capacity OCR; establish offered-unit association; compare threshold; request better evidence only for unresolved facts.'},
    'carrier_lock_inspection': {'fields': ['carrier_lock'],
        'procedure': 'Read carrier-lock settings, keep activation lock separate, reuse associated OCR.'},
    'screen_inspection': {'fields': ['visible_crack'],
        'procedure': 'Reuse complete associated front images. Model signals remain provisional; consolidate only the indispensable visual review.'},
    'identity_purchase_total': {'fields': ['model', 'storage_gb', 'asking_price_plus_shipping'],
        'procedure': 'Use selected-variant identity and fixed USD price plus known shipping; retain taxes separately.'},
    'conflict_outreach': {'fields': [],
        'procedure': 'Recognize attributable current seller updates; preserve source history and image evidence; ask only material unresolved questions.'},
}
SKILL_VERSION = 'purchase-skills-v2'

for name, spec in SKILLS.items():
    steps = ([{'id': 'updates', 'tool': 'resolve_current_seller_updates', 'version': '1',
               'params': {'reply_ids': {'$context': 'reply_ids'}}}]
             if name == 'conflict_outreach' else
             [{'id': 'inspect', 'tool': 'inspect_existing_evidence', 'version': '1',
               'params': {'image_ids': {'$context': 'image_ids'}}, 'when': 'not_decisive'}])
    steps += [
        {'id': 'associate', 'tool': 'qualify_seller_supplied_images', 'version': '1', 'params': {}, 'when': 'not_decisive'},
        {'id': 'assess', 'tool': 'assess_requirements', 'version': '1',
         'params': {'policy_version': {'$context': 'policy_version'}}},
        {'id': 'actions', 'tool': 'evidence_actions', 'version': '1',
         'params': {'candidate_ids': {'$input': 'candidate_ids'}}},
    ]
    spec.update(version='1', input_schema=obj({'candidate_ids': STRINGS}),
        output_schema=obj({'candidate_ids': STRINGS, 'buyer_tasks': ARRAY, 'state': STRING}),
        preconditions='active case; matching required fields or conflict review',
        evidence_conditions='attributable sources, qualified OCR, provisional vision, code-owned assessment',
        steps=steps, allowed_tools={s['tool']: s['version'] for s in steps},
        budgets={'max_tool_calls': 4, 'max_model_calls': 0, 'max_seconds': 100},
        waiting_conditions=['WAITING_SELLER', 'WAITING_HUMAN', 'WAITING_SELLER_AND_HUMAN'],
        stop_conditions=['STOPPED_UNKNOWN', 'STOPPED'], completion_conditions=['COMPLETE'],
        failure_conditions=['tool failure', 'invalid binding', 'stale input or lease'])
    spec['content_hash'] = digest(spec)

SKILL_HASH = digest(SKILLS)


def applicable_skills(record):
    fields = {f['field'] for f in record['analysis']['findings']}
    return [{'name': name, **spec}
            for name, spec in SKILLS.items() if not spec['fields'] or fields.intersection(spec['fields'])]


def bind(value, inputs, context, outputs):
    if isinstance(value, dict):
        if set(value) in ({'$input'}, {'$context'}, {'$step'}):
            kind, path = next(iter(value.items()))
            if not isinstance(path, str) or not path or any(not p.replace('_', '').isalnum() for p in path.split('.')):
                raise ToolError('invalid_skill_binding')
            current = {'$input': inputs, '$context': context, '$step': outputs}[kind]
            for part in path.split('.'):
                if not isinstance(current, dict) or part not in current:
                    raise ToolError('unknown_skill_binding')
                current = current[part]
            return copy.deepcopy(current)
        if any(key.startswith('$') for key in value):
            raise ToolError('invalid_skill_binding')
        return {k: bind(v, inputs, context, outputs) for k, v in value.items()}
    if isinstance(value, list):
        return [bind(v, inputs, context, outputs) for v in value]
    return value


class SkillRunner:
    def __init__(self, runtime):
        self.runtime = runtime

    def check(self, name, version, inputs):
        if name not in SKILLS or SKILLS[name]['version'] != version:
            raise ToolError('unknown_skill_or_version')
        spec = SKILLS[name]
        validate(inputs, spec['input_schema'])
        fields = {f['field'] for f in self.runtime.record['analysis']['findings']}
        if spec['fields'] and not fields.intersection(spec['fields']):
            raise ToolError('skill_precondition_fields')
        from .policy import candidates
        available = {c['candidate_id']: c for c in candidates(self.runtime.record)[0]}
        if any(c not in available or spec['fields'] and available[c]['field'] not in spec['fields'] for c in inputs['candidate_ids']):
            raise ToolError('skill_candidate_scope')
        if len(spec['steps']) > spec['budgets']['max_tool_calls']:
            raise ToolError('skill_budget')
        for step in spec['steps']:
            if spec['allowed_tools'].get(step['tool']) != step['version'] or step['tool'] not in CATALOG:
                raise ToolError('skill_tool_permission')
            if CATALOG[step['tool']].cost == 'llm' or CATALOG[step['tool']].permission != 'case_internal':
                raise ToolError('skill_tool_budget_or_permission')
        return spec

    def execute(self, name, version, inputs, *, invocation=None):
        spec = self.check(name, version, inputs)
        runtime = self.runtime
        key = invocation or 'skill:' + digest([name, version, runtime.revision, inputs])
        data = {'name': name, 'version': version, 'content_hash': spec['content_hash'], 'input': inputs, 'steps': []}
        if not runtime.repo.workflow_put(runtime.job, runtime.revision, key, 'skill', 'RUNNING', data):
            raise ToolError('stale_skill')
        context = {'image_ids': [i['image_id'] for i in runtime.record['images']],
                   'reply_ids': [r['reply_id'] for r in runtime.record['replies']], 'policy_version': 'purchase-policy-v1'}
        outputs = {}
        started = time.monotonic()
        try:
            for step in spec['steps']:
                if time.monotonic() - started >= spec['budgets']['max_seconds']:
                    raise ToolError('skill_time_budget')
                if step.get('when') == 'not_decisive' and (runtime.record['listing_status'] != 'active' or any(f.get('decision') == 'DECLINE_ON_DISCLOSURE'
                        or f['requirement_status'] == 'UNMET' for f in runtime.record['analysis']['findings'])):
                    data['steps'].append({'id': step['id'], 'status': 'SKIPPED_DECISIVE'})
                    continue
                params = bind(step['params'], inputs, context, outputs)
                outputs[step['id']] = runtime.call(step['tool'], params, version=step['version'], permissions={'case_internal'})
                data['steps'].append({'id': step['id'], 'status': 'SUCCEEDED', 'output': outputs[step['id']]})
                if not runtime.repo.workflow_put(runtime.job, runtime.revision, key, 'skill', 'RUNNING', data):
                    raise ToolError('stale_skill')
            output = outputs['actions']
            validate(output, spec['output_schema'])
            data['output'] = output
            if not runtime.repo.workflow_put(runtime.job, runtime.revision, key, 'skill', output['state'], data):
                raise ToolError('stale_skill')
            return output
        except Exception as error:
            runtime.repo.workflow_put(runtime.job, runtime.revision, key, 'skill', 'FAILED', {**data, 'reason_code': type(error).__name__})
            raise
