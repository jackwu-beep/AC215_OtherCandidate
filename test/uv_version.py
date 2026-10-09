import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def matches_pin(executable: str) -> bool:
    expected = (ROOT / '.uv-version').read_text().strip()
    result = subprocess.run([executable, '--version'], capture_output=True, text=True, check=False)
    match = re.match(r'uv (\S+)', result.stdout)
    observed = match.group(1) if match else 'unknown'
    print(f'uv version: {observed}; expected {expected}')
    if result.returncode or observed != expected:
        print(f'Install uv {expected}, or use the pinned Docker images for container validation.')
        return False
    return True
