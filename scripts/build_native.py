"""Build all four services for the host's native Linux container architecture."""

import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
ARCHITECTURES = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64", "AMD64": "amd64", "amd64": "amd64"}
SERVICES = ("api", "rag", "vision", "app")


def main() -> int:
    docker = shutil.which("docker")
    if not docker:
        print("Docker is required for native image validation.", file=sys.stderr)
        return 1
    host_arch = ARCHITECTURES.get(platform.machine())
    if not host_arch:
        print(f"Unsupported host architecture: {platform.machine()}", file=sys.stderr)
        return 1
    result = subprocess.run([docker, "info", "--format", "{{json .}}"], capture_output=True, text=True, check=False)
    if result.returncode:
        print("Docker daemon is unavailable.", file=sys.stderr)
        return 1
    info = json.loads(result.stdout)
    daemon_arch = ARCHITECTURES.get(info.get("Architecture"))
    if info.get("OSType") != "linux" or daemon_arch != host_arch:
        print(f"Native validation needs a linux/{host_arch} Docker server; observed {info.get('OSType')}/{daemon_arch}.", file=sys.stderr)
        return 1
    output_dir = ROOT / "test" / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    override = output_dir / "native-build.override.yaml"
    override.write_text("services:\n" + "".join(f"  {s}:\n    platform: linux/{host_arch}\n" for s in (*SERVICES, "qdrant")))
    command = [docker, "compose", "-f", "compose.yaml", "-f", str(override), "--progress", "plain", "build"]
    print(f"Building for native linux/{host_arch}, one service at a time to limit export disk usage.", flush=True)
    built = []
    failed_service = None
    try:
        with (output_dir / "native-build.log").open("w") as log:
            for service in SERVICES:
                message = f"Building {service}\n"
                print(message, end="", flush=True)
                log.write(message)
                proc = subprocess.Popen([*command, service], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                assert proc.stdout is not None
                for line in proc.stdout:
                    sys.stdout.write(line)
                    log.write(line)
                code = proc.wait()
                if code:
                    failed_service = service
                    break
                built.append(service)
        report = {"host_os": platform.system(), "host_architecture": platform.machine(), "container_platform": f"linux/{host_arch}", "returncode": code, "status": "passed" if code == 0 else "failed", "built_services": built, "failed_service": failed_service}
        (output_dir / "native-build.json").write_text(json.dumps(report, indent=2) + "\n")
        return code
    finally:
        override.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
