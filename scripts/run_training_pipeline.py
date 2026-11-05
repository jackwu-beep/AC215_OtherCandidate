import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def pipeline(run_id, *, apply=False, python=sys.executable):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', run_id):
        raise ValueError('invalid_training_run_id')
    commands = [[python, 'scripts/vision.py', stage, *([] if stage == 'prepare' else ['--run-id', run_id])]
        for stage in ('prepare', 'train', 'evaluate')]
    if not apply:
        return {'applied': False, 'commands': commands, 'activation': 'separate_explicit_step', 'model_requests': 0}
    output = ROOT / 'test/output/training-pipeline' / run_id
    output.mkdir(parents=True, exist_ok=False)
    receipt = {'run_id': run_id, 'started_at': datetime.now(timezone.utc).isoformat(), 'status': 'STARTED', 'steps': [],
        'scope': 'local CPU training and held-out evaluation; not a Vertex pipeline execution', 'model_requests': 0}
    def save():
        (output / 'run.json').write_text(json.dumps(receipt, indent=2))
    save()
    try:
        for command in commands:
            stage = command[2]
            with (output / (stage + '.log')).open('w') as log:
                subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=True)
            receipt['steps'].append({'stage': stage, 'status': 'SUCCEEDED'})
            save()
        directory = ROOT / 'artifacts/vision' / run_id
        training = json.loads((directory / 'training.json').read_text())
        evaluation = json.loads((directory / 'evaluation.json').read_text())
        if training['test_used_in_training_or_selection'] or not training['head_changed'] or not training['backbone_unchanged']:
            raise ValueError('training_provenance_gate_failed')
        if evaluation['test']['macro_f1'] <= evaluation['majority_baseline']['macro_f1']:
            raise ValueError('held_out_model_did_not_exceed_majority_baseline')
        receipt.update(status='SUCCEEDED', evaluation=evaluation,
            artifacts={p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.iterdir() if p.is_file()},
            activation='not_activated', finished_at=datetime.now(timezone.utc).isoformat())
        save()
        return receipt
    except Exception as error:
        receipt.update(status='FAILED', error_type=type(error).__name__)
        save()
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    print(json.dumps(pipeline(args.run_id, apply=args.apply), indent=2))
