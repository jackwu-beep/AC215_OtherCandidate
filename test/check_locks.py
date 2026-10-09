"""Check all four projects without modifying their lockfiles."""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys

from test.uv_version import matches_pin

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ("api", "rag", "vision", "app")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    uv = shutil.which("uv")
    if not uv:
        print("uv is missing. Install the version in .uv-version.", file=sys.stderr)
        return 1
    if not matches_pin(uv):
        return 1
    failed = False
    for service in SERVICES:
        command = [uv, "lock", "--check", "--directory", str(ROOT / "services" / service)]
        if args.offline:
            command.append("--offline")
        result = subprocess.run(command, check=False)
        print(f"{service}: {'PASS' if result.returncode == 0 else 'FAIL'}", flush=True)
        failed |= result.returncode != 0
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
