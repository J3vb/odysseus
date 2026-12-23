#!/usr/bin/env python3
"""Check for, install or undo an update of Odysseus from its own GitHub branch.

Runs inside WSL, next to Docker, and is started by Odysseus Companion on Windows
(scripts/companion_updates.py). It reports through copies in the data folder that
Odysseus shows. The Odysseus container itself never gets access to Docker, and since
it can write in the data folder, nothing is ever read back from there.

    python3 scripts/odysseus_update.py check|install|rollback
"""

import argparse
import fcntl
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

SOURCE = "https://github.com/J3vb/odysseus.git"
BRANCH = "custom"
FETCHED = "refs/odysseus-update/latest"
SERVICE = "odysseus"
# These run the commands of threads in Projects. Odysseus works without them.
BOXES = ("thread-commands", "thread-commands-online", "thread-home-gate", "thread-commands-home")
STATE_FILE = "odysseus-update.json"
LOG_FILE = "odysseus-update.log"
BACKUPS_KEPT = 3
CHANGES_SHOWN = 30
FREE_SPACE_NEEDED = 2 * 1024**3
HEALTH_SECONDS = 180
BACKUP, FETCH, RESTART, CHECK = range(4)
# Model downloads and installed tools can be huge and an update never touches them.
# Odysseus Companion keeps replacing the other files, also while a backup runs. Naming
# the rest one by one keeps tar from failing because the folder itself changes.
BACK_UP = (
    "cd /data && find . -mindepth 1 -maxdepth 1 ! -name huggingface ! -name local"
    " ! -name 'laptop-meter.json*' ! -name 'odysseus-update*' -print0 > /tmp/names"
    ' && tar -cf "/backups/$1" --null --files-from=/tmp/names'
)
HEALTH_PROBE = (
    "import urllib.request as r; r.urlopen('http://127.0.0.1:7000/api/health', timeout=5).read()"
)
# A leftover write-ahead log of the newer database would damage the restored one.
RESTORE = (
    "find /data \\( -path /data/huggingface -o -path /data/local \\) -prune -o -type f"
    " \\( -name '*-wal' -o -name '*-shm' \\) -exec rm -f {} +"
    ' && tar -xpf "/backups/$1" -C /data'
)


class UpdateError(Exception):
    pass


def title_and_number(subject, body):
    """Turn a commit into the words of its pull request."""
    merged = re.match(r"Merge pull request #(\d+) ", subject)
    squashed = re.search(r" \(#(\d+)\)$", subject)
    number = int((merged or squashed)[1]) if merged or squashed else None
    title = body.strip().splitlines()[0] if merged and body.strip() else subject
    title = re.sub(r" \(#\d+\)$", "", title)
    title = re.sub(r"^\w+(\([^)]*\))?!?: ", "", title).strip()
    return {"title": title[:1].upper() + title[1:], "number": number}


def replace_file(path, text):
    """Write through a new file, so a link that was put in this place is not followed."""
    handle, temporary = tempfile.mkstemp(prefix=f"{path.name}.", dir=path.parent)
    with open(handle, "w", encoding="utf-8") as file:
        file.write(text)
    os.chmod(temporary, 0o644)
    os.replace(temporary, path)


