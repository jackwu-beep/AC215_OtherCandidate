"""Print environment facts without reading or displaying secret values."""

import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from test.uv_version import matches_pin

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    print(f"OS: {platform.system()} {platform.release()}")
    print(f"Host architecture: {platform.machine()}")
    print(f"Python: {platform.python_version()}")
    print(f"Repository: {ROOT}")
    print(f"Expected uv: {(ROOT / '.uv-version').read_text().strip()}")
    print(f"Local .env exists: {(ROOT / '.env').is_file()}")
    failed = False
    for name, args in (("git", ["--version"]), ("uv", ["--version"]), ("docker", ["compose", "version"])):
        executable = shutil.which(name)
        if not executable:
            print(f"{name}: MISSING")
            failed = True
            continue
        result = subprocess.run([executable, *args], capture_output=True, text=True, check=False)
        print(f"{name}: {(result.stdout or result.stderr).strip()}")
        failed |= result.returncode != 0
        if name == 'uv':
            failed |= not matches_pin(executable)
    docker = shutil.which("docker")
    if docker:
        result = subprocess.run([docker, "info", "--format", "{{json .}}"], capture_output=True, text=True, check=False)
        if result.returncode:
            detail = result.stderr.lower()
            if 'operation not permitted' in detail or 'permission denied' in detail:
                print('Docker daemon: access denied by this session; startup state cannot be determined.')
            else:
                print("Docker daemon: unavailable; start Docker Desktop / Docker Engine.")
            failed = True
        else:
            data = json.loads(result.stdout)
            print(f"Docker server: {data.get('OSType')}/{data.get('Architecture')}")
            print(f"Docker memory MiB: {int(data.get('MemTotal', 0)) // (1024 * 1024)}")
            check = subprocess.run([docker, "compose", "config", "--quiet"], cwd=ROOT, check=False)
            failed |= check.returncode != 0
    for service in ("api", "rag", "vision", "app"):
        service_dir = ROOT / "services" / service
        missing = [name for name in ("pyproject.toml", "uv.lock", "Dockerfile") if not (service_dir / name).is_file()]
        print(f"{service}: {'missing ' + ', '.join(missing) if missing else 'files present'}")
        failed |= bool(missing)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
