"""Run current checkout tests in a locked CI environment, without passing registry credentials."""
import argparse
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
FORWARDED = ('IBB_TEST_POSTGRES_URL', 'GITHUB_RUN_ID', 'GITHUB_SHA', 'GITHUB_ACTIONS', 'CI', 'IBB_CI_VISION_BUNDLE')


def command(image, arguments, *, browser=False, root=ROOT, environment=None):
    root = Path(root).resolve()
    environment = os.environ if environment is None else environment
    if not image.startswith('ibb-ci-') or not arguments:
        raise ValueError('a verified CI image and test command are required')
    result = ['docker', 'run', '--rm', '--network', 'host', '--user', f'{os.getuid()}:{os.getgid()}',
              '--volume', f'{root}:{root}', '--workdir', str(root),
              '--env', 'IBB_ENV_FILE=/dev/null', '--env', 'LLM_PROVIDER=offline',
              '--env', 'WANDB_MODE=disabled', '--env', 'PYTHONDONTWRITEBYTECODE=1',
              '--env', 'PYTHONPATH=' + ':'.join([str(root), *(str(root / 'services' / s / 'src')
                  for s in ('api', 'app', 'rag', 'vision'))])]
    for name in FORWARDED:
        if name in environment:
            result.extend(['--env', name + '=' + environment[name]])
    if browser:
        socket = Path('/var/run/docker.sock')
        result.extend(['--volume', f'{socket}:{socket}', '--group-add', str(socket.stat().st_gid),
                       '--shm-size', '1g'])
    return [*result, image, *arguments]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--browser', action='store_true')
    parser.add_argument('arguments', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    arguments = args.arguments[1:] if args.arguments[:1] == ['--'] else args.arguments
    return subprocess.run(command(args.image, arguments, browser=args.browser)).returncode


if __name__ == '__main__':
    raise SystemExit(main())