class Updater:
    def __init__(self, root, source=SOURCE, health_seconds=HEALTH_SECONDS, pause=2):
        self.root = Path(root)
        self.data = self.root / "data"
        self.backups = self.root.parent / f"{self.root.name}-backups"
        self.private = self.root / ".git" / "odysseus-update"
        self.private.mkdir(exist_ok=True)
        self.source = source
        self.health_seconds = health_seconds
        self.pause = pause
        self.log = None
        self.boxes_stopped = False
        self.state = self.load()

    # Files

    def load(self):
        try:
            state = json.loads((self.private / STATE_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        return {
            "checked_at": None,
            "error": "",
            "current": None,
            "available": None,
            "skipped": "",
            "previous": "",
            "run": None,
            **(state if isinstance(state, dict) else {}),
        }

    def save(self):
        text = json.dumps(self.state)
        replace_file(self.private / STATE_FILE, text)
        replace_file(self.data / STATE_FILE, text)
        if self.log:
            log = (self.private / LOG_FILE).read_text(encoding="utf-8")
            replace_file(self.data / LOG_FILE, log)

    def note(self, text):
        if self.log:
            self.log.write(f"{datetime.now():%H:%M:%S} {text}\n")
            self.log.flush()

    # Commands

    def run(self, *command, timeout=300, quiet=False):
        if not quiet:
            self.note("$ " + " ".join(command))
        try:
            result = subprocess.run(
                command,
                cwd=self.root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                timeout=timeout,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
        except (OSError, subprocess.SubprocessError) as error:
            if not quiet:
                self.note(str(error))
            raise UpdateError(f"{command[0]} did not run.") from error
        if result.returncode:
            if not quiet:
                self.note((result.stdout + result.stderr).strip())
            raise UpdateError(f"{command[0]} failed.")
        return result.stdout.strip()

    def git(self, *arguments, **options):
        return self.run("git", *arguments, **options)

    def compose(self, *arguments, **options):
        return self.run("docker", "compose", *arguments, **options)

    def contains(self, newer, older):
        try:
            self.git("merge-base", "--is-ancestor", older, newer)
        except UpdateError:
            return False
        return True

    # Looking for a new version

    def problem(self):
        """Say why this checkout cannot be updated, or return an empty string."""
        if self.git("rev-parse", "--abbrev-ref", "HEAD") != BRANCH:
            return f"The Odysseus folder is not on the branch {BRANCH}."
        if self.git("status", "--porcelain", "--untracked-files=no"):
            return "The Odysseus folder has changes that are not on GitHub."
        return ""

    def changes(self, old, new):
        output = self.git("log", "--first-parent", "--format=%s%x1f%b%x1e", f"{old}..{new}")
        entries = [entry.strip("\n") for entry in output.split("\x1e")]
        return [title_and_number(*entry.split("\x1f", 1)) for entry in entries if entry]

    def look(self):
        """Compare the checkout with the version fetched last."""
        head = self.git("rev-parse", "HEAD")
        if (self.state["current"] or {}).get("commit") != head:
            self.state["current"] = {"commit": head, "installed_at": None}
        self.state["available"] = None
        latest = self.git("rev-parse", "--verify", FETCHED)
        if self.contains(head, latest):
            return
        if not self.contains(latest, head):
            raise UpdateError("The version on GitHub does not continue from yours.")
        changes = self.changes(head, latest)
        self.state["available"] = {
            "commit": latest,
            "count": len(changes),
            "changes": changes[:CHANGES_SHOWN],
        }

    def check(self):
        self.recover()
        self.state["error"] = ""
        try:
            try:
                self.git("fetch", "--quiet", "--no-tags", self.source, f"+{BRANCH}:{FETCHED}")
            except UpdateError as error:
                raise UpdateError("GitHub could not be reached.") from error
            self.look()
            self.state["error"] = self.problem()
        except UpdateError as error:
            self.state["error"] = str(error)
        self.state["checked_at"] = time.time()
        self.save()
        self.start_boxes()

    # Changing the version

    def install(self):
        self.recover()
        available = self.state["available"]
        if available and self.contains(FETCHED, available["commit"]):
            self.change("install", available["commit"], available["count"])
        else:
            self.check()

    def rollback(self):
        self.recover()
        if self.state["previous"]:
            self.change("rollback", self.state["previous"], 0)

    def change(self, action, target, count):
        self.log = open(self.private / LOG_FILE, "w", encoding="utf-8")
        run = {
            "action": action,
            "status": "running",
            "step": BACKUP,
            "message": "",
            "from": self.git("rev-parse", "HEAD"),
            "to": target,
            "count": count,
            "backup": "",
            "image": "",
            "started_at": time.time(),
            "finished_at": None,
        }
        self.state["run"] = run
        self.save()
        try:
            problem = self.problem()
            if problem:
                raise UpdateError(problem)
            self.stop_boxes()
            self.back_up(run)
            self.step(run, FETCH)
            self.move(target)
            self.fetch_image()
            self.start(run)
        except UpdateError as error:
            self.undo(run, error)
        else:
            self.finish(run)

    def step(self, run, step):
        run["step"] = step
        self.save()

    def container(self):
        return self.compose("ps", "--all", "--quiet", SERVICE, quiet=True).splitlines()[:1]

    def back_up(self, run):
        self.backups.mkdir(mode=0o700, exist_ok=True)
        if shutil.disk_usage(self.backups).free < FREE_SPACE_NEEDED:
            raise UpdateError("There is less than 2 GB of free disk space.")
        container = self.container()
        if not container:
            raise UpdateError("The Odysseus container was not found.")
        run["image"] = self.run("docker", "inspect", "--format", "{{.Image}}", container[0])
        name = f"update-{datetime.now():%Y%m%d-%H%M%S}-{run['from'][:8]}.tar"
        running = self.run("docker", "inspect", "--format", "{{.State.Running}}", container[0])
        # A frozen container cannot write halfway through the copy of a database.
        if running == "true":
            self.run("docker", "pause", container[0])
        try:
            self.with_data(run["image"], BACK_UP, "backup", f"{name}.part")
        except UpdateError:
            (self.backups / f"{name}.part").unlink(missing_ok=True)
            raise
        finally:
            if running == "true":
                self.run("docker", "unpause", container[0])
        os.replace(self.backups / f"{name}.part", self.backups / name)
        run["backup"] = name
        for old in sorted(self.backups.glob("update-*.tar"))[:-BACKUPS_KEPT]:
            old.unlink(missing_ok=True)

    def with_data(self, image, script, *arguments):
        """Run a script as root in a throwaway container, so it can read every file."""
        self.run(
            "docker", "run", "--rm", "--pull=never", "--network=none", "--user=0",
            "--entrypoint=sh",
            f"--mount=type=bind,source={self.data},target=/data",
            f"--mount=type=bind,source={self.backups},target=/backups",
            image, "-c", script, *arguments, timeout=1800,
        )  # fmt: skip

    def move(self, target):
        if self.contains(target, "HEAD"):
            self.git("merge", "--quiet", "--ff-only", target)
        else:
            self.git("reset", "--quiet", "--keep", target)

    def fetch_image(self):
        for image in self.compose("config", "--images", SERVICE).splitlines():
            try:
                self.run("docker", "image", "inspect", "--format", "{{.Id}}", image)
            except UpdateError:
                self.run("docker", "pull", "--quiet", image, timeout=3600)

    def start(self, run):
        self.step(run, RESTART)
        # Git replaces files that are mounted one by one, so a plain restart fails.
        self.compose("up", "-d", "--no-deps", "--force-recreate", "--pull", "never", SERVICE)
        self.step(run, CHECK)
        self.wait_until_healthy()

    def wait_until_healthy(self):
        self.note("Waiting for Odysseus to answer.")
        deadline = time.monotonic() + self.health_seconds
        probe = ("exec", "-T", SERVICE, "python", "-c", HEALTH_PROBE)
        good = 0
        while good < 2:
            time.sleep(self.pause)
            try:
                self.compose(*probe, timeout=20, quiet=True)
                good += 1
            except UpdateError:
                good = 0
                if time.monotonic() > deadline or self.restarts() >= 3:
                    raise UpdateError("Odysseus does not answer.") from None
        self.note("Odysseus answers.")

    def boxes(self):
        services = self.compose("config", "--services", quiet=True).splitlines()
        return [name for name in BOXES if name in services]

    def stop_boxes(self):
        """A command that goes on during the back-up would change files halfway through the copy."""
        self.boxes_stopped = True
        names = self.boxes()
        if names:
            self.compose("stop", *names)

    def start_boxes(self, *options):
        """Start what runs the commands of threads. An update never fails on this, the next check tries again."""
        try:
            names = self.boxes()
            if not names:
                return
            # Docker would make a missing folder as root, and then the commands cannot use it.
            for name in ("", "threads", "run", "run/offline", "run/online", "run/home", "run/gate"):
                folder = self.data / "project_threads" / name
                if folder.is_symlink():
                    raise UpdateError(f"{folder} is a link.")
                folder.mkdir(mode=0o700, exist_ok=True)
            self.compose("up", "-d", "--no-deps", "--pull", "never", *options, *names)
        except (UpdateError, OSError) as error:
            self.note(f"The commands of threads did not start: {error}")

    def restarts(self):
        container = self.container()
        if not container:
            return 0
        return int(
            self.run("docker", "inspect", "--format", "{{.RestartCount}}", *container, quiet=True)
        )

    def undo(self, run, error):
        """Go back to the version and the data from before a failed change."""
        self.note(f"Failed: {error}")
        restarted = run["step"] >= RESTART
        try:
            if restarted:
                self.show_container_log()
                self.compose("stop", SERVICE)
            if self.git("rev-parse", "HEAD") != run["from"]:
                self.move(run["from"])
            if restarted:
                if run["action"] == "install":
                    self.state["skipped"] = run["to"]
                if run["backup"]:
                    self.with_data(run["image"], RESTORE, "restore", run["backup"])
                self.compose("up", "-d", "--no-deps", "--force-recreate", "--pull", "never", SERVICE)
                self.wait_until_healthy()
                run["message"] = "restored"
            else:
                run["message"] = f"{error} Nothing was changed."
        except UpdateError as second:
            self.note(f"Going back failed too: {second}")
            run["message"] = f"Going back to the previous version did not work either: {second}"
        self.end(run, "failed")

    def show_container_log(self):
        try:
            self.note(self.compose("logs", "--no-color", "--tail", "80", SERVICE))
        except UpdateError:
            pass

    def finish(self, run):
        installed = run["action"] == "install"
        self.state["current"] = {"commit": run["to"], "installed_at": time.time()}
        self.state["previous"] = run["from"] if installed else ""
        self.state["skipped"] = "" if installed else run["from"]
        self.end(run, "done")

    def end(self, run, status):
        # Their program is mounted from this folder, so after a change they have to start again.
        if self.boxes_stopped or run["step"] >= RESTART:
            self.start_boxes("--force-recreate")
        run["status"] = status
        run["finished_at"] = time.time()
        try:
            self.look()
        except UpdateError as error:
            self.state["error"] = str(error)
        self.save()

    def recover(self):
        """Complete or undo a change that was cut off, for example by a shutdown."""
        run = self.state["run"]
        if not run or run["status"] != "running":
            return
        self.log = open(self.private / LOG_FILE, "a", encoding="utf-8")
        self.note("The previous run was cut off.")
        try:
            container = self.container()
            if container:
                paused = self.run("docker", "inspect", "--format", "{{.State.Paused}}", container[0])
                if paused == "true":
                    self.run("docker", "unpause", container[0])
            if self.git("rev-parse", "HEAD") != run["to"]:
                raise UpdateError("The update was interrupted.")
            self.fetch_image()
            self.start(run)
        except UpdateError as error:
            self.undo(run, error)
        else:
            self.finish(run)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "install", "rollback"))
    action = parser.parse_args().action
    updater = Updater(Path(__file__).resolve().parents[1])
    with open(updater.private / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another update is running.") from None
        updater.state = updater.load()
        getattr(updater, action)()


if __name__ == "__main__":
    main()
