"""Preview or send sanitized traces from a completed frozen purchase benchmark."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


def read_rows(path, query, parameters=()):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        return db.execute(query, parameters).fetchall()


def unix_nanos(value):
    moment = datetime.fromisoformat(value)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    delta = moment - epoch
    return (delta.days * 86400 + delta.seconds) * 10**9 + delta.microseconds * 1000


def percentage(value):
    return type(value) in (int, float) and 0 <= value <= 100


def verdict(value):
    return value if value in ('SUITABLE', 'UNSUITABLE', 'INCONCLUSIVE', 'NEEDS_REVIEW') else 'UNKNOWN'


def step_summary(tool, output):
    if not isinstance(output, dict):
        return {}
    if tool == 'verify_final_result':
        return {'verified': output.get('passed') is True}
    if tool == 'publish_result':
        return {'applied': output.get('applied') is True}
    if tool == 'inspect_existing_evidence':
        matches = []
        for image in output.get('raw_image_results', []):
            for row in image.get('observations', []):
                if row.get('field') != 'battery_capacity_pct' or not percentage(row.get('value')):
                    continue
                association = row.get('association')
                if association not in ('seller_asserted_unit', 'sample'):
                    association = 'unknown'
                matches.append({'percent': row['value'], 'association': association})
        return {'ocr_battery': matches} if matches else {}
    if tool == 'assess_requirements':
        finding = next((row for row in output.get('findings', [])
                        if row.get('field') == 'battery_capacity_pct'), None)
        summary = {'verdict': verdict(output.get('suitability'))}
        if finding is not None:
            summary['battery_evidence_conflict'] = finding.get('material_conflict') is True
            summary.update({key: finding[key] for key in ('declared_value', 'observed_value')
                            if percentage(finding.get(key))})
        return summary
    return {}


def case_trace(root, case_id, row, metadata):
    runtime, score = row['runtime'], row['score']
    trace_id = sha256(runtime['case_id'].encode()).hexdigest()[:32]
    root_span_id = sha256((trace_id + ':case').encode()).hexdigest()[:16]
    calls = read_rows(root / 'cases' / case_id / 'tracking.sqlite3',
                      'SELECT id, tool, status, payload FROM agent_audit WHERE run_id=? ORDER BY rowid',
                      (runtime['case_id'],))
    spans = []
    for call_id, tool, status, raw in calls:
        call = json.loads(raw)
        start = unix_nanos(call['at'])
        end = unix_nanos(call.get('finished_at') or call['at'])
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,79}', tool):
            tool = 'unknown_tool'
        span_id = sha256((trace_id + ':' + call_id).encode()).hexdigest()[:16]
        error = status not in ('SUCCEEDED', 'RUNNING', 'STARTED')
        attrs = {'openinference.span.kind': 'LLM' if tool.startswith('model.') else 'TOOL',
                 'ibb.tool.completed': status == 'SUCCEEDED'}
        output = step_summary(tool, call.get('output'))
        if output:
            attrs['output.value'] = json.dumps(output, sort_keys=True)
        spans.append(dict(name=tool, span_id=span_id, parent_span_id=root_span_id,
                          start_ns=start, end_ns=max(start, end), error=error, attributes=attrs))
    if not spans:
        raise ValueError(f'{case_id} has no audit spans')
    start = min(span['start_ns'] for span in spans)
    end = max(span['end_ns'] for span in spans)
    attributes = {'openinference.span.kind': 'AGENT', 'ibb.eval.case_id': case_id,
                  'ibb.eval.passed': bool(score['passed']), 'ibb.eval.verdict': verdict(score.get('prediction')),
                  'ibb.eval.false_recommendation': bool(score['false_recommendation']),
                  'ibb.eval.model_requests': int(runtime['actual_model_requests'])}
    ref = metadata.get('agent_ref', '')
    if re.fullmatch(r'[0-9a-f]{40}', ref):
        attributes['traceroot.git.ref'] = ref
    root_span = dict(name=f'purchase-benchmark/{case_id}', span_id=root_span_id, parent_span_id='',
                     start_ns=start, end_ns=end, error=not score['passed'], attributes=attributes)
    return dict(case_id=case_id, trace_id=trace_id, spans=[root_span, *spans])


def collect_traces(root, case_ids):
    benchmark = root / 'benchmark.sqlite3'
    metadata = json.loads(read_rows(benchmark, 'SELECT payload FROM metadata WHERE id=1')[0][0])
    episodes = {case_id: json.loads(payload) for case_id, payload in
                read_rows(benchmark, 'SELECT id, payload FROM episodes ORDER BY id')}
    cases = dict.fromkeys(case_ids or episodes)
    if not cases:
        raise ValueError('benchmark has no cases')
    for case_id in cases:
        if not re.fullmatch(r'[st][0-9]{2}', case_id) or not episodes.get(case_id, {}).get('score'):
            raise ValueError(f'expected a completed frozen purchase benchmark case: {case_id}')
    return [case_trace(root, case_id, episodes[case_id], metadata) for case_id in cases]


def encode_otlp(traces):
    try:
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
    except ImportError as error:
        raise ValueError('sending requires opentelemetry-proto (uv run --with opentelemetry-proto ...)') from error
    message = ExportTraceServiceRequest()
    resource = message.resource_spans.add()
    resource.resource.attributes.add(key='service.name').value.string_value = 'inspectbeforebuy-purchase-eval'
    resource.resource.attributes.add(key='deployment.environment.name').value.string_value = 'evaluation'
    scope = resource.scope_spans.add()
    scope.scope.name = 'inspectbeforebuy.purchase_benchmark'
    types = {bool: 'bool_value', int: 'int_value', str: 'string_value'}
    for trace in traces:
        for item in trace['spans']:
            span = scope.spans.add(name=item['name'], trace_id=bytes.fromhex(trace['trace_id']),
                                   span_id=bytes.fromhex(item['span_id']),
                                   parent_span_id=bytes.fromhex(item['parent_span_id']),
                                   start_time_unix_nano=item['start_ns'], end_time_unix_nano=item['end_ns'], kind=1)
            span.status.code = 2 if item['error'] else 1
            for key, value in item['attributes'].items():
                setattr(span.attributes.add(key=key).value, types[type(value)], value)
    return message.SerializeToString()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send_traces(traces):
    key = os.environ.get('TRACEROOT_API_KEY')
    if not key:
        raise ValueError('set TRACEROOT_API_KEY for the target project before sending')
    host = os.environ.get('TRACEROOT_HOST_URL', 'http://127.0.0.1:8000').rstrip('/')
    origin = urlsplit(host)
    local_http = origin.scheme == 'http' and origin.hostname in ('localhost', '127.0.0.1', '::1')
    if (not origin.hostname or origin.username or origin.password or origin.path or origin.query or origin.fragment
            or (origin.scheme != 'https' and not local_http)):
        raise ValueError('TRACEROOT_HOST_URL must be an HTTPS origin or a loopback HTTP origin')
    request = Request(f'{host}/api/v1/public/traces', data=encode_otlp(traces),
                      headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/x-protobuf'},
                      method='POST')
    with build_opener(NoRedirect).open(request, timeout=20):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True, help='Directory containing benchmark.sqlite3')
    parser.add_argument('--case', action='append', help='Frozen case ID. Repeat to select multiple cases.')
    parser.add_argument('--send', action='store_true', help='Send traces via OTLP (requires opentelemetry-proto)')
    args = parser.parse_args()
    try:
        traces = collect_traces(args.root, args.case)
        if args.send:
            send_traces(traces)
            print(json.dumps({'queued': len(traces), 'trace_ids': [trace['trace_id'] for trace in traces]}))
        else:
            print(json.dumps({'traces': traces}, indent=2))
    except HTTPError as error:
        print(f'TraceRoot rejected the HTTP request ({error.code})', file=sys.stderr)
        return 1
    except (OSError, ValueError, sqlite3.Error, URLError) as error:
        print(f'Trace export failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
