"""Updates of Odysseus: the updater in WSL, Odysseus Companion and the route."""

import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from core.middleware import INTERNAL_TOOL_HEADER
from routes.odysseus_update_routes import (
    IDLE_LOOKS_NEEDED,
    UNANSWERED_AFTER_SECONDS,
    OdysseusUpdates,
    count_threads,
    setup_odysseus_update_routes,
)
from scripts import companion_updates

if sys.platform != "win32":
    from scripts import odysseus_update

# The updater

FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE/calls"
case "$1 $2" in
"compose ps") echo container;;
"compose config") if [ "$3" = --services ]; then cat "$FAKE/services"; else echo image; fi;;
"compose exec") grep -q broken server.txt && exit 1;;
"compose up") echo "written by $(cat server.txt)" >> data/chats.txt;;
"inspect --format") case "$3" in *Restart*) echo 3;; *Running*) echo true;; *) echo false;; esac;;
"run --rm")
  for last; do :; done
  case "$*" in
  *" backup "*) cp data/chats.txt "$BACKUPS/$last";;
  *" restore "*) cp "$BACKUPS/$last" data/chats.txt;;
  esac;;
esac
exit 0
"""


def git(folder, *arguments):
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
    result = subprocess.run(
        ["git", *identity, *arguments], cwd=folder, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


@pytest.fixture
def world(tmp_path, monkeypatch):
    if sys.platform == "win32" or not shutil.which("git"):
        pytest.skip("the updater runs on Linux with git")
    source, live, fake = tmp_path / "source", tmp_path / "live", tmp_path / "bin"
    for folder in (source, fake):
        folder.mkdir()
    (fake / "docker").write_text(FAKE_DOCKER)
    (fake / "docker").chmod(0o755)
    (fake / "services").write_text("odysseus\n")
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE", str(fake))
    monkeypatch.setenv("BACKUPS", str(tmp_path / "live-backups"))
    monkeypatch.setattr(odysseus_update, "FREE_SPACE_NEEDED", 0)
    git(source, "init", "-q", "-b", "custom")
    (source / ".gitignore").write_text("data/\n")

    class World:
        path = live
        calls = fake / "calls"

        def release(self, content, number=None):
            if number:
                git(source, "checkout", "-q", "-b", f"work{number}")
            (source / "server.txt").write_text(content)
            git(source, "add", "-A")
            git(source, "commit", "-q", "-m", f"feat(page): {content}")
            if number:
                git(source, "checkout", "-q", "custom")
                subject = f"Merge pull request #{number} from someone/work{number}"
                body = f"feat(page): {content}"
                git(source, "merge", "-q", "--no-ff", f"work{number}", "-m", subject, "-m", body)

        def updater(self):
            return odysseus_update.Updater(live, str(source), health_seconds=0, pause=0)

        def do(self, action):
            getattr(self.updater(), action)()
            return self.updater().state

        def running(self):
            return (live / "server.txt").read_text()

        def chats(self):
            return (live / "data" / "chats.txt").read_text()

    world = World()
    world.release("one")
    git(tmp_path, "clone", "-q", "-b", "custom", str(source), "live")
    (live / "data").mkdir()
    (live / "data" / "chats.txt").write_text("hello\n")
    return world


@pytest.mark.parametrize(
    "subject, body, expected",
    [
        ("Merge pull request #7 from a/b", "feat(chat): show it\n\nmore", ("Show it", 7)),
        ("fix: repair it (#8)", "", ("Repair it", 8)),
        ("Plain words", "", ("Plain words", None)),
    ],
)
def test_changes_use_the_words_of_the_pull_request(subject, body, expected):
    change = odysseus_update.title_and_number(subject, body)
    assert (change["title"], change["number"]) == expected


def test_check_and_install(world):
    assert world.do("check")["available"] is None
    world.release("two", 11)
    state = world.do("check")
    assert state["available"]["changes"] == [{"title": "Two", "number": 11}]
    assert world.running() == "one"

    state = world.do("install")
    assert state["run"]["status"] == "done"
    assert state["available"] is None
    assert world.running() == "two"
    assert world.chats() == "hello\nwritten by two\n"
    calls = world.calls.read_text()
    assert calls.index("pause container") < calls.index("run --rm") < calls.index("unpause")
    assert "--force-recreate" in calls and "restart" not in calls


def test_backup_works_while_companion_keeps_writing(tmp_path):
    if sys.platform != "linux":
        pytest.skip("runs the commands of the Linux container")
    data, backups = tmp_path / "data", tmp_path / "backups"
    for folder in (data / "chats", data / "local", backups):
        folder.mkdir(parents=True)
    for number in range(300):
        (data / "chats" / str(number)).write_bytes(b"x" * 100_000)
    (data / ".hidden").write_text("kept")
    (data / "local" / "tool").write_text("not kept")
    stop = threading.Event()

    def companion():
        while not stop.is_set():
            (data / "laptop-meter.json.tmp").write_text("{}")
            os.replace(data / "laptop-meter.json.tmp", data / "laptop-meter.json")

    def run(script, name):
        for path, real in (("/data", data), ("/backups", backups), ("/tmp/names", tmp_path / "names")):
            script = script.replace(path, str(real))
        return subprocess.run(["sh", "-c", script, "script", name], capture_output=True, text=True)

    writer = threading.Thread(target=companion)
    writer.start()
    try:
        results = [run(odysseus_update.BACK_UP, f"{number}.tar") for number in range(5)]
    finally:
        stop.set()
        writer.join()
    assert [(result.returncode, result.stderr) for result in results] == [(0, "")] * 5
    with tarfile.open(backups / "4.tar") as archive:
        names = archive.getnames()
    assert {"./.hidden", "./chats/299"} <= set(names)
    assert not any("laptop-meter" in name or "local" in name for name in names)

    (data / ".hidden").write_text("broken")
    (data / "app.db-wal").write_text("newer")
    assert run(odysseus_update.RESTORE, "4.tar").returncode == 0
    assert (data / ".hidden").read_text() == "kept"
    assert not (data / "app.db-wal").exists()


def test_broken_version_brings_back_the_old_version_and_data(world):
    world.release("broken", 11)
    world.do("check")
    state = world.do("install")
    assert (state["run"]["status"], state["run"]["step"]) == ("failed", odysseus_update.CHECK)
    assert world.running() == "one"
    assert world.chats() == "hello\nwritten by one\n"
    assert state["skipped"] == state["available"]["commit"]


def test_going_back_keeps_the_data_and_skips_that_version(world):
    world.release("two", 11)
    world.do("check")
    left = world.do("install")["current"]["commit"]
    state = world.do("rollback")
    assert state["run"]["status"] == "done"
    assert world.running() == "one"
    assert "written by two" in world.chats()
    assert state["skipped"] == state["available"]["commit"] == left
    assert state["previous"] == ""


def test_local_changes_are_never_overwritten(world):
    world.release("two", 11)
    world.do("check")
    (world.path / "server.txt").write_text("my own edit")
    state = world.do("install")
    assert state["run"]["message"].endswith("Nothing was changed.")
    assert world.running() == "my own edit"
    calls = world.calls.read_text()
    assert not any(word in calls for word in ("compose up", "compose stop", "pause", "run --rm"))
    assert "changes that are not on GitHub" in world.do("check")["error"]


@pytest.mark.parametrize("merged, result", [(True, "done"), (False, "failed")])
def test_an_interrupted_update_is_finished_or_undone(world, merged, result):
    world.release("two", 11)
    updater = world.updater()
    updater.check()
    target = updater.state["available"]["commit"]
    if merged:
        git(world.path, "merge", "-q", "--ff-only", target)
    old = git(world.path, "rev-parse", "HEAD~1" if merged else "HEAD")
    updater.state["run"] = {
        "action": "install", "status": "running", "step": 0, "message": "", "count": 1,
        "from": old, "to": target, "backup": "", "image": "image",
    }  # fmt: skip
    updater.save()
    assert world.do("check")["run"]["status"] == result
    assert world.running() == ("two" if merged else "one")


def test_what_the_container_writes_is_never_trusted(world, tmp_path):
    world.release("two", 11)
    commit = world.do("check")["available"]["commit"]
    data, outside = world.path / "data", tmp_path / "outside"
    outside.write_text("untouched")
    (data / "odysseus-update.json").write_text('{"available": {"commit": "--evil", "count": 1}}')
    (data / "odysseus-update.log").symlink_to(outside)
    assert world.do("install")["run"]["to"] == commit
    assert outside.read_text() == "untouched"


def test_boxes_for_commands_start_and_never_hold_up_an_update(world):
    """They get here with an update that was installed by an older updater, so a check starts them too."""
    names = "thread-commands thread-commands-online thread-home-gate thread-commands-home"
    (world.calls.parent / "services").write_text("odysseus\n" + names.replace(" ", "\n") + "\n")
    world.do("check")
    assert f"compose up -d --no-deps --pull never {names}" in world.calls.read_text()
    assert (world.path / "data" / "project_threads" / "run" / "online").is_dir()
    world.calls.unlink()
    world.release("two", 11)
    world.do("check")
    assert world.do("install")["run"]["status"] == "done"
    calls = world.calls.read_text()
    assert calls.index(f"compose stop {names}") < calls.index("pause container")
    assert calls.index("pull never odysseus") < calls.index(f"--force-recreate {names}")

    # The container can write in the data folder, and Docker would follow a link there.
    shutil.rmtree(world.path / "data" / "project_threads")
    (world.path / "data" / "project_threads").symlink_to(world.path)
    world.calls.unlink()
    world.release("three", 12)
    world.do("check")
    assert world.do("install")["run"]["status"] == "done"
    assert f"--pull never {names}" not in world.calls.read_text()
    assert f"--force-recreate {names}" not in world.calls.read_text()


# Odysseus Companion


def test_wsl_location():
    expected = ("Ubuntu", "/home/me/odysseus")
    assert companion_updates.wsl_location(r"\\wsl.localhost\Ubuntu\home\me\odysseus") == expected
    assert companion_updates.wsl_location(r"\\wsl$\Ubuntu\home\me\odysseus") == expected
    assert companion_updates.wsl_location(r"C:\PROJECTS\odysseus") is None
    assert companion_updates.wsl_location(r"\\server\share\odysseus") is None


@pytest.mark.parametrize(
    "text, expected",
    [
        ('{"action": "install"}', "install"),
        ('{"action": "install; rm -rf /"}', None),
        ('{"action": ["install"]}', None),
        ('"install"', None),
        ("half a fi", None),
    ],
)
def test_a_request_can_only_name_a_known_action_and_is_used_once(tmp_path, text, expected):
    path = tmp_path / companion_updates.REQUEST_FILE
    path.write_text(text)
    assert companion_updates.take_request(path) == expected
    assert not path.exists()
    assert companion_updates.take_request(path) is None


def test_companion_runs_the_updater_and_restarts_for_its_own_new_version(tmp_path, monkeypatch):
    scripts, data, commands, restarts = tmp_path / "scripts", tmp_path / "data", [], []
    scripts.mkdir()
    data.mkdir()
    for name in ("laptop_meter.py", "companion_updates.py"):
        (scripts / name).write_text("old")
    monkeypatch.setattr(companion_updates, "starts", lambda script: True)
    updates = companion_updates.Updates(
        scripts, data, lambda: restarts.append(1), run=lambda command, **_: commands.append(command)
    )
    updates.location = ("Ubuntu", "/home/me/odysseus")
    updates.perform("install")
    assert commands == [
        ["wsl.exe", "-d", "Ubuntu", "--cd", "/home/me/odysseus", "--exec"]
        + ["python3", "scripts/odysseus_update.py", "install"]
    ]
    assert restarts == []
    (scripts / "laptop_meter.py").write_text("new")
    updates.perform("install")
    assert restarts == [1]


# The route


class Laptop:
    """The data folder as Odysseus Companion fills it, with a clock that can be moved."""

    def __init__(self, folder):
        self.folder, self.now, self.working = folder, 0.0, {"chats": 0, "threads": 0}
        self.request = folder / companion_updates.REQUEST_FILE
        self.state = {
            "checked_at": 1, "error": "", "current": {"commit": "old", "installed_at": None},
            "available": {"commit": "new", "count": 1, "changes": []},
            "skipped": "", "previous": "older", "run": None,
        }  # fmt: skip
        self.beat()
        self.updates = OdysseusUpdates(folder, lambda: self.working, lambda: self.now)

    def beat(self, **state):
        self.state.update(state)
        (self.folder / "odysseus-update.json").write_text(json.dumps(self.state))
        (self.folder / "laptop-meter.json").write_text(json.dumps({"time": self.now}))

    def look(self, times=IDLE_LOOKS_NEEDED):
        for _ in range(times):
            self.now += 10
            self.beat()
            self.updates.install_when_idle()


@pytest.fixture
def laptop(tmp_path):
    return Laptop(tmp_path)


def test_a_click_waits_until_companion_starts(laptop):
    laptop.updates.act("install")
    assert json.loads(laptop.request.read_text()) == {"action": "install"}
    laptop.beat(checked_at=2)
    assert laptop.updates.read()["waiting"] == "install"
    with pytest.raises(HTTPException):
        laptop.updates.act("rollback")
    laptop.request.unlink()
    assert laptop.updates.read()["waiting"] == "install"
    laptop.beat(run={"status": "running", "started_at": 5, "to": "new"})
    assert laptop.updates.read()["waiting"] is None


def test_an_unanswered_click_is_withdrawn(laptop):
    laptop.updates.act("install")
    laptop.now += UNANSWERED_AFTER_SECONDS + 1
    laptop.beat()
    now = laptop.updates.read()
    assert (now["waiting"], now["unanswered"]) == (None, "install")
    assert not laptop.request.exists()


def test_nothing_is_asked_while_companion_is_away(laptop):
    laptop.updates.read()
    laptop.now += 60
    with pytest.raises(HTTPException, match="not running"):
        laptop.updates.act("install")
    assert not laptop.request.exists()


def test_update_when_they_finish(laptop):
    laptop.working = {"chats": 1, "threads": 2}
    laptop.updates.act("install_when_idle")
    laptop.look(6)
    assert not laptop.request.exists()
    laptop.working = {"chats": 0, "threads": 0}
    laptop.look(IDLE_LOOKS_NEEDED - 1)
    assert not laptop.request.exists()
    laptop.look(1)
    assert laptop.request.exists()
    assert laptop.updates.read()["when_idle"] is False


def test_automatic_updates_are_off_until_switched_on(laptop):
    laptop.look()
    assert not laptop.request.exists()
    laptop.updates.set_auto(True)
    laptop.look()
    assert laptop.request.exists()


@pytest.mark.parametrize(
    "state, working",
    [
        ({"skipped": "new"}, {"chats": 0, "threads": 0}),
        ({"run": {"status": "failed", "started_at": 3, "to": "new"}}, {"chats": 0, "threads": 0}),
        ({"error": "local changes"}, {"chats": 0, "threads": 0}),
        ({}, None),
    ],
)
def test_automatic_updates_leave_doubtful_cases_alone(laptop, state, working):
    laptop.updates.set_auto(True)
    laptop.working = working
    laptop.beat(**state)
    laptop.look(6)
    assert not laptop.request.exists()


def test_count_threads(tmp_path):
    import sqlite3

    path = tmp_path / "projects.db"
    assert count_threads(path) == 0
    with sqlite3.connect(path) as database:
        database.execute("CREATE TABLE chats (status TEXT)")
        rows = [("queued",), ("running",), ("done",)]
        database.executemany("INSERT INTO chats VALUES (?)", rows)
    assert count_threads(path) == 2


def test_routes(laptop, monkeypatch):
    app = FastAPI()
    app.include_router(setup_odysseus_update_routes(laptop.updates))
    client = TestClient(app)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    assert client.get("/api/odysseus-update").status_code == 403
    monkeypatch.setenv("AUTH_ENABLED", "false")
    assert client.get("/api/odysseus-update").json()["update"]["commit"] == "new"
    assert client.post("/api/odysseus-update", json={"action": "rm"}).status_code == 422
    tool = {INTERNAL_TOOL_HEADER: "anything"}
    answer = client.post("/api/odysseus-update", json={"action": "install"}, headers=tool)
    assert answer.status_code == 403
    assert not laptop.request.exists()
    answer = client.put("/api/odysseus-update/settings", json={"auto": True})
    assert answer.json()["auto"] is True
    assert client.get("/api/odysseus-update/log").text == ""
