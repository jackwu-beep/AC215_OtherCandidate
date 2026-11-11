"""Show/apply scoped Vertex IAM setup; never reads or transports secret values."""
import argparse
import json
from pathlib import Path
import shlex
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def commands(config):
    project = config['project']
    bucket = config['prefix'].split('/')[2]
    object_prefix = '/'.join(config['prefix'].split('/')[3:]) + '/'
    condition = (f"expression=resource.name.startsWith('projects/_/buckets/{bucket}/objects/{object_prefix}'),"
                 'title=ibb-ms3-only')
    result = []
    for field in ('pipeline_account', 'training_account'):
        member = 'serviceAccount:' + config[field]
        for role in ('roles/aiplatform.user', 'roles/logging.logWriter'):
            # Only the orchestrator creates jobs. Training gets no job-creation role.
            if field == 'training_account' and role == 'roles/aiplatform.user':
                continue
            result.append(['gcloud', 'projects', 'add-iam-policy-binding', project,
                           '--member', member, '--role', role, '--condition=None'])
        result.append(['gcloud', 'storage', 'buckets', 'add-iam-policy-binding', 'gs://' + bucket,
                       '--member', member, '--role=roles/storage.objectUser', '--condition', condition])
        result.append(['gcloud', 'storage', 'buckets', 'add-iam-policy-binding', 'gs://' + bucket,
                       '--member', member, '--role=roles/storage.legacyBucketReader', '--condition=None'])
        result.append(['gcloud', 'artifacts', 'repositories', 'add-iam-policy-binding', config['repository'],
                       '--project', project, '--location', config['region'], '--member', member,
                       '--role=roles/artifactregistry.reader'])
    result.append(['gcloud', 'iam', 'service-accounts', 'add-iam-policy-binding', config['training_account'],
                   '--project', project, '--member=serviceAccount:' + config['pipeline_account'],
                   '--role=roles/iam.serviceAccountUser'])
    result.append(['gcloud', 'secrets', 'add-iam-policy-binding', config['wandb_secret'].split('/')[3],
                   '--project', project, '--member=serviceAccount:' + config['training_account'],
                   '--role=roles/secretmanager.secretAccessor'])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    config = json.loads((ROOT / 'config/vertex.json').read_text())
    for command in commands(config):
        print(shlex.join(command), flush=True)
        if args.apply:
            subprocess.run(command + ['--quiet', '--format=none'], check=True)
