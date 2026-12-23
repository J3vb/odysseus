"""The laptop runs the published image and mounts our own files over it, one by one.

A file without a mount line in docker-compose.override.yml is installed by an update but never seen
by the container. A new module then stops Odysseus from starting, and a changed file does nothing.
"""

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
# Change these two together. The published tag is <version>-<commit>.
IMAGE = "ghcr.io/odysseus-dev/odysseus@sha256:5117c5e07e5976095ce213e601277ff372e0387a67de34c5fd59a3de723e6113"
IMAGE_COMMIT = "9d0d3720f4ca181d87bef94da826d730acc6d483"  # 1.0.3-9d0d372
# What the container runs. Scripts of Odysseus Companion run on Windows and in WSL, tests and docs nowhere.
RUNS_IN_CONTAINER = (
    "app.py", "setup.py", "requirements.txt", "HARNESS_VERSION", "companion", "config", "core", "integrations",
    "mcp_servers", "resources", "routes", "services", "src", "static",
)


def _service():
    return yaml.safe_load((ROOT / "docker-compose.override.yml").read_text(encoding="utf-8"))["services"]["odysseus"]


def _mounts():
    return [volume.split(":")[:2] for volume in _service()["volumes"]]


def _git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)


def test_the_commit_belongs_to_the_pinned_image():
    assert _service()["image"] == IMAGE, "Change IMAGE and IMAGE_COMMIT in this test together with the image."


def test_every_mount_puts_an_existing_file_in_its_own_place():
    for source, target in _mounts():
        assert (ROOT / source).exists(), f"{source} is mounted but does not exist"
        assert target == f"/app/{source.removeprefix('./')}"


def test_every_file_that_differs_from_the_image_is_mounted():
    if _git("cat-file", "-e", f"{IMAGE_COMMIT}^{{commit}}").returncode:
        pytest.skip("the commit of the image is not in this copy of the repository")
    changed = _git("diff", "--name-only", "--no-renames", "--diff-filter=d", IMAGE_COMMIT, "--", *RUNS_IN_CONTAINER)
    assert changed.returncode == 0, changed.stderr
    mounted = [source.removeprefix("./") for source, _ in _mounts()]
    missing = [path for path in changed.stdout.splitlines()
               if not any(path == source or path.startswith(f"{source}/") for source in mounted)]
    lines = "\n".join(f"      - ./{path}:/app/{path}:ro" for path in missing)
    assert not missing, f"Add these lines under volumes of odysseus in docker-compose.override.yml:\n{lines}"
