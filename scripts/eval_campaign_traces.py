"""Build a redacted OTLP packet from campaign case results and local audit steps."""
from hashlib import sha256
import re
import sqlite3

from inspectbeforebuy_api.traceroot_monitor import _attribute, _message, _span
from scripts.trace_purchase_eval import read_rows, unix_nanos

ENVIRONMENT = 'inspectbeforebuy-eval'
SAFE_LABEL = re.compile(r'[A-Za-z0-9_.:-]{1,90}')


def safe_label(value):
    return value if isinstance(value, str) and SAFE_LABEL.fullmatch(value) else 'unknown'


def build_packet(run_id, code_ref, root, episodes):
    spans = []
    index = []
    for lane, row in episodes:
        case_id = row['id']
        score, runtime = row['score'], row['runtime']
        trace_id = sha256(f'{run_id}/{lane}/{case_id}'.encode()).digest()[:16]
        parent_id = sha256(trace_id + b'root').digest()[:8]
        start, end, children = None, None, []
        path = root / lane / 'cases' / case_id / 'tracking.sqlite3'
        if path.is_file():
            try:
                calls = read_rows(path, '''SELECT id,tool,status,
                    json_extract(payload,'$.at'),json_extract(payload,'$.finished_at')
                    FROM agent_audit WHERE run_id=? ORDER BY rowid''', (runtime['case_id'],))
                for call_id, tool, status, at, finished in calls:
                    if not at:
                        continue
                    a = unix_nanos(at)
                    b = max(a, unix_nanos(finished or at))
                    start = a if start is None else min(a, start)
                    end = b if end is None else max(b, end)
                    children.append(_span(trace_id, sha256(call_id.encode()).digest()[:8], safe_label(tool),
                        a, b, {'openinference.span.kind': 'LLM' if tool.startswith('model.') else 'TOOL',
                               'ibb.tool.status': safe_label(status)}, failed=status == 'FAILED', parent=parent_id))
            except (sqlite3.Error, ValueError) as error:
                index.append({'lane': lane, 'case': case_id, 'state': 'audit_unreadable',
                              'error_type': type(error).__name__})
                continue
        if start is None:
            index.append({'lane': lane, 'case': case_id, 'state': 'audit_missing'})
            continue
        attributes = {
            'openinference.span.kind': 'AGENT',
            'traceroot.environment': ENVIRONMENT,
            'deployment.environment': ENVIRONMENT,
            'ibb.eval.run_id': run_id,
            'ibb.eval.lane': lane,
            'ibb.eval.case_id': case_id,
            'ibb.eval.split': safe_label(row['split']),
            'ibb.eval.status': 'passed' if score['passed'] else 'failed',
            'ibb.eval.primary_failure': safe_label(score['primary_failure'] or 'none'),
            'ibb.eval.issue_kinds': ','.join(sorted({safe_label(issue['kind']) for issue in score['issues']})),
            'ibb.eval.false_recommendation': int(score['false_recommendation']),
            'ibb.eval.provider_requests': 0,
            'traceroot.git.ref': code_ref,
        }
        spans.append(_span(trace_id, parent_id, f'inspectbeforebuy.eval.{lane}.{case_id}',
                           start, end, attributes, failed=not score['passed']))
        spans.extend(children)
        index.append({'lane': lane, 'case': case_id, 'trace_id': trace_id.hex(), 'state': 'packaged'})
    if not spans:
        return b'', index
    resource = (_attribute(1, 'service.name', 'inspectbeforebuy-eval')
                + _attribute(1, 'deployment.environment.name', ENVIRONMENT))
    scope = _message(1, _message(1, 'inspectbeforebuy.evaluation'))
    return _message(1, _message(1, resource) + _message(2, scope + b''.join(spans))), index
