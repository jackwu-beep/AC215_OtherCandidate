import copy
from dataclasses import dataclass
import hashlib
import json
import math
import queue
import threading
import time


class ToolError(ValueError):
    pass


class TransientToolError(ToolError):
    pass


class UnknownOutcome(ToolError):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def obj(properties=None, required=None, extra=False):
    properties = properties or {}
    return {'type': 'object', 'properties': properties,
            'required': list(properties) if required is None else required, 'additionalProperties': extra}


STRING = {'type': 'string'}
STRINGS = {'type': 'array', 'items': STRING, 'maxItems': 100}
OBJECT = {'type': 'object'}
ARRAY = {'type': 'array'}
FINDINGS = {'type': 'array', 'items': obj({'field': STRING,
    'requirement_status': {'type': 'string', 'enum': ['MET', 'UNMET', 'UNKNOWN']},
    'evidence_status': {'type': 'string', 'enum': ['SUPPORTED', 'CONFLICTING', 'UNKNOWN']}}, extra=True)}
VERDICT = {'type': 'string', 'enum': ['SUITABLE', 'UNSUITABLE', 'INSUFFICIENTLY_VERIFIED']}


def validate(value, schema):
    if isinstance(value, float) and not math.isfinite(value):
        raise ToolError('schema_non_finite_number')
    kind = schema.get('type')
    valid = {'object': isinstance(value, dict), 'array': isinstance(value, list),
             'string': isinstance(value, str), 'integer': type(value) is int,
             'number': type(value) in (int, float), 'boolean': type(value) is bool,
             'null': value is None}
    if kind and not valid.get(kind, False):
        raise ToolError('schema_type:' + kind)
    if 'enum' in schema and value not in schema['enum']:
        raise ToolError('schema_enum')
    if isinstance(value, dict):
        properties = schema.get('properties', {})
        if not set(schema.get('required', ())) <= set(value):
            raise ToolError('schema_required')
        if schema.get('additionalProperties') is False and set(value) - set(properties):
            raise ToolError('schema_extra_parameter')
        for name in value.keys() & properties.keys():
            validate(value[name], properties[name])
    if isinstance(value, list):
        if not schema.get('minItems', 0) <= len(value) <= schema.get('maxItems', 1000):
            raise ToolError('schema_array_limit')
        for item in value:
            validate(item, schema.get('items', {}))


@dataclass(frozen=True)
class ToolSpec:
    name: str
    input_schema: dict
    output_schema: dict
    description: str
    version: str = '1'
    permission: str = 'case_internal'
    effect: str = 'case_patch'
    timeout: float = 50
    retries: int = 0
    idempotent: bool = True
    cache: str = 'input_context'
    watches: tuple = ()
    cost: str = 'local'
    configuration: tuple = ()

    def public(self, available=True, reason=None):
        return {**self.__dict__, 'available': available, 'unavailable_reason': reason,
                'preconditions': 'active case, current input revision and live worker lease',
                'budget': {'attempts': self.retries + 1, 'timeout_seconds': self.timeout}}


CATALOG = {spec.name: spec for spec in (
    ToolSpec('read_case', obj({'tracker_id': STRING}), obj({'tracker_revision': {'type': 'integer'},
        'snapshot_sha256': STRING, 'requirements': OBJECT, 'policy_version': STRING, 'skills': ARRAY}), 'Read the trusted case'),
    ToolSpec('resolve_current_seller_updates', obj({'reply_ids': STRINGS}), ARRAY, 'Normalize attributable seller updates'),
    ToolSpec('verify_seller_semantics', obj({'reply_ids': STRINGS}), obj({'verified': ARRAY, 'unavailable': ARRAY, 'covered': STRINGS}),
        'Bounded semantic review of unsupported seller wording; unavailable review remains unknown',
        version='5', permission='controller', timeout=100, cost='llm'),
    ToolSpec('inspect_existing_evidence', obj({'image_ids': STRINGS}), obj({'gallery': ARRAY, 'existing': ARRAY,
        'raw_image_results': ARRAY}), 'Inspect trusted attachment references with existing OCR and gallery adapters',
        watches=('images', 'observations', 'agent_inspection_fingerprints', 'agent_gallery_attempted', 'ebay_source'), cost='image_read'),
    ToolSpec('qualify_seller_supplied_images', obj(), ARRAY, 'Qualify seller supplied image association'),
    ToolSpec('assess_requirements', obj({'policy_version': STRING}), obj({'suitability': VERDICT, 'findings': FINDINGS}),
        'Apply the existing deterministic assessment'),
    ToolSpec('plan_next_actions', obj({'candidate_ids': STRINGS}), {'type': 'array', 'minItems': 2, 'maxItems': 2, 'items': OBJECT}, 'Constrained model or rule planning',
        version='2', effect='provider_request', timeout=100, cache='input_context', cost='llm', idempotent=False, configuration=('LLM_PROVIDER',)),
    ToolSpec('review_resolution_paths', obj(), OBJECT, 'Revisit remaining goal fulfillment paths after seller evidence; never authorizes closure or sending',
        permission='controller', timeout=100, cost='llm'),
    ToolSpec('verify_final_result', obj({'suitability': STRING}), obj({'passed': {'type': 'boolean'},
        'checks': STRINGS, 'policy_version': STRING}), 'Verify the code-owned final decision', permission='controller'),
    ToolSpec('publish_result', obj({'tracker_revision': {'type': 'integer'}}), obj({'applied': {'type': 'boolean'}}),
        'Publish through the fenced domain transaction', permission='controller', effect='publish', cache='none', idempotent=False),
    ToolSpec('evidence_actions', obj({'candidate_ids': STRINGS}), obj({'candidate_ids': STRINGS, 'buyer_tasks': ARRAY,
        'state': STRING}), 'Resolve validated field evidence actions without sending messages'),
    ToolSpec('collect_evidence_actions', obj({'groups': {'type': 'array', 'items': STRINGS, 'maxItems': 8}}),
        obj({'candidate_ids': STRINGS}), 'Combine validated predecessor action proposals'),
    ToolSpec('ocr_read', obj({'image_ids': STRINGS}), OBJECT, 'Explicit OCR adapter boundary for trusted attachments',
        permission='adapter', cost='image_read'),
    ToolSpec('vision_read', obj({'image_ids': STRINGS}), OBJECT, 'Provisional image signal; never independent device evidence',
        permission='adapter', cost='network_read', configuration=('VISION_URL',)),
    ToolSpec('ebay_read', obj(), OBJECT, 'Application OAuth and product read adapter', permission='adapter',
        cost='network_read', configuration=('EBAY_CLIENT_ID', 'EBAY_CLIENT_SECRET')),
    ToolSpec('rag_guidance', obj({'fields': STRINGS}), OBJECT, 'General guidance only, never device observation',
        permission='adapter', cost='network_read', configuration=('RAG_URL',)),
)}


