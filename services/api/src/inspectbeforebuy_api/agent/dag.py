import copy
import re
import time

from .skills import SKILLS, SkillRunner, applicable_skills
from .tools import CATALOG, ToolError, digest, obj, validate

VERSION = 'purchase-dag-v1'
STOPS = ['input_changed', 'lease_lost', 'budget_exhausted', 'node_failed']
MODEL_TOOLS = {'assess_requirements', 'collect_evidence_actions'}


def context(record):
    return digest(record)


def rule_plan(record, options, *, outreach=True):
    from .service import rule_selection
    selected = {o['candidate_id'] for o in rule_selection(options)} if outreach else set()
    nodes = []
    for spec in applicable_skills(record):
        ids = [o['candidate_id'] for o in options if o['candidate_id'] in selected
               and o['field'] in spec['fields']]
        nodes.append({'id': spec['name'], 'kind': 'skill', 'name': spec['name'], 'version': spec['version'],
                      'params': {'candidate_ids': ids}, 'depends_on': []})
    nodes.append({'id': 'collect', 'kind': 'tool', 'name': 'collect_evidence_actions', 'version': '1',
                  'params': {'groups': [{'$ref': n['id'] + '.candidate_ids'} for n in nodes]},
                  'depends_on': [n['id'] for n in nodes]})
    return {'schema_version': VERSION, 'plan_id': 'rule_' + digest([record['revision'], context(record), outreach])[:24],
            'input_revision': record['revision'], 'context_fingerprint': context(record), 'nodes': nodes,
            'budgets': {'max_tool_calls': 32, 'max_seconds': 120, 'max_retries': 0},
            'stop_conditions': STOPS, 'reason': 'Run applicable evidence procedures and collect their validated actions.'}


def output_schema(node):
    return SKILLS[node['name']]['output_schema'] if node['kind'] == 'skill' else CATALOG[node['name']].output_schema


def sample(schema):
    return {'array': [], 'object': {}, 'string': '', 'boolean': False, 'integer': 1, 'number': 1}.get(schema.get('type'))


def resolve(value, outputs):
    if isinstance(value, dict):
        if set(value) == {'$ref'}:
            path = value['$ref']
            if not isinstance(path, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}\.[a-z_]+', path):
                raise ToolError('plan_reference_syntax')
            node, field = path.split('.')
            if node not in outputs or field not in outputs[node]:
                raise ToolError('plan_reference_missing')
            return copy.deepcopy(outputs[node][field])
        if any(k.startswith('$') for k in value):
            raise ToolError('plan_reference_invalid')
        return {k: resolve(v, outputs) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, outputs) for v in value]
    return value


def references(value):
    if isinstance(value, dict):
        if '$ref' in value:
            if set(value) != {'$ref'} or not isinstance(value['$ref'], str):
                raise ToolError('plan_reference_invalid')
            yield value['$ref']
        else:
            for child in value.values():
                yield from references(child)
    elif isinstance(value, list):
        for child in value:
            yield from references(child)


