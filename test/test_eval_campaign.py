"""Offline evaluation campaign helpers: toolchain drift handling, report assembly and trace packaging."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts import eval_campaign_report as report_module
from scripts import eval_campaign_traces as traces_module
from scripts import evaluate_campaign as campaign
from test.test_traceroot_monitor import spans_of

FROZEN = {'python': '3.11.14', 'sqlite': '3.50.4', 'packages': {'fastapi': '0.143.0', 'pillow': '12.3.0'},
          'tesseract': 'tesseract 5.5.1', 'tesseract_sha256': 'a' * 64}


def score(passed, failure=None):
    return {'passed': passed, 'primary_failure': failure, 'false_recommendation': False, 'prediction': 'UNSUITABLE',
            'gold_verdict': 'UNSUITABLE', 'judgment_correct': True, 'elapsed_seconds': 1.5, 'virtual_wait_ticks': 2,
            'issues': [{'kind': 'late_question', 'stage': 'reply', 'trace_call_ids': ['c1']}] if failure else []}


class ToolchainDriftTests(unittest.TestCase):
    def test_binary_hash_is_ignored_but_versions_are_compared(self):
        same = {**FROZEN, 'tesseract_sha256': 'b' * 64}
        self.assertEqual(campaign.toolchain_drift(FROZEN, same), {})
        drifted = {**FROZEN, 'python': '3.11.16', 'tesseract': 'tesseract 5.5.5', 'packages': {'fastapi': '0.143.0', 'pillow': '12.4.0'}}
        self.assertEqual(campaign.toolchain_drift(FROZEN, drifted), {
            'packages.pillow': {'frozen': '12.3.0', 'actual': '12.4.0'},
            'python': {'frozen': '3.11.14', 'actual': '3.11.16'},
            'tesseract': {'frozen': 'tesseract 5.5.1', 'actual': 'tesseract 5.5.5'}})

    def test_episode_specs_refuses_drift_unless_allowed_and_labels_it(self):
        lock = {'tools': FROZEN, 'image_files': {}, 'runner_files': {}}
        drifted = {**FROZEN, 'tesseract': 'tesseract 5.5.5'}
        with patch.object(campaign.benchmark, 'tools', return_value=drifted), \
             patch.object(campaign.benchmark, 'load_suite', return_value=(lock, [], {})):
            with self.assertRaisesRegex(ValueError, 'tesseract 5.5.1→tesseract 5.5.5.*allow-toolchain-drift'):
                campaign.episode_specs()
            tools, suites, drift = campaign.episode_specs(allow_drift=True)
        self.assertEqual(tools, drifted)
        self.assertEqual(sorted(suites), ['purchase', 'semantic'])
        self.assertEqual(drift, {'purchase.tesseract': {'frozen': 'tesseract 5.5.1', 'actual': 'tesseract 5.5.5'},
                                 'semantic.tesseract': {'frozen': 'tesseract 5.5.1', 'actual': 'tesseract 5.5.5'}})
        with patch.object(campaign.benchmark, 'tools', return_value={**FROZEN, 'tesseract_sha256': 'c' * 64}), \
             patch.object(campaign.benchmark, 'load_suite', return_value=(lock, [], {})):
            self.assertEqual(campaign.episode_specs()[2], {})


class TracePackagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        folder = self.root / 'purchase' / 'cases' / 's03'
        folder.mkdir(parents=True)
        with sqlite3.connect(folder / 'tracking.sqlite3') as db:
            db.execute('CREATE TABLE agent_audit(id TEXT, run_id TEXT, tool TEXT, status TEXT, payload TEXT)')
            rows = [('c1', 'run-1', 'model.plan', 'SUCCEEDED', '2026-11-30T10:00:00+00:00', '2026-11-30T10:00:01+00:00'),
                    ('c2', 'run-1', 'read_source', 'FAILED', '2026-11-30T10:00:01+00:00', '2026-11-30T10:00:02+00:00'),
                    ('c3', 'run-1', 'weird tool name!', 'SUCCEEDED', '2026-11-30T10:00:02+00:00', None),
                    ('c4', 'other-run', 'model.plan', 'SUCCEEDED', '2026-11-30T10:00:03+00:00', None)]
            for call, run, tool, status, at, finished in rows:
                db.execute('INSERT INTO agent_audit VALUES(?,?,?,?,?)', (call, run, tool, status,
                    json.dumps({'at': at, 'finished_at': finished, 'messages': [{'content': 'PRIVATE PROMPT TEXT'}]})))
        (self.root / 'purchase' / 'cases' / 's04').mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def episodes(self):
        return [('purchase', {'id': 's03', 'split': 'dev', 'runtime': {'case_id': 'run-1'}, 'score': score(False, 'action_selection')}),
                ('purchase', {'id': 's04', 'split': 'dev', 'runtime': {'case_id': 'run-2'}, 'score': score(True)})]

    def test_packet_is_decodable_redacted_and_reports_missing_audits(self):
        packet, index = traces_module.build_packet('run-id', 'f' * 40, self.root, self.episodes())
        self.assertEqual([(i['case'], i['state']) for i in index], [('s03', 'packaged'), ('s04', 'audit_missing')])
        resource, scope, spans = spans_of(packet)
        self.assertEqual(resource['service.name'], 'inspectbeforebuy-eval')
        self.assertEqual(scope, 'inspectbeforebuy.evaluation')
        root, *children = spans
        self.assertEqual((root['name'], root['status']), ('inspectbeforebuy.eval.purchase.s03', 2))
        self.assertEqual(root['attributes']['ibb.eval.primary_failure'], 'action_selection')
        self.assertEqual(root['attributes']['ibb.eval.issue_kinds'], 'late_question')
        self.assertEqual([c['name'] for c in children], ['model.plan', 'read_source', 'unknown'])
        self.assertEqual([c['status'] for c in children], [1, 2, 1])
        self.assertEqual(children[0]['attributes']['openinference.span.kind'], 'LLM')
        self.assertEqual(root['start'], min(c['start'] for c in children))
        self.assertEqual(root['end'], max(c['end'] for c in children))
        self.assertNotIn(b'PRIVATE PROMPT TEXT', packet)
        self.assertEqual(traces_module.build_packet('run-id', 'f' * 40, self.root, [])[0], b'')

    def test_unreadable_audit_is_reported_not_raised(self):
        (self.root / 'purchase' / 'cases' / 's04' / 'tracking.sqlite3').write_bytes(b'not a database')
        _, index = traces_module.build_packet('run-id', 'f' * 40, self.root, self.episodes())
        self.assertEqual(index[1]['state'], 'audit_unreadable')

    def test_skipped_cases_do_not_fail_the_upload_status(self):
        plan = {'run_id': 'run-id', 'source': {'git_head': 'f' * 40}}
        exporter = campaign.TraceExport(self.root, plan, 'all', upload=True)
        exporter.key = 'tr-key'
        sent = []
        with patch.object(campaign, 'send', side_effect=lambda key, packet: sent.append(len(packet))), exporter:
            status = exporter.finish(self.episodes())
        self.assertEqual((status['state'], status['skipped'], len(sent)), ('accepted', 1, 1))
        self.assertEqual([(i['case'], i['upload']) for i in status['traces']], [('s03', 'accepted'), ('s04', 'audit_missing')])
        self.assertTrue((self.root / 'traceroot.otlp.pb').is_file())
        import shutil
        shutil.rmtree(self.root / 'trace-receipts')  # a matching receipt would legitimately skip the resend
        failing = campaign.TraceExport(self.root, plan, 'all', upload=True)
        failing.key = 'tr-key'
        with patch.object(campaign, 'send', side_effect=OSError('network')), failing:
            self.assertEqual(failing.finish(self.episodes())['state'], 'upload_failed')


class ReportTests(unittest.TestCase):
    def test_markdown_labels_toolchain_drift_and_skipped_traces(self):
        report = {'run_id': 'run-id', 'started_at_utc': '2026-11-30T00:00:00+00:00', 'profile': 'smoke', 'workers': 2,
                  'source': {'git_head': 'f' * 40, 'dirty': False, 'source_sha256': 'e' * 64}, 'offline_complete': True,
                  'dispatch_wall_seconds': 3.0, 'replay': {'origin': 'hand_authored_contract_fixture'},
                  'toolchain_drift': {'purchase.tesseract': {'frozen': 'tesseract 5.5.1', 'actual': 'tesseract 5.5.5'}},
                  'episodes': {}, 'semantic_pairs': None, 'goal_policy': None, 'autonomy': None, 'fault_modules': {},
                  'formal': {'dataset': {'development': 1, 'test': 2, 'edge': 3}, 'formal_ready': False, 'blockers': ['ledger missing']},
                  'trace_export': {'state': 'accepted', 'environment': 'inspectbeforebuy-eval',
                                   'traces': [{'state': 'packaged'}, {'state': 'audit_missing'}]}}
        text = report_module.markdown(report)
        self.assertIn('does not reproduce the frozen baseline', text)
        self.assertIn('purchase.tesseract `tesseract 5.5.1` → `tesseract 5.5.5`', text)
        self.assertIn('1 packaged case traces (1 without a readable audit database, not uploaded)', text)
        self.assertNotIn('does not reproduce', report_module.markdown({**report, 'toolchain_drift': {}}))


if __name__ == '__main__':
    unittest.main()