class ToolRuntime:
    def __init__(self, repo, job, record, handlers=None, permissions=('case_internal', 'controller')):
        self.repo, self.job, self.record = repo, job, record
        self.revision = record['revision']
        self.handlers = handlers or {}
        self.permissions = set(permissions)
        self.calls = 0
        self.cache_hits = 0

    def available(self, name):
        from ..config_env import runtime_env
        import shutil
        env = runtime_env()
        spec = CATALOG[name]
        if name not in self.handlers:
            return False, 'adapter_not_bound'
        if spec.permission == 'adapter' and any(not env.get(key) for key in spec.configuration):
            return False, 'configuration_missing:' + ','.join(spec.configuration)
        if name == 'ocr_read' and not shutil.which('tesseract'):
            return False, 'dependency_missing:tesseract'
        return True, None

    def check(self, name, version, inputs, permissions=None):
        if name not in CATALOG or CATALOG[name].version != version:
            raise ToolError('unknown_tool_or_version')
        spec = CATALOG[name]
        if spec.permission not in (self.permissions if permissions is None else permissions):
            raise ToolError('tool_permission_denied')
        available, reason = self.available(name)
        if not available:
            raise ToolError('tool_unavailable:' + reason)
        validate(inputs, spec.input_schema)
        if 'policy_version' in inputs and inputs['policy_version'] != 'purchase-policy-v1':
            raise ToolError('policy_version_mismatch')
        if 'tracker_id' in inputs and inputs['tracker_id'] != self.record['tracker_id']:
            raise ToolError('foreign_case')
        if set(inputs.get('image_ids', ())) - {i['image_id'] for i in self.record['images']}:
            raise ToolError('unknown_evidence_reference')
        if set(inputs.get('reply_ids', ())) - {r['reply_id'] for r in self.record['replies']}:
            raise ToolError('unknown_reply_reference')
        return spec

    @staticmethod
    def catalog():
        from ..config_env import runtime_env
        import shutil
        env = runtime_env()
        result = []
        for spec in CATALOG.values():
            missing = [key for key in spec.configuration if not env.get(key)] if spec.permission == 'adapter' else []
            reason = 'configuration_missing:' + ','.join(missing) if missing else None
            if spec.name == 'ocr_read' and not shutil.which('tesseract'):
                reason = 'dependency_missing:tesseract'
            result.append(spec.public(reason is None, reason))
        return result

    def call(self, name, inputs, operation=None, *, version='1', permissions=None):
        import time
        from ..observability import emit
        started, cached, status = time.monotonic(), self.cache_hits, 'FAILED'
        try:
            result = self._call(name, inputs, operation, version=version, permissions=permissions)
            status = 'SUCCEEDED'
            return result
        except UnknownOutcome:
            status = 'UNKNOWN'
            raise
        finally:
            emit('tool.completed', tool=name if name in CATALOG else 'unrecognized', status=status,
                duration_ms=round((time.monotonic() - started) * 1000, 3),
                origin='cache' if self.cache_hits > cached else 'tool')

    def _call(self, name, inputs, operation=None, *, version='1', permissions=None):
        try:
            spec = self.check(name, version, inputs, permissions)
        except ToolError as error:
            self.repo.audit(self.job, 'tool_rejected', {'tool': name, 'version': version}, {'reason_code': str(error)}, 'REJECTED')
            raise
        if self.calls >= 64 or not self.repo.workflow_live(self.job, self.revision):
            raise ToolError('tool_budget_or_stale_worker')
        self.calls += 1
        watched = ({key: self.record.get(key) for key in spec.watches} if spec.watches else
                   {'record': self.record, 'input_revision': self.revision})
        contract_hash = digest(spec.__dict__)
        key = 'tool:' + digest([name, version, contract_hash, inputs, watched])
        cached = self.repo.workflow_get(self.job['run_id'], key) if spec.cache != 'none' else None
        if cached and cached['status'] == 'SUCCEEDED':
            validate(cached['output'], spec.output_schema)
            self.record.update(copy.deepcopy(cached.get('patch', {})))
            self.cache_hits += 1
            self.repo.audit(self.job, 'tool_cache_hit', {'tool': name, 'key': key}, {'source_call_id': cached['call_id']}, 'SUCCEEDED')
            return copy.deepcopy(cached['output'])
        if cached and cached['status'] in ('STARTED', 'UNKNOWN', 'TIMED_OUT') and not spec.idempotent:
            raise UnknownOutcome('side_effect_outcome_unknown')
        call = self.repo.audit(self.job, name, {**inputs, '_contract': {'version': version, 'revision': self.revision,
            'run_id': self.job['run_id'], 'execution_id': self.job['execution_id'], 'key': key, 'content_hash': contract_hash}}, status='STARTED')
        if not self.repo.workflow_put(self.job, self.revision, key, 'tool', 'STARTED', {'call_id': call}):
            raise ToolError('stale_worker')
        operation = operation or (lambda record: self.handlers[name](record, inputs))
        for attempt in range(spec.retries + 1):
            private = copy.deepcopy(self.record)
            ready = queue.Queue(maxsize=1)
            attempt_key = 'tool_attempt:' + call + ':' + str(attempt)
            self.repo.workflow_put(self.job, self.revision, attempt_key, 'tool_attempt', 'STARTED', {'call_id': call, 'attempt': attempt})
            expired = threading.Event()
            def run():
                raw = None
                try:
                    raw = operation(private)
                    output = json.loads(json.dumps(raw))
                    validate(output, spec.output_schema)
                    value = (output, None, raw)
                except BaseException as error:
                    value = (None, error, json.loads(json.dumps(raw, default=lambda v: {'invalid_type': type(v).__name__})))
                ready.put(value)
                if expired.is_set():
                    self.repo.finish_model(call, {'raw_output': value[2], 'reason_code': 'late_tool_result'}, 'LATE_RESULT')
            from ..observability import threaded
            thread = threading.Thread(target=threaded(run), daemon=True)
            thread.start()
            try:
                output, error, raw = ready.get(timeout=spec.timeout)
            except queue.Empty:
                expired.set()
                status = 'TIMED_OUT' if spec.idempotent and spec.effect != 'provider_request' else 'UNKNOWN'
                self.repo.workflow_put(self.job, self.revision, key, 'tool', status, {'call_id': call})
                self.repo.workflow_put(self.job, self.revision, attempt_key, 'tool_attempt', status, {'call_id': call})
                self.repo.finish_model(call, {'reason_code': status.lower()}, status)
                raise UnknownOutcome(status.lower())
            if error:
                retry = isinstance(error, TransientToolError) and spec.idempotent and attempt < spec.retries
                status = 'RETRYABLE' if retry else 'UNKNOWN' if isinstance(error, UnknownOutcome) else 'FAILED'
                self.repo.workflow_put(self.job, self.revision, attempt_key, 'tool_attempt', status,
                                       {'call_id': call, 'reason_code': str(error) if isinstance(error, ToolError) else type(error).__name__})
                if retry:
                    continue
                self.repo.workflow_put(self.job, self.revision, key, 'tool', status, {'call_id': call})
                self.repo.finish_model(call, {'reason_code': type(error).__name__, 'raw_output': raw}, status)
                raise error
            patch = {k: v for k, v in private.items() if self.record.get(k) != v}
            live = spec.effect == 'publish' or self.repo.workflow_live(self.job, self.revision)
            if not live:
                self.repo.finish_model(call, {'raw_output': output, 'reason_code': 'stale_tool_result'}, 'LATE_RESULT')
                raise ToolError('stale_tool_result')
            value = {'call_id': call, 'output': output, 'patch': patch, 'version': version}
            if not self.repo.workflow_put(self.job, self.revision, key, 'tool', 'SUCCEEDED', value, published=spec.effect == 'publish'):
                raise ToolError('stale_tool_result')
            self.repo.workflow_put(self.job, self.revision, attempt_key, 'tool_attempt', 'SUCCEEDED', {'call_id': call}, published=spec.effect == 'publish')
            self.record.update(patch)
            self.repo.finish_model(call, output, 'SUCCEEDED')
            return output