def validate_plan(plan, runtime, options, *, outreach=True):
    required = {'schema_version', 'plan_id', 'input_revision', 'context_fingerprint', 'nodes', 'budgets', 'stop_conditions', 'reason'}
    if not isinstance(plan, dict) or set(plan) != required:
        raise ToolError('plan_schema_invalid')
    if plan['schema_version'] != VERSION or type(plan['input_revision']) is not int or plan['input_revision'] != runtime.revision:
        raise ToolError('plan_input_revision')
    if plan['context_fingerprint'] != context(runtime.record):
        raise ToolError('plan_context_changed')
    if (not isinstance(plan['plan_id'], str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', plan['plan_id'])
            or not isinstance(plan['reason'], str) or not 1 <= len(plan['reason']) <= 2000):
        raise ToolError('plan_identity')
    budgets = plan['budgets']
    if (not isinstance(budgets, dict) or set(budgets) != {'max_tool_calls', 'max_seconds', 'max_retries'}
            or any(type(v) is not int for v in budgets.values()) or not 1 <= budgets['max_tool_calls'] <= 32
            or not 1 <= budgets['max_seconds'] <= 120 or budgets['max_retries'] != 0):
        raise ToolError('plan_budget')
    if plan['stop_conditions'] != STOPS:
        raise ToolError('plan_stop_conditions')
    nodes = plan['nodes']
    if not isinstance(nodes, list) or not 2 <= len(nodes) <= 8:
        raise ToolError('plan_node_limit')
    by_id = {}
    for node in nodes:
        if not isinstance(node, dict) or set(node) != {'id', 'kind', 'name', 'version', 'params', 'depends_on'}:
            raise ToolError('plan_node_schema')
        if not isinstance(node['id'], str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', node['id']) or node['id'] in by_id:
            raise ToolError('plan_duplicate_node')
        if any(not isinstance(node[key], str) for key in ('kind', 'name', 'version')):
            raise ToolError('plan_node_reference')
        if (not isinstance(node['depends_on'], list) or any(not isinstance(d, str) for d in node['depends_on'])
                or len(set(node['depends_on'])) != len(node['depends_on'])):
            raise ToolError('plan_dependencies')
        by_id[node['id']] = node
    order, ancestors, outputs, depth = [], {}, {}, {}
    while len(order) < len(nodes):
        ready = sorted(n for n, node in by_id.items() if n not in order and set(node['depends_on']) <= set(order))
        if not ready:
            raise ToolError('plan_cycle_or_missing_dependency')
        for identity in ready:
            node = by_id[identity]
            ancestors[identity] = set(node['depends_on']) | set().union(*(ancestors[d] for d in node['depends_on']))
            depth[identity] = 1 + max((depth[d] for d in node['depends_on']), default=0)
            if depth[identity] > 5:
                raise ToolError('plan_depth_limit')
            for path in references(node['params']):
                if path.split('.')[0] not in ancestors[identity]:
                    raise ToolError('plan_reference_dependency')
            bound = resolve(node['params'], outputs)
            if node['kind'] == 'skill':
                spec = SkillRunner(runtime).check(node['name'], node['version'], bound)
                for tool, version in spec['allowed_tools'].items():
                    available, reason = runtime.available(tool)
                    if not available or CATALOG[tool].version != version:
                        if tool in ('inspect_existing_evidence', 'qualify_seller_supplied_images') and not outreach:
                            continue
                        raise ToolError('plan_skill_tool_unavailable:' + str(reason))
            elif node['kind'] == 'tool':
                if node['name'] not in MODEL_TOOLS:
                    raise ToolError('plan_tool_permission')
                for path in references(node['params']):
                    source = path.split('.')[0]
                    if source not in ancestors[identity]:
                        raise ToolError('plan_reference_dependency')
                bound = resolve(node['params'], outputs)
                runtime.check(node['name'], node['version'], bound, permissions={'case_internal'})
            else:
                raise ToolError('plan_node_kind')
            outputs[identity] = {k: sample(v) for k, v in output_schema(node).get('properties', {}).items()}
            if node['kind'] == 'skill':
                outputs[identity]['candidate_ids'] = bound['candidate_ids']
            order.append(identity)
    collectors = [n for n in nodes if n['kind'] == 'tool' and n['name'] == 'collect_evidence_actions']
    skills = [n for n in nodes if n['kind'] == 'skill']
    if len(collectors) != 1 or not skills or order[-1] != collectors[0]['id']:
        raise ToolError('plan_missing_skill_or_collector')
    collector = collectors[0]
    if ancestors[collector['id']] != set(by_id) - {collector['id']}:
        raise ToolError('plan_disconnected_node')
    groups = collector['params']['groups']
    if not groups or any(not isinstance(g, dict) or set(g) != {'$ref'} or g['$ref'].split('.')[0] not in {s['id'] for s in skills}
                         or g['$ref'].split('.')[-1] != 'candidate_ids' for g in groups):
        raise ToolError('plan_collector_requires_skill_outputs')
    estimate = sum(len(SKILLS[n['name']]['steps']) if n['kind'] == 'skill' else 1 for n in nodes)
    if estimate > budgets['max_tool_calls']:
        raise ToolError('plan_tool_budget')
    proposed = list(dict.fromkeys(i for g in groups for i in outputs[g['$ref'].split('.')[0]]['candidate_ids']))
    if proposed:
        from .service import verify_selection
        verify_selection({'candidate_ids': proposed, 'reason': plan['reason']}, options)
    elif options and outreach:
        raise ToolError('plan_empty_outreach')
    return order


class DagExecutor:
    def __init__(self, runtime):
        self.runtime = runtime

    def execute(self, plan, options, *, outreach=True):
        runtime = self.runtime
        order = validate_plan(plan, runtime, options, outreach=outreach)
        key = 'plan:' + digest(plan)
        data = {'plan': plan, 'order': order, 'tool_contracts': {k: v.version for k, v in CATALOG.items()},
                'skill_hashes': {k: v['content_hash'] for k, v in SKILLS.items()}}
        if not runtime.repo.workflow_put(runtime.job, runtime.revision, key, 'plan', 'RUNNING', data):
            raise ToolError('stale_plan')
        nodes = {n['id']: n for n in plan['nodes']}
        outputs, completed = {}, []
        started, calls = time.monotonic(), runtime.calls
        try:
            for identity in order:
                if time.monotonic() - started >= plan['budgets']['max_seconds'] or runtime.calls - calls >= plan['budgets']['max_tool_calls']:
                    raise ToolError('plan_execution_budget')
                node = nodes[identity]
                node_key = key + ':node:' + identity
                fingerprint = digest(runtime.record)
                old = runtime.repo.workflow_get(runtime.job['run_id'], node_key)
                if old and old['status'] == 'SUCCEEDED' and old['fingerprint'] == fingerprint:
                    runtime.record.update(copy.deepcopy(old['patch']))
                    outputs[identity] = old['output']
                else:
                    if not runtime.repo.workflow_put(runtime.job, runtime.revision, node_key, 'node', 'RUNNING', {'node': node, 'fingerprint': fingerprint}):
                        raise ToolError('stale_node')
                    before = copy.deepcopy(runtime.record)
                    params = resolve(node['params'], outputs)
                    if node['kind'] == 'skill':
                        output = SkillRunner(runtime).execute(node['name'], node['version'], params, invocation=node_key + ':skill')
                    else:
                        output = runtime.call(node['name'], params, version=node['version'], permissions={'case_internal'})
                    outputs[identity] = output
                    patch = {k: v for k, v in runtime.record.items() if before.get(k) != v}
                    if not runtime.repo.workflow_put(runtime.job, runtime.revision, node_key, 'node', 'SUCCEEDED',
                            {'node': node, 'fingerprint': fingerprint, 'output': output, 'patch': patch}):
                        raise ToolError('stale_node')
                completed.append(identity)
            if not runtime.repo.workflow_put(runtime.job, runtime.revision, key, 'plan', 'SUCCEEDED', {**data, 'completed': completed}):
                raise ToolError('stale_plan')
            return outputs[order[-1]]['candidate_ids']
        except Exception as error:
            for identity in order[len(completed):]:
                runtime.repo.workflow_put(runtime.job, runtime.revision, key + ':node:' + identity, 'node',
                    'FAILED' if identity == order[len(completed)] else 'BLOCKED', {'node': nodes[identity], 'reason_code': type(error).__name__})
            runtime.repo.workflow_put(runtime.job, runtime.revision, key, 'plan', 'FAILED', {**data, 'completed': completed, 'reason_code': type(error).__name__})
            raise
