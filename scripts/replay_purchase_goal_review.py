import argparse
import copy
import hashlib
import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT / 'services/app/src'), str(ROOT)]

from inspectbeforebuy_api.llm import Completion
from inspectbeforebuy_api.staging import StagingModel
from scripts import check_purchase_goal_review_live as acceptance
from scripts.check_investigator_live import write


class CapturedModel:
    settings = StagingModel.settings

    def __init__(self, receipt):
        self.output, self.used = copy.deepcopy(receipt['output']), 0

    def complete(self, packet):
        if self.used:
            raise ValueError('captured_response_already_consumed')
        self.used += 1
        return Completion(self.output['data'], self.output['provider'], self.output['model'], self.output['usage'],
            self.output['request_id'], {'origin': 'stored_response', 'dispatched': False})


def run(source, folder):
    if folder.exists():
        raise ValueError('replay_output_must_be_new')
    original = json.loads((source / 'report.json').read_text())
    requests = original['trace']['requests']
    models = [CapturedModel(next(r for r in requests if r['config']['role'] == role and r['status'] == 'SUCCEEDED'))
        for role in ('planner', 'reviewer')]
    manifest = {'origin': 'captured_native_response_replay', 'fresh_model_acceptance': False,
        'additional_provider_requests': 0, 'original_provider_requests': original['provider_requests'],
        'original_report_sha256': hashlib.sha256((source / 'report.json').read_bytes()).hexdigest(),
        'source_sha256': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in
            [Path(__file__), ROOT / 'services/api/src/inspectbeforebuy_api/investigation_reconciliation.py']}}
    acceptance.preflight(folder, fixture=True)
    frozen = json.loads((folder / 'freeze.json').read_text())
    if frozen['world'] != json.loads((source / 'freeze.json').read_text())['world']:
        raise ValueError('replay_world_changed')
    manifest['same_frozen_world'] = True
    write(folder / 'replay-manifest.json', manifest)
    write(folder / 'official-source.json', json.loads((source / 'official-source.json').read_text()))
    with patch.object(acceptance, 'StagingModel', side_effect=models):
        status = acceptance.run(folder, fixture=True)
    if any(model.used != 1 for model in models):
        raise ValueError('both_captured_responses_must_be_consumed_once')
    report = json.loads((folder / 'report.json').read_text())
    report.update(manifest)
    write(folder / 'report.json', report)
    print(json.dumps({'passed': report['passed'], 'origin': manifest['origin'], 'additional_provider_requests': 0,
        'original_reviewer_decision': models[1].output['data']['decision'], 'fresh_model_acceptance': False}))
    return status


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    raise SystemExit(run(args.source, args.root))
