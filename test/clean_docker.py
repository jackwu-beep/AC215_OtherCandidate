import argparse
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = {f'inspectbeforebuy_{service}.main:app': service for service in ('api', 'rag', 'vision')}


def image_service(image):
    command = image['Config']['Cmd'] or []
    if len(command) >= 2 and command[0] == 'uvicorn':
        return MODULES.get(command[1])
    if command[:3] == ['streamlit', 'run', 'src/inspectbeforebuy_app/main.py']:
        return 'app'
    return None


def cleanup_plan(images, containers, project):
    candidates = {image['Id']: image_service(image) for image in images
                  if not image['RepoTags'] and image_service(image)}
    removable = set()
    for container in containers:
        labels = container['Config']['Labels'] or {}
        if (container['Image'] in candidates
                and labels.get('com.docker.compose.project') == project
                and labels.get('com.docker.compose.service') == candidates[container['Image']]
                and container['State']['Status'] in {'created', 'exited'}):
            removable.add(container['Id'])
    protected = {container['Image'] for container in containers if container['Id'] not in removable}
    image_ids = set(candidates) - protected
    return {'containers': sorted(container['Id'] for container in containers
                                 if container['Id'] in removable and container['Image'] in image_ids),
            'images': sorted(image_ids)}


def docker(*args):
    result = subprocess.run(['docker', *args], cwd=ROOT, capture_output=True,
                            text=True, timeout=120, check=True)
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description='Remove obsolete InspectBeforeBuy images; preserve all volumes and other projects')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    try:
        project = json.loads(docker('compose', 'config', '--format', 'json'))['name']
        image_ids = docker('image', 'ls', '--filter', 'dangling=true', '--quiet', '--no-trunc').split()
        images = json.loads(docker('image', 'inspect', *image_ids)) if image_ids else []
        container_ids = docker('container', 'ls', '--all', '--quiet', '--no-trunc').split()
        containers = json.loads(docker('container', 'inspect', *container_ids)) if container_ids else []
        plan = cleanup_plan(images, containers, project)
        print(json.dumps({'project': project, 'apply': args.apply, **plan}, indent=2), flush=True)
        if not args.apply:
            print('Read-only plan. To execute: python3 -m test.clean_docker --apply')
            return 0
        for container_id in plan['containers']:
            print(docker('container', 'rm', container_id), end='', flush=True)
        for image_id in plan['images']:
            print(docker('image', 'rm', image_id), end='', flush=True)
        print('Cleanup complete. All volumes and other projects were preserved.', flush=True)
        return 0
    except subprocess.CalledProcessError as error:
        print(error.stderr.strip())
        return 1
    except (OSError, subprocess.TimeoutExpired) as error:
        print(str(error))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
