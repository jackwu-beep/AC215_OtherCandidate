"""Validate tracked scaffold assets, image pins, and Python metadata."""

import json
from pathlib import Path
import re
import subprocess
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def check_git_ignores() -> None:
    ignored = (
        '.env', '.env.local', 'services/api/.env', 'services/app/.env.local',
        'secrets/key.json', 'services/api/secrets/key.json', 'credentials.json',
        'service-account.json', 'service_account.json', 'private.pem', 'private.key',
        'data/raw/sample.json', 'data/processed/sample.json', 'data/downloads/sample.jpg',
        'data/cache/sample.json', 'data/vision/sample.jpg', 'data/corpus/raw/page.html',
        'test/output/report.json',
        'test/output/contracts-env/bin/python',
        'data/corpus/raw/apple_docs_v1/page.html',
        'data/corpus/raw/iphone_guidance_v2/credentials.json',
        'data/processed/iphone_guidance_v2/embeddings.npy',
        'data/runtime/attachments/sample.jpg',
    )
    allowed = ('.env.example', 'services/api/.env.example', 'data/manifests/example.json',
               'test/test_contracts.py', 'test/fixtures/golden_v1/before.json',
               'artifacts/vision/example_head.pt',
               'data/corpus/raw/iphone_guidance_v2/preowned.html',
               'data/corpus/raw/iphone_guidance_v2/ebay_phone_grading.pdf',
               'data/processed/iphone_guidance_v2/sections.jsonl',
               'data/processed/iphone_guidance_v2/chunks.jsonl')
    for path in ignored + allowed:
        result = subprocess.run(['git', 'check-ignore', '--no-index', '-q', path], cwd=ROOT, check=False)
        assert result.returncode == (0 if path in ignored else 1), f'Incorrect Git ignore rule: {path}'
    tracked = subprocess.run(['git', 'ls-files', '-z'], cwd=ROOT, capture_output=True, check=True).stdout
    result = subprocess.run(['git', 'check-ignore', '--no-index', '-z', '--stdin'],
                            cwd=ROOT, input=tracked, capture_output=True, check=False)
    assert result.returncode in (0, 1), 'Git ignore audit failed'
    assert not result.stdout, 'Already tracked ignored paths: ' + result.stdout.decode().replace('\0', ', ')
    print('Git ignores: secrets/raw data excluded; examples/fixtures allowed; tracked audit PASS')


def main() -> int:
    for service in ("api", "rag", "vision", "app"):
        directory = ROOT / "services" / service
        project = tomllib.loads((directory / "pyproject.toml").read_text())
        lock = tomllib.loads((directory / "uv.lock").read_text())
        assert project["project"]["requires-python"] == ">=3.11,<3.12"
        assert lock["requires-python"].replace(" ", "") in (">=3.11,<3.12", "==3.11.*")
        assert len(project["tool"]["uv"]["required-environments"]) == 4
        assert "@sha256:" in (directory / "Dockerfile").read_text()
        print(f"{service}: metadata, lock and pinned Dockerfile PASS")
    images = json.loads((ROOT / "config" / "images.lock.json").read_text())
    for image in images["images"]:
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", image["digest"])
        archs = {p["architecture"] for p in image["platforms"] if p["os"] == "linux"}
        assert {"arm64", "amd64"} <= archs
        assert "latest" not in image["tag"]
    print("Image manifests: ARM64 and AMD64 pins PASS")
    try:
        result = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=False)
    except FileNotFoundError:
        result = None
    if result and result.returncode == 0:
        tracked = result.stdout.decode().split("\0")
        unexpected = [p for p in tracked if p and (Path(p).name.startswith(".env") and Path(p).name != ".env.example" or p.startswith(("data/raw/", "data/vision/", "data/downloads/")))]
        assert not unexpected, f"Unexpected tracked secrets/raw data paths: {unexpected}"
        print("Tracked secrets/raw data paths: PASS (values were not inspected)")
        check_git_ignores()
    else:
        print("Git tracking check: pending until applied to the actual repository")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
