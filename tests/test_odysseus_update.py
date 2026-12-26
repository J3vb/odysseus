"""Updates of Odysseus: the updater in WSL, Odysseus Companion and the route."""

import errno
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import threading
from datetime import datetime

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

# A throwaway container really runs its script, on the folders of the test. The app "runs" while
# the file running exists, and a version that says broken never answers.
FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE/calls"
if [ -e "$FAKE/down" ]; then echo "Cannot connect to the Docker daemon" >&2; exit 1; fi
if [ -e "$FAKE/fails" ] && echo "$*" | grep -q -f "$FAKE/fails"; then echo "made to fail" >&2; exit 1; fi
for last; do :; done
case "$1 $2" in
"compose ps") echo "$last-container";;
"compose config") if [ "$3" = --services ]; then cat "$FAKE/services"; else cat "$FAKE/images"; fi;;
"compose exec") [ -e "$FAKE/running" ] && ! grep -q broken server.txt || exit 1;;
"compose stop") if [ "$last" = odysseus ]; then rm -f "$FAKE/running"; fi;;
"compose up") if [ "$last" = odysseus ]; then
    touch "$FAKE/running"; echo "written by $(cat server.txt)" >> data/chats.txt
    if grep -q broken server.txt; then mkdir -p data/new; echo x > data/new/file; echo junk > data/projects.db-journal; fi
  fi;;
"inspect --format") case "$3" in
  *Restart*) echo 3;; *Paused*) echo false;; *Mounts*) echo index;; *) echo image;; esac;;
