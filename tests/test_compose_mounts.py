"""The laptop runs the published image and mounts our own files over it, one by one.

A file without a mount line in docker-compose.override.yml is installed by an update but never seen
by the container. A new module then stops Odysseus from starting, and a changed file does nothing.
"""

import os
import re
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
    "app.py", "setup.py", "HARNESS_VERSION", "companion", "config", "core", "integrations", "mcp_servers",
    "resources", "routes", "services", "src", "static", "scripts/diffusion_server.py", "scripts/hf_download.py",
    "scripts/index_documents.py", "scripts/mlx_image_server.py", "scripts/odysseus_api.py",
)
# These were used to build the image, so mounting a newer one changes nothing.
BUILDS_THE_IMAGE = (
    "Dockerfile", "docker/build-realesrgan-wheels.sh", "docker/chromium-emudhra.json", "docker/entrypoint.sh",
    "requirements-bootstrap.txt", "requirements-optional.txt", "requirements.txt", "scripts/check_ca_trust.py",
)
# Removed here but still in the image, and looked at: the old file does no harm there.
OLD_FILES_THAT_MAY_STAY = ()
# Git data moves from here to the folder next to it, which is impossible when this is a mount of its own.
NOT_PINNED = {"project_threads/threads"}


def _services(name):
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))["services"]


def _mounts(service):
    """The folders and files of this computer that a service gets: source, target and read-only or not."""
    found = []
    for volume in service.get("volumes", []):
        if isinstance(volume, dict):
            if volume["type"] == "bind":
                found.append((volume["source"], volume["target"], volume.get("read_only", False)))
            continue
        # The value after :- is what Docker takes when the setting is not there.
        parts = re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", volume).split(":")
        if parts[0].startswith((".", "/")):
            found.append((parts[0], parts[1], "ro" in ",".join(parts[2:]).split(",")))
    return [(source.removeprefix("./"), target, read_only) for source, target, read_only in found]


def _is_data(source):
    return source.split("/")[0] in ("data", "logs")


def _ours():
    return _services("docker-compose.override.yml")["odysseus"]


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)


def _lines(root, *args):
    result = _git(root, *args)
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.split("\0") if line]


def find_problems(root, commit, mounted, runs=RUNS_IN_CONTAINER, builds=BUILDS_THE_IMAGE, may_stay=OLD_FILES_THAT_MAY_STAY):
    """Compare the files here with those in the image, also files that git does not know yet."""

    def is_mounted(path):
        return any(path == source or path.startswith(f"{source}/") for source in mounted)

    def differs(paths, kind):
        return _lines(root, "diff", "-z", "--name-only", "--no-renames", f"--diff-filter={kind}", commit, "--", *paths)

    problems = []
    built = differs(builds, "ACDMRT")
    if built:
        problems.append(
            f"The image was built with another {', '.join(built)}. Mounting does not help: publish a new image, "
            "and change it in docker-compose.override.yml and in this test."
        )
    new = _lines(root, "ls-files", "-z", "--others", "--exclude-standard", "--", *runs)
    missing = sorted({path for path in [*differs(runs, "d"), *new] if not is_mounted(path)})
    if missing:
        lines = "\n".join(f"      - ./{path}:/app/{path}:ro" for path in missing)
        problems.append(f"Add these lines under volumes of odysseus in docker-compose.override.yml:\n{lines}")
    removed = [path for path in differs(runs, "D") if not is_mounted(path) and path not in may_stay]
    if removed:
        problems.append(
            f"These files are gone here but still in the image: {', '.join(removed)}. Mount the folder they were in, "
            "or add them to OLD_FILES_THAT_MAY_STAY in this test when the old file does no harm."
        )
    return problems


def test_the_commit_belongs_to_the_pinned_image():
    assert _ours()["image"] == IMAGE, "Change IMAGE and IMAGE_COMMIT in this test together with the image."


def test_every_file_that_differs_from_the_image_is_mounted():
    if _git(ROOT, "cat-file", "-e", f"{IMAGE_COMMIT}^{{commit}}").returncode:
        text = "the commit of the image is not in this copy of the repository"
        if os.environ.get("CI"):
            pytest.fail(text)
        pytest.skip(text)
    problems = find_problems(ROOT, IMAGE_COMMIT, [source for source, _, _ in _mounts(_ours())])
    assert not problems, "\n".join(problems)


def test_every_file_of_odysseus_is_mounted_in_its_own_place():
    for source, target, read_only in _mounts(_ours()):
        assert target == f"/app/{source}"
        if _is_data(source):
            continue
        assert (ROOT / source).exists(), f"{source} is mounted but does not exist"
        assert read_only, f"{source} is not mounted read-only"
        # Docker refuses to put a file over a folder and the other way around.
        in_image = _git(ROOT, "cat-file", "-t", f"{IMAGE_COMMIT}:{source}").stdout.strip()
        assert in_image in ("", "tree" if (ROOT / source).is_dir() else "blob"), f"{source} is another kind in the image"


