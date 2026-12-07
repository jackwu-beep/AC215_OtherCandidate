"""Capture a real 1 -> 3 -> 1 Vision scaling demonstration after cost approval."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.k8s_render import load_config


def demonstrate(config, output, *, approved=False, run=subprocess.run):
    if not approved:
        raise ValueError('scaling creates additional billable Pod capacity; explicit approval required')
    output = Path(output)
    if output.exists():
        raise ValueError('existing scaling evidence is preserved')
    output.mkdir(parents=True)
    context = f'gke_{config["project"]}_{config["region"]}_{config["cluster"]}'
    prefix = ['kubectl', '--context', context, '--namespace', config['namespace']]
    def invoke(arguments, **options):
        return run([*prefix, *arguments], text=True, check=True, **options)
    def snapshot(name):
        deployment = json.loads(invoke(['get', 'deployment', 'vision', '-o', 'json'], capture_output=True).stdout)
        pods = json.loads(invoke(['get', 'pods', '-l', 'app=vision', '-o', 'json'], capture_output=True).stdout)
        report = {'at': datetime.now(timezone.utc).isoformat(), 'deployment': deployment, 'pods': pods}
        (output / (name + '.json')).write_text(json.dumps(report, indent=2) + '\n')
        return report
    commands = []
    report = {'successful': False, 'project': config['project'], 'namespace': config['namespace'], 'steps': [],
              'model_requests': 0, 'throughput_benchmarked': False}
    original, changed = None, False
    try:
        before = snapshot('before')
        original = before['deployment']['spec']['replicas']
        if original != 1:
            raise ValueError('the course demonstration requires an initial single Vision replica')
        for replicas in (3, 1):
            arguments = ['scale', 'deployment/vision', '--replicas=' + str(replicas)]
            commands.append([*prefix, *arguments])
            changed = True
            invoke(arguments)
            invoke(['rollout', 'status', 'deployment/vision', '--timeout=600s'])
            current = snapshot('replicas-' + str(replicas))
            if current['deployment'].get('status', {}).get('readyReplicas', 0) != replicas:
                raise ValueError('desired replicas did not become ready')
            report['steps'].append({'replicas': replicas, 'ready': replicas})
        report['successful'] = True
    except Exception as error:
        report['error_type'] = type(error).__name__
    finally:
        if changed and original is not None:
            try:
                invoke(['scale', 'deployment/vision', '--replicas=' + str(original)])
                invoke(['rollout', 'status', 'deployment/vision', '--timeout=600s'])
                report['original_replica_count_restored'] = True
            except Exception:
                report['original_replica_count_restored'] = False
                report['successful'] = False
        report['commands'] = commands
        (output / 'scaling.json').write_text(json.dumps(report, indent=2) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--approve-resource-costs', action='store_true')
    args = parser.parse_args()
    report = demonstrate(load_config(args.config), args.output, approved=args.approve_resource_costs)
    print(json.dumps(report, indent=2))
    return 0 if report['successful'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