"image inspect") case "$4" in *Size*) echo 1000;; *) ! grep -qx "$last" "$FAKE/missing" 2> /dev/null || exit 1;; esac;;
"run --rm")
  while [ "$1" != -c ]; do
    case "$1" in
    --mount=type=bind,source=*,target=/data) data=${1#*source=};;
    --mount=type=volume,source=*,target=/data) data="$FAKE/volumes/$(echo "${1#*source=}" | cut -d, -f1)";;
    esac
    data=${data%,target=/data}; shift
  done
  script=$(echo "$2" | sed "s#/data#$data#g; s#/backups#$BACKUPS#g; s#/tmp/names#$FAKE/names#g"); shift 2
  exec sh -c "$script" "$@";;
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
    (fake / "images").write_text("image\n")
    (fake / "running").touch()
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE", str(fake))
    monkeypatch.setenv("BACKUPS", str(tmp_path / "live-backups"))
    monkeypatch.setattr(odysseus_update, "SPARE_SPACE", 0)
    git(source, "init", "-q", "-b", "custom")
    (source / ".gitignore").write_text("data/\n")

    class World:
        path = live
        calls = fake / "calls"
        docker = fake
        backups = tmp_path / "live-backups"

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

        def breaks(self, *commands):
            (fake / "fails").write_text("".join(f"{command}\n" for command in commands))

        def works_again(self):
            (fake / "fails").unlink()

        def kept(self, kind="update"):
            return sorted(path.name for path in self.backups.glob(f"{kind}-*"))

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
    stopped, copied = calls.index("stop --timeout 30 odysseus"), calls.index(" backup update-")
    assert stopped < copied < calls.index("--force-recreate --pull never odysseus")
    assert "pause" not in calls and "restart" not in calls


def test_backup_works_while_companion_keeps_writing(tmp_path):
    if sys.platform != "linux":
        pytest.skip("runs the commands of the Linux container")
    data, backups = tmp_path / "data", tmp_path / "backups"
    busy = ("laptop-models", "laptop-voice", "laptop-pictures")
    for folder in (data / "chats", data / "local", backups, *(data / name for name in busy)):
        folder.mkdir(parents=True)
    for number in range(300):
        (data / "chats" / str(number)).write_bytes(b"x" * 100_000)
    (data / ".hidden").write_text("kept")
    (data / "local" / "tool").write_text("not kept")
    stop = threading.Event()

    def companion():
        files = [*(f"{name}/state.json" for name in busy), "laptop-meter.json", "laptop-projects-companion.json"]
        while not stop.is_set():
            for name in files:
                (data / f"{name}.tmp").write_text("{}")
                os.replace(data / f"{name}.tmp", data / name)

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
    assert not any("laptop-" in name or "local" in name for name in names)

    (data / ".hidden").write_text("broken")
    (data / "app.db-wal").write_text("newer")
    size = run(odysseus_update.DATA_SIZE, "size").stdout
    assert int(size) >= 300 * 100_000 / 1024
    assert run(odysseus_update.RESTORE, "4.tar").returncode == 0
    assert (data / ".hidden").read_text() == "kept"
    assert not (data / "app.db-wal").exists()
    assert (data / "local" / "tool").exists() and (data / "laptop-models" / "state.json").exists()

    (backups / "half.tar").write_bytes((backups / "4.tar").read_bytes()[:1_000_000])
    assert run(odysseus_update.RESTORE, "half.tar").returncode != 0
    assert (data / "chats" / "299").exists()


def test_restore_with_real_databases(tmp_path):
    """A leftover journal of the newer version would be played back into the older database."""
    if sys.platform != "linux":
        pytest.skip("runs the commands of the Linux container")
    data, backups = tmp_path / "data", tmp_path / "backups"
    data.mkdir()
    backups.mkdir()

    def run(script):
        for path, real in (("/data", data), ("/backups", backups), ("/tmp/names", tmp_path / "names")):
            script = script.replace(path, str(real))
        subprocess.run(["sh", "-c", script, "script", "a.tar"], check=True, capture_output=True)

    def change(name, value):
        """Stop in the middle of writing, as a crash does."""
        code = (
            "import os, sqlite3, sys\n"
            "db = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
            "db.execute('PRAGMA cache_size=1'); db.execute('BEGIN')\n"
            "db.execute('UPDATE t SET a = ? || hex(randomblob(500))', (sys.argv[2],))\n"
            "if sys.argv[1].endswith('wal.db'): db.execute('COMMIT')\n"
            "os._exit(0)"
        )
        subprocess.run([sys.executable, "-c", code, str(data / name), value], check=True)

    def read(name):
        with sqlite3.connect(data / name) as database:
            assert database.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            return {row[0][:3] for row in database.execute("SELECT a FROM t")}

    for name, mode in (("wal.db", "WAL"), ("journal.db", "DELETE")):
        with sqlite3.connect(data / name) as database:
            database.execute(f"PRAGMA journal_mode={mode}")
            database.execute("CREATE TABLE t (a TEXT)")
            database.executemany("INSERT INTO t VALUES (?)", [("old" + "x" * 500,)] * 200)
        database.close()
    change("wal.db", "wal")
    run(odysseus_update.BACK_UP)
    change("wal.db", "new")
    change("journal.db", "new")
    assert (data / "journal.db-journal").stat().st_size and (data / "wal.db-wal").stat().st_size
    (data / "made-by-the-new-version").mkdir()
    run(odysseus_update.RESTORE)
    assert (read("wal.db"), read("journal.db")) == ({"wal"}, {"old"})
    assert not (data / "made-by-the-new-version").exists()


def test_broken_version_brings_back_the_old_version_and_data(world):
    world.release("broken", 11)
    world.do("check")
    state = world.do("install")
    assert (state["run"]["status"], state["run"]["step"]) == ("failed", odysseus_update.CHECK)
    assert world.running() == "one"
    assert world.chats() == "hello\nwritten by one\n"
    assert not (world.path / "data" / "new").exists()
    assert not (world.path / "data" / "projects.db-journal").exists()
    assert state["skipped"] == state["available"]["commit"]
    world.release("three", 12)
    state = world.do("check")
    assert state["skipped"] != state["available"]["commit"]
    state = world.do("install")
    assert (state["run"]["status"], state["skipped"], world.running()) == ("done", "", "three")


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
    assert not any(word in calls for word in ("compose up", "compose stop", "run --rm"))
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
        "from": old, "to": target, "backup": "", "image": "image", "started_at": 1,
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
    names = "thread-commands thread-online-gate thread-commands-online thread-home-gate thread-commands-home claude-code"
    (world.calls.parent / "services").write_text("odysseus\n" + names.replace(" ", "\n") + "\n")
    world.do("check")
    assert f"compose up -d --no-deps --pull never {names}" in world.calls.read_text()
    assert (world.path / "data" / "project_threads" / "run" / "online").is_dir()
    world.calls.unlink()
    world.release("two", 11)
    world.do("check")
    assert world.do("install")["run"]["status"] == "done"
    calls = world.calls.read_text()
    assert calls.index(f"compose stop {names}") < calls.index(" backup update-")
    assert calls.index("pull never odysseus") < calls.index(f"--force-recreate {names}")


@pytest.mark.parametrize("name", ["ssh", "huggingface", "local", "project_threads", "project_threads/threads", "project_threads/run/gate"])
def test_a_link_in_place_of_a_mounted_folder_is_refused(world, tmp_path, name):
    """The container can write in the data folder, and Docker would follow a link there."""
    (world.docker / "services").write_text("odysseus\nthread-commands\n")
    world.release("two", 11)
    link = world.path / "data" / name
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(tmp_path)
    assert f"data/{name} is a link" in world.do("check")["error"]
    state = world.do("install")
    assert f"data/{name} is a link" in state["run"]["message"]
    assert "compose up" not in world.calls.read_text() and world.running() == "one"


def test_a_link_that_appears_at_the_last_moment_is_refused_too(world, tmp_path, monkeypatch):
    world.release("two", 11)
    world.do("check")
    link, stop = world.path / "data" / "ssh", odysseus_update.Updater.stop

    def swap(self, run):
        link.symlink_to(tmp_path)
        stop(self, run)

    monkeypatch.setattr(odysseus_update.Updater, "stop", swap)
    state = world.do("install")
    # Odysseus stays off until the link is gone, because starting it would open that place.
    assert state["run"]["status"] == "recovery_needed" and "data/ssh is a link" in state["run"]["message"]
    assert "compose up" not in world.calls.read_text()
    link.unlink()
    assert world.do("check")["run"]["status"] == "failed"
    assert world.running() == "one" and (world.docker / "running").exists()


class PowerCut(BaseException):
    pass


CHANGES_SOMETHING = ("compose stop", "compose up", "docker run", "git merge --quiet", "git reset")


@pytest.mark.parametrize("version, result", [("two", "done"), ("broken", "failed")])
def test_a_power_cut_at_any_moment_loses_nothing(world, monkeypatch, version, result):
    """Cut the power before and after every command that changes something, then start again."""
    run = odysseus_update.Updater.run
    data, chats = world.path / "data", "hello\n"
    first = git(world.path, "rev-parse", "HEAD")
    world.release(version, 11)
    moment = {"left": None}

    def cut(self, *command, **options):
        counts = moment["left"] is not None and any(part in " ".join(command[:3]) for part in CHANGES_SOMETHING)
        for before in (True, False):
            if counts:
                moment["left"] -= 1
                if moment["left"] == 0:
                    raise PowerCut
            if before:
                answer = run(self, *command, **options)
        return answer

    monkeypatch.setattr(odysseus_update.Updater, "run", cut)
    results = []
    for number in range(1, 100):
        shutil.rmtree(world.path / ".git" / "odysseus-update", ignore_errors=True)
        shutil.rmtree(world.backups, ignore_errors=True)
        shutil.rmtree(data)
        data.mkdir()
        (data / "chats.txt").write_text(chats)
        git(world.path, "reset", "--hard", first)
        world.do("check")
        moment["left"] = number
        try:
            world.do("install")
            break
        except PowerCut:
            pass
        finally:
            moment["left"] = None
        # Docker starts by itself what was running, and that can be used before the updater looks again.
        usable = (world.docker / "running").exists() and "broken" not in world.running()
        if usable:
            with open(data / "chats.txt", "a") as file:
                file.write("new work\n")
        state = world.do("check")
        lines = world.chats().splitlines()
        results.append(state["run"]["status"])
        assert (state["run"]["status"], world.running()) in (("done", version), ("failed", "one")), number
        assert (world.docker / "running").exists(), number
        assert lines[0] == "hello" and "written by broken" not in lines, number
        assert ("new work" in lines) == usable, number
        assert not (data / "new").exists() and not world.kept("*.part"), number
        assert git(world.path, "status", "--porcelain") == ""
    assert number > 10 and result in results and "running" not in results


def test_a_full_disk_never_stops_the_updater_for_good(world, monkeypatch):
    write = odysseus_update.replace_file
    world.release("broken", 11)
    world.do("check")
    for number in range(1, 40):
        left = [number]

        def fail(path, text):
            if path.parent.name == "odysseus-update":
                left[0] -= 1
                if left[0] <= 0:
                    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            write(path, text)

        monkeypatch.setattr(odysseus_update, "replace_file", fail)
        try:
            world.do("install")
        except OSError:
            pass
        monkeypatch.setattr(odysseus_update, "replace_file", write)
        state = world.do("check")
        assert state["run"] is None or state["run"]["status"] == "failed", number
        assert world.running() == "one" and (world.docker / "running").exists(), number
        assert "written by broken" not in world.chats(), number
        if left[0] > 0:
            break
    assert number > 5


def test_going_back_is_tried_again_until_it_works(world):
    world.release("broken", 11)
    world.do("check")
    world.breaks(" restore update-")
    state = world.do("install")
    assert state["run"]["status"] == "recovery_needed"
    assert state["skipped"] == state["run"]["to"]
    assert not (world.docker / "running").exists()
    assert world.do("install")["run"]["status"] == "recovery_needed"
    (world.docker / "down").touch()
    assert world.do("check")["run"]["status"] == "recovery_needed"
    (world.docker / "down").unlink()
    world.works_again()
    state = world.do("install")
    assert (state["run"]["status"], state["run"]["message"]) == ("failed", "restored")
    assert world.running() == "one" and world.chats() == "hello\nwritten by one\n"


def test_the_backup_never_goes_over_new_work(world):
    """The old version is back but does not answer yet, and the user goes on once it does."""
    world.release("broken", 11)
    world.do("check")
    world.breaks("compose exec")
    assert world.do("install")["run"]["status"] == "recovery_needed"
    with open(world.path / "data" / "chats.txt", "a") as file:
        file.write("new work\n")
    world.works_again()
    world.calls.unlink()
    assert world.do("check")["run"]["message"] == "restored"
    assert world.chats().endswith("written by one\nnew work\n")
    calls = world.calls.read_text()
    assert " restore " not in calls and "stop --timeout 30 odysseus" not in calls


def test_work_in_a_version_that_is_undone_after_a_shutdown_is_kept(world):
    """Docker starts the new version by itself after a shutdown, so it can be used before the updater looks."""
    world.release("two", 11)
    updater = world.updater()
    updater.check()
    updater.finish = lambda run: None
    updater.install()
    with open(world.path / "data" / "chats.txt", "a") as file:
        file.write("new work\n")
    world.breaks("compose exec")
    world.do("check")
    world.works_again()
    run = world.do("check")["run"]
    assert run["message"] == "restored"
    assert "new work" not in world.chats()
    (kept,) = world.kept("kept")
    assert run["kept"] == str(world.backups / kept)
    with tarfile.open(world.backups / kept) as archive:
        assert b"new work" in archive.extractfile("./chats.txt").read()


def test_a_change_by_hand_ends_a_recovery(world):
    world.release("broken", 11)
    world.do("check")
    world.breaks(" restore update-")
    world.do("install")
    git(world.path, "commit", "-q", "--allow-empty", "-m", "by hand")
    state = world.do("check")
    assert state["run"]["status"] == "failed" and "by hand" in state["run"]["message"]


def test_files_that_git_did_not_finish_are_repaired(world):
    """A shutdown can stop git halfway: old commit, a few new files, a lock and a broken index."""
    (world.path / "data" / "chats.txt").write_text("hello\n")
    (world.path.parent / "source" / "extra.txt").write_text("new file")
    world.release("two", 11)
    updater = world.updater()
    updater.check()
    target = updater.state["available"]["commit"]
    updater.state["run"] = {
        "action": "install", "status": "running", "step": odysseus_update.BACKUP, "message": "", "count": 1,
        "from": git(world.path, "rev-parse", "HEAD"), "to": target, "backup": "", "image": "image",
        "stopped": True, "moved": True, "started_at": 1,
    }  # fmt: skip
    updater.save()
    (world.path / "extra.txt").write_text("new fi")
    (world.path / "server.txt").write_text("")
    (world.path / ".git" / "index").write_text("")
    lock = world.path / ".git" / "index.lock"
    lock.touch()
    assert world.do("check")["run"]["status"] == "running"
    os.utime(lock, (1, 1))
    assert world.do("check")["run"]["status"] == "failed"
    assert world.running() == "one" and not (world.path / "extra.txt").exists()
    assert git(world.path, "status", "--porcelain") == ""
    assert world.do("install")["run"]["status"] == "done"


def test_only_good_updates_push_out_old_backups(world, monkeypatch):
    class Clock(datetime):
        minute_now = 0

        @classmethod
        def now(cls):
            cls.minute_now += 1
            return datetime(2026, 1, 1, cls.minute_now // 60, cls.minute_now % 60)

    monkeypatch.setattr(odysseus_update, "datetime", Clock)
    for name in ("one", "two", "three", "four", "five"):
        world.release(f"version {name}")
        world.do("check")
        assert world.do("install")["run"]["status"] == "done"
    good = world.kept()
    assert len(good) == odysseus_update.BACKUPS_KEPT
    (world.backups / "update-cut-off.tar.part").touch()
    for number in range(2):
        world.release(f"broken {number}")
        world.do("check")
        last = world.do("install")["run"]["backup"]
    assert world.kept() == [*good, last]
    # A change that never got as far as the data does not need its backup.
    world.breaks("compose config --images")
    world.release("version six")
    world.do("check")
    assert world.do("install")["run"]["backup"] == ""
    assert world.kept() == [*good, last]


def test_the_search_index_goes_along(world):
    (world.docker / "services").write_text("odysseus\nchromadb\n")
    index = world.docker / "volumes" / "index" / "vectors"
    index.parent.mkdir(parents=True)
    index.write_text("old")
    world.release("two", 11)
    world.do("check")
    world.do("install")
    index.write_text("new")
    (index.parent / "more").touch()
    assert world.do("rollback_data")["run"]["status"] == "done"
    assert index.read_text() == "old" and not (index.parent / "more").exists()
    assert world.kept("search") == [f"search-{name}" for name in world.kept()]


def test_going_back_with_the_data(world):
    world.release("two", 11)
    world.do("check")
    state = world.do("install")
    assert state["previous_backup"] == state["run"]["backup"] and state["previous_at"]
    (world.path / "data" / "later.txt").touch()
    state = world.do("rollback_data")
    assert (state["run"]["action"], state["run"]["status"]) == ("rollback", "done")
    assert world.running() == "one" and world.chats() == "hello\nwritten by one\n"
    assert not (world.path / "data" / "later.txt").exists()
    assert (state["previous"], state["previous_backup"]) == ("", "")
    # What was there until now is in a backup as well.
    with tarfile.open(world.backups / state["run"]["backup"]) as archive:
        assert "./later.txt" in archive.getnames()


@pytest.mark.parametrize("action", ["rollback", "rollback_data"])
def test_going_back_to_a_version_that_does_not_work(world, action):
    world.release("broken", 11)
    git(world.path, "pull", "-q", str(world.path.parent / "source"), "custom")
    world.release("two", 12)
    world.do("check")
    assert world.do("install")["run"]["status"] == "done"
    with open(world.path / "data" / "chats.txt", "a") as file:
        file.write("new work\n")
    state = world.do(action)
    assert (state["run"]["status"], state["run"]["message"]) == ("failed", "restored")
    assert world.running() == "two" and "new work" in world.chats()
    assert "written by broken" not in world.chats()
    assert state["previous"] and state["skipped"] == ""


def test_what_came_before_is_forgotten_after_a_change_by_hand(world):
    world.release("two", 11)
    world.do("check")
    backup = world.do("install")["previous_backup"]
    (world.backups / backup).unlink()
    assert world.do("check")["previous_backup"] == ""
    git(world.path, "commit", "-q", "--allow-empty", "-m", "by hand")
    assert world.do("check")["previous"] == ""


def test_the_backup_of_an_older_updater_is_found(world):
    world.release("two", 11)
    world.do("check")
    backup = world.do("install")["run"]["backup"]
    updater = world.updater()
    for name in ("previous_backup", "previous_at", "failed_backup"):
        del updater.state[name]
    updater.save()
    assert world.updater().state["previous_backup"] == backup


@pytest.mark.parametrize(
    "prepare, text",
    [
        (lambda world: git(world.path, "checkout", "-q", "-b", "other"), "not on the branch custom"),
        (lambda world: git(world.path, "checkout", "-q", "--detach"), "not on the branch custom"),
        (lambda world: (world.path / "extra.txt").write_text("mine"), "has its own file there"),
        (lambda world: (world.path / ".git" / "index.lock").touch(), "Git is still busy"),
        (lambda world: (world.docker / "down").touch(), "Docker does not answer"),
        (lambda world: world.breaks("run --rm.* size"), "docker failed"),
        (lambda world: (world.docker / "missing").write_text("image\n") and world.breaks("^pull"), "could not be downloaded"),
    ],
)
def test_nothing_is_touched_when_an_update_cannot_start(world, prepare, text):
    (world.path.parent / "source" / "extra.txt").write_text("new file")
    world.release("two", 11)
    world.do("check")
    prepare(world)
    state = world.do("install")
    assert state["run"]["status"] == "failed"
    assert text in state["run"]["message"] and state["run"]["message"].endswith("Nothing was changed.")
    calls = world.calls.read_text()
    assert "compose stop" not in calls and "compose up" not in calls
    assert world.running() == "one" and world.kept() == []


@pytest.mark.parametrize("disk", ["WSL", "Windows"])
def test_too_little_disk_space(world, tmp_path, monkeypatch, disk):
    if disk == "Windows":
        monkeypatch.setattr(odysseus_update, "WINDOWS_DISK", tmp_path)
        monkeypatch.setattr(os.path, "ismount", lambda path: True)
    usage = shutil.disk_usage(tmp_path)
    small = tmp_path if disk == "Windows" else world.backups
    monkeypatch.setattr(
        odysseus_update.shutil, "disk_usage", lambda path: usage._replace(free=1024 if path == small else 10**15)
    )
    world.release("two", 11)
    world.do("check")
    message = world.do("install")["run"]["message"]
    assert "of disk space" in message and ("drive C" in message) == (disk == "Windows")
    assert "compose stop" not in world.calls.read_text()


def test_github_away_or_with_another_history(world, tmp_path):
    source = tmp_path / "source"
    source.rename(tmp_path / "away")
    assert world.do("check")["error"] == "GitHub could not be reached."
    (tmp_path / "away").rename(source)
    git(world.path, "commit", "-q", "--allow-empty", "-m", "own work")
    world.release("two", 11)
    assert "does not continue from yours" in world.do("check")["error"]


def test_a_change_without_a_body(world):
    """Python sees the separators of git log as white space at the end."""
    world.release("two")
    assert world.do("check")["available"]["changes"] == [{"title": "Two", "number": None}]


def test_two_updaters_at_the_same_time(world):
    import fcntl

    script = world.path / "scripts" / "odysseus_update.py"
    script.parent.mkdir()
    shutil.copy(odysseus_update.__file__, script)
    world.updater()
    command = [sys.executable, str(script), "rollback"]
    with open(world.path / ".git" / "odysseus-update" / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        second = subprocess.run(command, capture_output=True, text=True, timeout=30)
        assert (second.returncode, second.stderr.strip()) == (1, "Another update is running.")


def test_an_unclear_answer_of_docker_is_no_reason_to_crash(world, monkeypatch):
    updater = world.updater()
    for answer in ("", "x"):
        monkeypatch.setattr(updater, "run", lambda *command, **_: answer)
        assert updater.restarts() == 0
    world.breaks("inspect")
    assert world.updater().restarts() == 0


def test_the_app_is_checked_for_more_than_a_sign_of_life(tmp_path, monkeypatch):
    """The checks that run in the container, on a folder that looks like /app."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    pages = {"/api/health": '{"status": "healthy"}'}
    pages.update(dict.fromkeys(("/", "/chat", "/login", "/static/js/odysseusUpdate.js"), "page"))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path in pages else 404)
            self.end_headers()
            self.wfile.write(pages.get(self.path, "").encode())

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    app = tmp_path / "app"
    for folder in (app / "static" / "js", app / "data" / "project_threads"):
        folder.mkdir(parents=True)
    (app / "static" / "index.html").write_text('<script type="module" src="/static/js/a.js?v=1"></script>')
    (app / "static" / "js" / "a.js").touch()
    for name, table in (("app.db", "users"), ("project_threads/projects.db", "chats")):
        with sqlite3.connect(app / "data" / name) as database:
            database.execute(f"CREATE TABLE {table} (a)")
        database.close()
    monkeypatch.delenv("DATABASE_URL", raising=False)

    def problem():
        script = odysseus_update.WORKS.replace('"/app', f'"{app}').replace(":7000", f":{server.server_port}")
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
        assert bool(result.returncode) == bool(result.stderr)
        return result.stderr.strip().splitlines()[-1] if result.stderr else ""

    try:
        assert problem() == ""
        for page in ("/chat", "/static/js/odysseusUpdate.js"):
            del pages[page]
            assert page in problem()
            pages[page] = "page"
        pages["/api/health"] = "<html>"
        assert problem()
        pages["/api/health"] = '{"status": "healthy"}'
        (app / "static" / "js" / "a.js").unlink()
        assert problem() == "index.html needs /static/js/a.js, which is missing"
        (app / "static" / "js" / "a.js").touch()
        (app / "data" / "project_threads" / "projects.db").write_text("not a database")
        assert "not a database" in problem()
        (app / "data" / "project_threads" / "projects.db").unlink()
        (app / "data" / "app.db").unlink()
        assert problem()
    finally:
        server.shutdown()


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
    def run(command, **_):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0)

    updates = companion_updates.Updates(scripts, data, lambda: restarts.append(1), run=run)
    updates.location = ("Ubuntu", "/home/me/odysseus")
    updates.perform("install")
    assert commands == [
        ["wsl.exe", "-d", "Ubuntu", "--cd", "/home/me/odysseus", "--exec"]
        + ["python3", "scripts/odysseus_update.py", "install"]
    ]
    assert restarts == []
    (scripts / "laptop_meter.py").write_text("new")
    # A check can finish an update that was cut off.
    updates.perform("check")
    assert restarts == [1]
    (scripts / "laptop_meter.py").write_text("does not start")
    monkeypatch.setattr(companion_updates, "starts", lambda script: False)
    updates.perform("install")
    assert restarts == [1]


def test_a_request_can_be_anything_the_container_makes(tmp_path):
    path, outside = tmp_path / companion_updates.REQUEST_FILE, tmp_path / "outside"
    outside.write_text('{"action": "install"}')
    path.symlink_to(outside)
    assert companion_updates.take_request(path) is None
    assert outside.exists() and not path.is_symlink()
    path.write_text('{"action": "install"}' + " " * companion_updates.REQUEST_BYTES)
    assert companion_updates.take_request(path) is None and not path.exists()
    if hasattr(os, "mkfifo"):
        os.mkfifo(path)
        assert companion_updates.take_request(path) is None and not path.exists()
    path.mkdir()
    assert companion_updates.take_request(path) is None


def wsl_says(text, code):
    def run(command, stdout, timeout, **_):
        assert timeout
        stdout.write(text)
        return subprocess.CompletedProcess(command, code)

    return run


def raises(error):
    def run(*_, **__):
        raise error

    return run


@pytest.mark.parametrize(
    "run, problem",
    [
        (wsl_says(b"warning\nAnother update is running.\n", 1), "Another update is running."),
        (wsl_says("There is no distribution\r\n".encode("utf-16-le"), 1), "There is no distribution"),
        (wsl_says(b"", 7), "The updater stopped with code 7."),
        (raises(subprocess.TimeoutExpired("wsl.exe", 1)), "WSL or Docker did not answer in time."),
        (raises(FileNotFoundError("wsl.exe")), "WSL did not start: wsl.exe"),
        (wsl_says(b"all fine", 0), ""),
    ],
)
def test_companion_tells_why_the_updater_stopped(tmp_path, run, problem):
    (tmp_path / "laptop_meter.py").touch()
    updates = companion_updates.Updates(tmp_path, tmp_path, lambda: None, run=run)
    updates.location = ("Ubuntu", "/home/me/odysseus")
    updates.perform("check")
    assert json.loads((tmp_path / companion_updates.REPORT_FILE).read_text()) == {"problem": problem}


def test_companion_looks_at_its_start_and_when_asked(tmp_path, monkeypatch):
    class Stop(Exception):
        pass

    updates, done = companion_updates.Updates(tmp_path, tmp_path, lambda: None), []
    monkeypatch.setattr(updates, "perform", done.append)
    updates.request.write_text('{"action": "install"}')  # From before this start.
    requests = iter([None, "rollback", None])

    def sleep(_):
        request = next(requests, "stop")
        if request == "stop":
            raise Stop
        if request:
            updates.request.write_text(json.dumps({"action": request}))

    monkeypatch.setattr(companion_updates.time, "sleep", sleep)
    with pytest.raises(Stop):
        updates.watch()
    assert done == ["check", "rollback"]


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


def test_going_back_with_the_data_needs_a_backup(laptop):
    with pytest.raises(HTTPException, match="no backup"):
        laptop.updates.act("rollback_data")
    laptop.beat(previous_backup="update-1.tar", previous_at=5)
    now = laptop.updates.read()
    assert (now["can_go_back_data"], now["previous_at"]) == (True, 5)
    laptop.updates.act("rollback_data")
    assert json.loads(laptop.request.read_text()) == {"action": "rollback_data"}


def test_an_update_that_still_has_to_be_undone_starts_nothing_by_itself(laptop):
    laptop.updates.set_auto(True)
    laptop.beat(run={"status": "recovery_needed", "started_at": 3, "to": "other"})
    laptop.look(6)
    assert not laptop.request.exists()
    laptop.updates.act("check")
    assert laptop.request.exists()


def test_the_problem_of_companion_is_passed_on(laptop):
    assert laptop.updates.read()["companion_problem"] == ""
    (laptop.folder / companion_updates.REPORT_FILE).write_text('{"problem": "Another update is running."}')
    assert laptop.updates.read()["companion_problem"] == "Another update is running."


def test_clicks_at_the_same_moment(laptop):
    """One click wins, and a setting that is saved meanwhile stays saved."""
    start, answers = threading.Barrier(24), []

    def click(number):
        start.wait()
        if number % 3 == 0:
            laptop.updates.set_auto(True)
        elif number % 3 == 1:
            laptop.updates.install_when_idle()
        else:
            try:
                laptop.updates.act("install")
                answers.append(200)
            except HTTPException as error:
                answers.append(error.status_code)

    threads = [threading.Thread(target=click, args=(number,)) for number in range(24)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(answers) == [200] + [409] * 7
    assert json.loads(laptop.request.read_text()) == {"action": "install"}
    assert laptop.updates.read()["auto"] is True


def test_only_a_person_who_is_admin_can_update(laptop, monkeypatch):
    from types import SimpleNamespace

    from core.middleware import INTERNAL_TOOL_USER
    from routes.odysseus_update_routes import require_person

    def request(user, headers=None):
        return SimpleNamespace(state=SimpleNamespace(current_user=user), headers=headers or {})

    require_person(request("jane"))
    for wrong in (request(INTERNAL_TOOL_USER), request("jane", {INTERNAL_TOOL_HEADER: "x"})):
        with pytest.raises(HTTPException):
            require_person(wrong)

    app = FastAPI()

    @app.middleware("http")
    async def sign_in(request, call_next):
        request.state.current_user = "jane"
        return await call_next(request)

    app.state.auth_manager = SimpleNamespace(is_admin=lambda user: user == "boss", is_configured=True)
    app.include_router(setup_odysseus_update_routes(laptop.updates))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)
    for headers in ({}, {"X-Odysseus-Owner": "boss"}, {"Authorization": "Bearer ody_something"}):
        assert client.post("/api/odysseus-update", json={"action": "install"}, headers=headers).status_code == 403
    assert not laptop.request.exists()