@pytest.mark.parametrize("name", ["docker-compose.yml", "docker-compose.override.yml"])
def test_the_code_of_the_other_containers_is_there(name):
    for service, settings in _services(name).items():
        code = [mount for mount in _mounts(settings) if not _is_data(mount[0])]
        for source, _, read_only in code:
            assert (ROOT / source).exists(), f"{service} mounts {source}, which does not exist"
            assert read_only, f"{service} can change {source}"
        for part in settings.get("entrypoint", []):
            for source, target, _ in code:
                if part.startswith(f"{target}/"):
                    assert (ROOT / source / part.removeprefix(f"{target}/")).is_file(), f"{service} starts with {part}"


def test_the_commands_get_their_short_folder():
    """It is the threads folder under a second name, so a command gets nothing that it did not have."""
    from src.project_threads.box_server import SHORT

    services = _services("docker-compose.override.yml")
    for name in ("thread-commands", "thread-commands-online", "thread-commands-home"):
        places = {target: source for source, target, _ in _mounts(services[name])}
        assert places[SHORT] == places["/app/data/project_threads/threads"], name


def test_odysseus_cannot_replace_a_folder_that_docker_mounts():
    """It could put a link in that place and get what the link points to at its next start."""
    pytest.importorskip("fcntl")
    from scripts.odysseus_update import MOUNTED

    by_name = set()
    for name in ("docker-compose.yml", "docker-compose.override.yml"):
        for settings in _services(name).values():
            by_name |= {source.removeprefix("data/") for source, _, _ in _mounts(settings) if source.startswith("data/")}
    parents = {str(parent) for name in by_name for parent in Path(name).parents} - {"."}
    pinned = {target.removeprefix("/app/data/") for _, target, _ in _mounts(_ours()) if target.startswith("/app/data/")}
    assert by_name | parents == set(MOUNTED), "Name every folder that Docker mounts in MOUNTED of scripts/odysseus_update.py"
    assert pinned == set(MOUNTED) - NOT_PINNED


# The comparison itself, on a small repository


@pytest.fixture
def repository(tmp_path):
    def git(*args):
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
        result = _git(tmp_path, *identity, *args)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    git("init", "-q")
    for name in ("app.py", "requirements.txt", "src/a.py", "src/parts/one.py", "src/parts/two.py", "docs/read.md"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    git("add", "-A")
    git("commit", "-q", "-m", "image")
    commit = git("rev-parse", "HEAD")

    def problems(*mounted, **options):
        return find_problems(tmp_path, commit, mounted, ("app.py", "src"), ("requirements.txt",), **options)

    return tmp_path, git, problems


def test_the_comparison_finds_nothing_in_the_image_itself(repository):
    folder, _, problems = repository
    assert problems() == []
    (folder / "docs" / "read.md").write_text("other")
    assert problems() == []


@pytest.mark.parametrize("added", [False, True])
def test_the_comparison_sees_changed_and_new_files(repository, added):
    folder, git, problems = repository
    (folder / "app.py").write_text("other")
    (folder / "src" / "new file.py").write_text("new")
    if added:
        git("add", "-A")
        git("commit", "-q", "-m", "work")
    (found,) = problems()
    assert "- ./app.py:/app/app.py:ro" in found and "- ./src/new file.py:/app/src/new file.py:ro" in found
    assert problems("app.py", "src") == []


def test_the_comparison_sees_removed_and_renamed_files(repository):
    folder, git, problems = repository
    git("mv", "src/a.py", "src/b.py")
    git("rm", "-q", "src/parts/one.py")
    missing, removed = problems()
    assert "./src/b.py" in missing and "src/a.py, src/parts/one.py" in removed
    (removed,) = problems("src/b.py", "src/parts")
    assert "src/a.py" in removed and "one.py" not in removed
    assert problems("src/b.py", "src/parts", may_stay=("src/a.py",)) == []


def test_the_comparison_asks_for_a_new_image(repository):
    folder, _, problems = repository
    (folder / "requirements.txt").write_text("another-package")
    (found,) = problems("requirements.txt")
    assert "publish a new image" in found


def test_mounts_in_both_ways_of_writing():
    service = {"volumes": [
        "${DATA:-./data}/ssh:/app/data/ssh:z", "./app.py:/app/app.py:ro,z", "named:/data",
        {"type": "bind", "source": "./src", "target": "/app/src", "read_only": True},
        {"type": "volume", "source": "named", "target": "/other"},
    ]}  # fmt: skip
    assert _mounts(service) == [
        ("data/ssh", "/app/data/ssh", False), ("app.py", "/app/app.py", True), ("src", "/app/src", True),
    ]  # fmt: skip
