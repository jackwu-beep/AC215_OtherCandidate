import copy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import time
from unittest.mock import patch
from uuid import uuid4
import os

import httpx

from ..cache_usage import cache_fields
from ..investigation_prompts import planner_messages
from ..llm import JsonModel, ModelError
from .budget import BudgetError, NANO


class CaptureTransport(httpx.HTTPTransport):
    def __init__(self, capture):
        super().__init__(trust_env=False, retries=0)
        self.capture = capture

    def handle_request(self, request):
        self.capture['request_body'] = json.loads(request.content)
        response = super().handle_request(request)
        response.read()
        self.capture['http_status'] = response.status_code
        self.capture['response_headers'] = {k: response.headers[k] for k in
            ('content-type', 'date', 'x-request-id', 'x-goog-request-id', 'server-timing', 'x-cloud-trace-context') if k in response.headers}
        try:
            self.capture['response_body'] = response.json()
        except ValueError:
            self.capture['response_body'] = None
        return response


def packets(archive, nonce):
    records = json.loads(Path(archive).read_text())
    original = next(r['messages'] for r in records if r['status'] == 'SUCCEEDED' and r['config']['role'] == 'planner')
    text = original[0]['content'].split('\nAvailable tools and strict parameter schemas: ', 1)[1]
    tools, _ = json.JSONDecoder().raw_decode(text)
    optimized = planner_messages(json.loads(original[-1]['content']), tools)
    if json.loads(original[-1]['content']) != json.loads(optimized[-1]['content']):
        raise ValueError('cache_probe_inputs_not_equivalent')
    result = {}
    for name, packet in (('before', original), ('after', optimized)):
        packet = copy.deepcopy(packet)
        packet[0]['content'] = 'Cache measurement ' + nonce + ' ' + name + '.\n' + packet[0]['content']
        packet.append({'role': 'system', 'content': 'For this diagnostic request only, return exactly {"status":"OK"}. '
            'This overrides earlier output-schema instructions. Do not produce a plan, explanation or actions.'})
        result[name] = packet
    return result


def run_probe(budget, settings, archive, destination, *, model_factory=None, pause=time.sleep):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    nonce = uuid4().hex
    variants = packets(archive, nonce)
    before = budget.status()
    rows = []
    settings = replace(settings, max_output_tokens=64, timeout=45)
    for variant in ('before', 'after'):
        for repetition in (1, 2):
            if repetition == 2:
                pause(3)
            capture = {}
            model = model_factory(settings, capture) if model_factory else JsonModel(settings, transport=CaptureTransport(capture))
            label = 'kv-cache-probe:' + nonce + ':' + variant + ':' + str(repetition)
            started = time.monotonic()
            with patch.dict(os.environ, {'IBB_EVAL10_BUDGET_DB': str(budget.path), 'IBB_EVAL10_PHASE': 'cache_probe',
                    'IBB_EVAL10_LABEL': label}):
                try:
                    answer = model.complete(variants[variant])
                    usage, output, request_id = answer.usage, answer.data, answer.request_id
                    error = None
                except ModelError as failure:
                    usage = failure.receipt.get('usage') or {}
                    request_id = failure.receipt.get('provider_request_id')
                    error, output = str(failure), None
                except BudgetError as failure:
                    summary = {'nonce': nonce, 'formal_evaluation_run': False, 'budget_before': before,
                        'budget_after': budget.status(), 'rows': rows, 'complete': False, 'stopped': str(failure)}
                    (destination / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n')
                    return summary
            raw = json.dumps(variants[variant], ensure_ascii=False, separators=(',', ':')).encode()
            observation = cache_fields(usage)
            total, completion = usage.get('prompt_tokens'), usage.get('completion_tokens')
            known = type(total) is int and total >= 0 and type(completion) is int and completion >= 0
            upper = (total * 300 + completion * 1200) / NANO if known else None
            cached = observation['cache_hit_tokens']
            estimated = ((total - cached) * 300 + cached * 30 + completion * 1200) / NANO if known and cached is not None else None
            row = {'variant': variant, 'repetition': repetition, 'label': label, 'request_id': request_id,
                'messages_sha256': hashlib.sha256(raw).hexdigest(), 'input_bytes': len(raw),
                'latency_seconds': round(time.monotonic() - started, 3), 'usage': usage, **observation,
                'cache_hit_rate': cached / total if cached is not None and total else None,
                'cost_without_cache_usd': upper, 'cache_adjusted_estimate_usd': estimated,
                'output': output, 'error': error, 'capture': capture}
            rows.append(row)
            (destination / (variant + '-' + str(repetition) + '.json')).write_text(json.dumps(row, ensure_ascii=False, indent=2) + '\n')
            summary = {'nonce': nonce, 'formal_evaluation_run': False, 'budget_before': before,
                'budget_after': budget.status(), 'rows': rows, 'complete': len(rows) == 4}
            (destination / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n')
    return summary
