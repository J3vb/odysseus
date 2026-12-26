#!/usr/bin/env python3
"""Check for, install or undo an update of Odysseus from its own GitHub branch.

Runs inside WSL, next to Docker, and is started by Odysseus Companion on Windows
(scripts/companion_updates.py). It reports through copies in the data folder that
Odysseus shows. The Odysseus container itself never gets access to Docker, and since
it can write in the data folder, nothing is ever read back from there.

    python3 scripts/odysseus_update.py check|install|rollback|rollback_data

Every step can be cut off by a shutdown, a full disk or a Docker that stops answering. The
state in .git/odysseus-update says how far a change got, and the next run finishes or undoes it.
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
import urllib.request
from datetime import datetime
from pathlib import Path

SOURCE = "https://github.com/J3vb/odysseus.git"
BRANCH = "custom"
FETCHED = "refs/odysseus-update/latest"
SERVICE = "odysseus"
# Keeps the search index of memories and documents in a volume of its own.
SEARCH = "chromadb"
HELPER = "odysseus-update-helper"
# These run the commands of threads in Projects, and Claude Code. Odysseus works without them.
BOXES = ("thread-commands", "thread-online-gate", "thread-commands-online", "thread-home-gate", "thread-commands-home", "claude-code")
# Docker mounts these folders one by one and would follow a link that the container put there.
MOUNTED = (
    "ssh", "huggingface", "local", "project_threads", "project_threads/threads", "project_threads/run",
    "project_threads/run/offline", "project_threads/run/online", "project_threads/run/home",
    "project_threads/run/gate",
)  # fmt: skip
GIT_LOCKS = ("index.lock", "HEAD.lock", "ORIG_HEAD.lock", "packed-refs.lock", f"refs/heads/{BRANCH}.lock", f"{FETCHED}.lock")
LOCK_IS_OLD_SECONDS = 600
STATE_FILE = "odysseus-update.json"
LOG_FILE = "odysseus-update.log"
BACKUPS_KEPT = 3
CHANGES_SHOWN = 30
SPARE_SPACE = 2 * 1024**3
# The disks of WSL and Docker are files on the Windows disk, and those stop growing when it is full.
WINDOWS_DISK = Path("/mnt/c")
HEALTH_SECONDS = 180
STOP_SECONDS = 30
FETCH, BACKUP, RESTART, CHECK = range(4)
UNFINISHED = ("running", "recovery_needed")
# Model downloads and installed tools can be huge and an update never touches them. Odysseus
# Companion keeps writing the other files, also during a backup. Going back removes everything
# that is not named here, so a name that ever was in this list has to stay in it.
LEFT_OUT = (
    "huggingface", "local", "odysseus-update*", "laptop-meter.json*", "laptop-models", "laptop-voice",
    "laptop-pictures", "laptop-projects-companion.json*", "laptop-programs.json*",
)  # fmt: skip
OUR_DATA = "find . -mindepth 1 -maxdepth 1" + "".join(f" ! -name '{name}'" for name in LEFT_OUT)
DATA_SIZE = (
    f"cd /data && {OUR_DATA} -print0 > /tmp/names"
    " && { du -ck --files0-from=/tmp/names 2>/dev/null || true; } | tail -n 1 | cut -f 1"
)
# Naming the files one by one keeps tar from failing because the folder itself changes.
BACK_UP = (
    f"cd /data && {OUR_DATA} -print0 > /tmp/names"
    ' && tar -cf "/backups/$1" --null --files-from=/tmp/names && sync "/backups/$1"'
)
# Files that only the newer version made have to go too: a leftover journal of a newer database
# would damage the restored one. Nothing is removed before the whole backup turned out readable.
RESTORE = (
    'tar -tf "/backups/$1" > /dev/null'
    f" && cd /data && {OUR_DATA} -exec rm -rf {{}} +"
    ' && tar -xpf "/backups/$1" -C /data && sync'
)
# In the container, commands start as root. The app does not, and root can write everywhere.
AS_APP_USER = 'exec gosu "${PUID:-1000}:${PGID:-1000}" python -c "$1"'
ANSWERS = """
import json, urllib.request
with urllib.request.urlopen("http://127.0.0.1:7000/api/health", timeout=5) as answer:
    if json.load(answer).get("status") != "healthy":
        raise SystemExit("Odysseus says it is not healthy")
"""
# src.readiness looks at the same things, but importing it runs the migrations of the database
# once more, next to the app that is just doing that.
WORKS = (
    ANSWERS
    + """
import os, re, sqlite3, tempfile
from pathlib import Path

with tempfile.NamedTemporaryFile(dir="/app/data"):
    pass
address = os.environ.get("DATABASE_URL") or "sqlite:///./data/app.db"
if address.startswith("sqlite:///"):
    database = sqlite3.connect(Path("/app", address[10:]).as_uri() + "?mode=rw", uri=True, timeout=10)
    database.execute("BEGIN IMMEDIATE")
    if not database.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]:
        raise SystemExit("The database is empty")
    database.rollback()
projects = Path("/app/data/project_threads/projects.db")
if projects.exists():
    sqlite3.connect(projects.as_uri() + "?mode=ro", uri=True, timeout=10).execute("SELECT * FROM chats LIMIT 1").fetchall()
for path in ("/", "/chat", "/login", "/static/js/odysseusUpdate.js"):
    try:
        urllib.request.urlopen("http://127.0.0.1:7000" + path, timeout=10).close()
    except OSError as error:
        raise SystemExit(f"{path}: {error}")
# Without a login every page leads to the login page, so look at the files of the app itself too.
page = Path("/app/static/index.html").read_text(encoding="utf-8")
for name in re.findall(r'<(?:script|link)[^>]*(?:src|href)="(/static/[^"?#]+)', page):
    if not Path("/app" + name).is_file():
        raise SystemExit(f"index.html needs {name}, which is missing")
"""
)


class UpdateError(Exception):
    """Its words are shown to the user. What the command said goes with it for the log."""

    def __init__(self, text, output=""):
        super().__init__(text)
        self.output = output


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
    try:
        with open(handle, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except OSError:
        Path(temporary).unlink(missing_ok=True)
        raise
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def in_gigabytes(size):
    return f"{size / 1024**3:.1f} GB"


def started_at():
    """When this computer started, or 0 when that is not known."""
    try:
        return int(re.search(r"^btime (\d+)", Path("/proc/stat").read_text(), re.MULTILINE)[1])
    except (OSError, TypeError):
        return 0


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
        known = state if isinstance(state, dict) else {}
        state = {
            "checked_at": None,
            "error": "",
            "current": None,
            "available": None,
            "skipped": "",
            "previous": "",
            "previous_backup": "",
            "previous_at": None,
            "failed_backup": "",
            "run": None,
            **known,
        }
        run = state["run"] or {}
        if (
            "previous_backup" not in known
            and state["previous"] == run.get("from")
            and (run.get("action"), run.get("status")) == ("install", "done")
        ):
            # Installed by an updater that did not write down yet which backup belongs to it.
            state.update(previous_backup=run["backup"], previous_at=run["started_at"])
        return state

    def save(self):
        text = json.dumps(self.state)
        replace_file(self.private / STATE_FILE, text)
        # The copies are only for the page. Whatever is in their place must not stop an update.
        try:
            replace_file(self.data / STATE_FILE, text)
            if self.log:
                log = (self.private / LOG_FILE).read_text(encoding="utf-8")
                replace_file(self.data / LOG_FILE, log)
        except OSError as error:
            self.note(f"The page cannot be told: {error}")

    def note(self, text):
        if self.log:
            try:
                self.log.write(f"{datetime.now():%H:%M:%S} {text}\n")
                self.log.flush()
            except OSError:
                # A full disk; going back matters more than the log.
                pass

    # Commands

    def run(self, *command, timeout=300, quiet=False, cwd=None):
        if not quiet:
            self.note("$ " + " ".join(command))
        try:
            result = subprocess.run(
                command,
                cwd=cwd or self.root,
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
            raise UpdateError(f"{command[0]} did not run.", str(error)) from error
        if result.returncode:
            output = (result.stdout + result.stderr).strip()
            if not quiet:
                self.note(output)
            raise UpdateError(f"{command[0]} failed.", output)
        return result.stdout.strip()

    def git(self, *arguments, **options):
        return self.run("git", *arguments, **options)

    def compose(self, *arguments, **options):
        return self.run("docker", "compose", *arguments, **options)

    def docker_answers(self):
        try:
            self.run("docker", "version", "--format", "{{.Server.Version}}", timeout=15, quiet=True)
        except UpdateError as error:
            raise UpdateError("Docker does not answer.", error.output) from error

    def head(self):
        return self.git("rev-parse", "HEAD")

    def contains(self, newer, older):
        try:
            self.git("merge-base", "--is-ancestor", older, newer)
        except UpdateError:
            return False
        return True

    # Looking for a new version

    def problem(self, target=None):
        """Say why this checkout cannot be updated, or return an empty string."""
        if self.git("rev-parse", "--abbrev-ref", "HEAD") != BRANCH:
            return f"The Odysseus folder is not on the branch {BRANCH}."
        if self.git("status", "--porcelain", "--untracked-files=no"):
            return "The Odysseus folder has changes that are not on GitHub."
        for lock in GIT_LOCKS:
            if (self.root / ".git" / lock).exists():
                return f"Git is still busy in the Odysseus folder. If it is not, remove .git/{lock}."
        if target:
            new = self.git("diff", "--name-only", "--no-renames", "--diff-filter=A", "-z", "HEAD", target)
            own = self.git("ls-files", "--others", "--exclude-standard", "-z")
            both = sorted(set(new.split("\0")) & set(own.split("\0")) - {""})
            if both:
                return f"The update brings the file {both[0]}, but the Odysseus folder has its own file there."
        for name in MOUNTED:
            if (self.data / name).is_symlink():
                return f"The folder data/{name} is a link to another place. Odysseus does not follow it."
        return ""

    def changes(self, old, new):
        output = self.git("log", "--first-parent", "--format=%s%x1f%b%x1e", f"{old}..{new}")
        entries = [entry.strip("\n") for entry in output.split("\x1e")]
        # A last change without a body has lost its separator, because Python sees that as white space.
        return [title_and_number(*entry.partition("\x1f")[::2]) for entry in entries if entry]

    def look(self):
        """Compare the checkout with the version fetched last."""
        head = self.head()
        if (self.state["current"] or {}).get("commit") != head:
            # Somebody changed the version by hand, so what came before it is not known.
            self.state["current"] = {"commit": head, "installed_at": None}
            self.state.update(previous="", previous_backup="", previous_at=None)
        backup = self.state["previous_backup"]
        if backup and not (self.backups / backup).is_file():
            self.state["previous_backup"] = ""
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
                # Give up on a connection that stands still, not on one that is only slow.
                self.git(
                    "-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=20",
                    "fetch", "--quiet", "--no-tags", self.source, f"+{BRANCH}:{FETCHED}", timeout=120,
                )  # fmt: skip
            except UpdateError as error:
                raise UpdateError("GitHub could not be reached.") from error
            self.look()
            self.state["error"] = self.problem((self.state["available"] or {}).get("commit"))
        except UpdateError as error:
            self.state["error"] = str(error)
        self.state["checked_at"] = time.time()
        self.save()
        if not self.unfinished():
            self.start_boxes()

    # Changing the version

    def install(self):
        available = self.state["available"]
        if self.recover() or not available or not self.contains(FETCHED, available["commit"]):
            self.check()
        else:
            self.change("install", available["commit"], available["count"])

    def rollback(self, backup=""):
        if self.recover() or not self.state["previous"]:
            self.check()
        else:
            self.change("rollback", self.state["previous"], 0, backup)

    def rollback_data(self):
        """Go back to the data from before the update too, for when the older version cannot read the newer data."""
        backup = self.state["previous_backup"]
        if backup and (self.backups / backup).is_file():
            self.rollback(backup)
        else:
            self.check()

    def change(self, action, target, count, restore=""):
        self.log = open(self.private / LOG_FILE, "w", encoding="utf-8")
        run = {
            "action": action,
            "status": "running",
            "step": FETCH,
            "message": "",
            "from": self.head(),
            "to": target,
            "count": count,
            "backup": "",
            "image": "",
            # How far it got, for a next run that has to finish or undo it.
            "stopped": False,
            "moved": False,
            "restore": restore,
            "data_ready": not restore,
            "undoing": False,
            "putting_back": False,
            "restored": False,
            # Where the data of an undone version is, or "failed" when it could not be kept.
            "kept": "",
            "from_outside": False,
            "started_at": time.time(),
            "finished_at": None,
        }
        self.state["run"] = run
        try:
            self.save()
            self.prepare(run)
            self.stop(run)
            self.refuse_links()
            self.back_up(run)
            self.move(run, target)
            self.fetch_images()
            self.start(run)
        except (UpdateError, OSError, ValueError) as error:
            self.undo(run, error)
        else:
            self.finish(run)

    def step(self, run, step):
        run["step"] = step
        self.save()

    def prepare(self, run):
        """Do everything that can fail or take long while Odysseus still runs."""
        self.docker_answers()
        problem = self.problem(run["to"])
        if problem:
            raise UpdateError(problem)
        container = self.container()
        if not container:
            raise UpdateError("The Odysseus container was not found.")
        run["image"] = self.run("docker", "inspect", "--format", "{{.Image}}", *container)
        run["from_outside"] = self.answers_outside()
        missing = [image for image in self.images_of(run["to"]) if not self.has_image(image)]
        needed = SPARE_SPACE
        if missing:
            # The next image is about as big as this one, and Docker keeps it packed and unpacked.
            needed += 2 * int(self.run("docker", "image", "inspect", "--format", "{{.Size}}", run["image"]))
        self.back_up_fits(run, needed)
        for image in missing:
            self.pull(image)

    def stop(self, run):
        self.stop_boxes()
        run["stopped"] = True
        self.save()
        self.compose("stop", "--timeout", str(STOP_SECONDS), SERVICE, timeout=120)

    def container(self, service=SERVICE):
        return self.compose("ps", "--all", "--quiet", service, timeout=30, quiet=True).splitlines()[:1]

    def services(self):
        return self.compose("config", "--services", timeout=30, quiet=True).splitlines()

    def search_index(self):
        """The volume with the search index, or an empty string."""
        container = self.container(SEARCH) if SEARCH in self.services() else []
        if not container:
            return ""
        volume = '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}'
        return self.run("docker", "inspect", "--format", volume, *container, timeout=30, quiet=True)

    # Backups. A backup of the data is update-….tar, the search index of that moment is search-….tar.

    def back_up_fits(self, run, needed):
        self.backups.mkdir(mode=0o700, exist_ok=True)
        self.remove_halves()
        index = self.search_index()
        for source in [None, *([index] if index else [])]:
            size = self.with_data(run["image"], DATA_SIZE, "size", volume=source)
            if not size.isdigit():
                raise UpdateError("The size of your data is not known.", size)
            needed += int(size) * 1024
        for disk in (self.backups, WINDOWS_DISK):
            if disk == WINDOWS_DISK and not os.path.ismount(disk):
                continue
            free = shutil.disk_usage(disk).free
            if free < needed:
                where = " on drive C" if disk == WINDOWS_DISK else ""
                raise UpdateError(
                    f"The update needs {in_gigabytes(needed)} of disk space and {in_gigabytes(free)} is free{where}."
                )

    def remove_halves(self):
        for half in self.backups.glob("*.part"):
            half.unlink(missing_ok=True)

    def back_up(self, run):
        self.step(run, BACKUP)
        name = f"update-{datetime.now():%Y%m%d-%H%M%S}-{run['from'][:8]}.tar"
        self.copy_data(run["image"], name)
        run["backup"] = name

    def copy_data(self, image, name):
        """Copy the data and the search index. Odysseus has to be stopped."""
        copies = [(name, None)]
        index = self.search_index()
        if index:
            self.compose("stop", SEARCH, timeout=120)
            copies.append((self.search_backup(name), index))
        try:
            for copy, volume in copies:
                self.with_data(image, BACK_UP, "backup", f"{copy}.part", volume=volume)
        except UpdateError:
            self.remove_halves()
            raise
        # The data comes last: a backup counts when that one is there.
        for copy, _ in reversed(copies):
            os.replace(self.backups / f"{copy}.part", self.backups / copy)

    @staticmethod
    def search_backup(name):
        return f"search-{name}"

    def put_back(self, image, name):
        """Make the data equal to a backup. Odysseus has to be stopped."""
        self.with_data(image, RESTORE, "restore", name)
        index = self.search_index()
        if index and (self.backups / self.search_backup(name)).is_file():
            self.compose("stop", SEARCH, timeout=120)
            self.with_data(image, RESTORE, "restore", self.search_backup(name), volume=index)

    def remove_backup(self, name):
        if name:
            for path in (self.backups / name, self.backups / self.search_backup(name)):
                path.unlink(missing_ok=True)

    def remove_old_backups(self):
        needed = {self.state["previous_backup"], self.state["failed_backup"]}
        for old in sorted(self.backups.glob("update-*.tar"))[:-BACKUPS_KEPT]:
            if old.name not in needed:
                self.remove_backup(old.name)

    def with_data(self, image, script, *arguments, volume=None):
        """Run a script as root in a throwaway container, so it can read every file."""
        source = f"type=volume,source={volume}" if volume else f"type=bind,source={self.data}"
        # One that outlived its timeout or this program may still be busy with the same files.
        try:
            self.run("docker", "rm", "--force", HELPER, timeout=60, quiet=True)
        except UpdateError:
            pass
        return self.run(
            "docker", "run", "--rm", f"--name={HELPER}", "--pull=never", "--network=none", "--user=0",
            "--entrypoint=sh",
            f"--mount={source},target=/data",
            f"--mount=type=bind,source={self.backups},target=/backups",
            image, "-c", script, *arguments, timeout=1800,
        )  # fmt: skip

    # The code and the image

    def move(self, run, target):
        run["moved"] = True
        self.save()
        if self.contains(target, "HEAD"):
            self.git("merge", "--quiet", "--ff-only", target)
        else:
            self.git("reset", "--quiet", "--keep", target)
        # Git does not wait until its files are really on the disk.
        os.sync()

    def images_of(self, commit):
        """The images of a version that is not here yet, or nothing when that cannot be said."""
        compose_file = re.compile(r"(docker-compose[^/]*|docker/[^/]+)\.ya?ml")
        with tempfile.TemporaryDirectory(dir=self.private) as folder:
            try:
                for name in self.git("ls-tree", "-r", "--name-only", commit, quiet=True).splitlines():
                    if compose_file.fullmatch(name):
                        path = Path(folder, name)
                        path.parent.mkdir(exist_ok=True)
                        path.write_text(self.git("show", f"{commit}:{name}", quiet=True), encoding="utf-8")
                Path(folder, ".env").symlink_to(self.root / ".env")
                return self.compose("config", "--images", SERVICE, cwd=folder, timeout=30).splitlines()
            except UpdateError:
                return []

    def has_image(self, image):
        try:
            self.run("docker", "image", "inspect", "--format", "{{.Id}}", image, timeout=30)
        except UpdateError:
            return False
        return True

    def pull(self, image):
        try:
            self.run("docker", "pull", "--quiet", image, timeout=3600)
        except UpdateError as error:
            raise UpdateError("The new version could not be downloaded.", error.output) from error

    def fetch_images(self):
        for image in self.compose("config", "--images", SERVICE, timeout=30).splitlines():
            if not self.has_image(image):
                self.pull(image)

    # Starting

    def start(self, run):
        self.step(run, RESTART)
        if not run.get("data_ready", True):
            self.put_back(run["image"], run["restore"])
            run["data_ready"] = True
            self.save()
        self.up()
        self.step(run, CHECK)
        self.wait_until_healthy(WORKS, run.get("from_outside"))

    def up(self):
        self.refuse_links()
        if SEARCH in self.services():
            try:
                self.compose("up", "-d", "--no-deps", "--no-recreate", "--pull", "never", SEARCH)
            except UpdateError as error:
                self.note(f"Search does not start, Odysseus can do without it: {error}")
        # Git replaces files that are mounted one by one, so a plain restart fails.
        self.compose("up", "-d", "--no-deps", "--force-recreate", "--pull", "never", SERVICE)

    def refuse_links(self):
        """Only certain while Odysseus is stopped, because a running container can still make one."""
        for name in MOUNTED:
            if (self.data / name).is_symlink():
                raise UpdateError(f"The folder data/{name} is a link to another place.")

    def probe(self, script):
        """Ask Odysseus in its own container, as the user that it runs as."""
        try:
            self.compose("exec", "-T", SERVICE, "sh", "-c", AS_APP_USER, "probe", script, timeout=60, quiet=True)
        except UpdateError as error:
            reason = error.output.splitlines()[-1:] or [str(error)]
            raise UpdateError("Odysseus does not answer.", reason[0]) from error

    def answers_outside(self):
        """Is Odysseus there for a browser on this computer?"""
        try:
            address = self.compose("port", SERVICE, "7000", timeout=30, quiet=True).splitlines()[0]
            address = address.replace("0.0.0.0", "127.0.0.1")
            no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with no_proxy.open(f"http://{address}/api/health", timeout=5):
                return True
        except (UpdateError, OSError, ValueError, IndexError):
            return False

    def wait_until_healthy(self, script, from_outside=False):
        self.note("Waiting for Odysseus to answer.")
        deadline = time.monotonic() + self.health_seconds
        good, last = 0, ""
        while good < 2:
            time.sleep(self.pause)
            try:
                self.probe(script)
                if from_outside and not self.answers_outside():
                    raise UpdateError("Odysseus does not answer.", "Its port on this computer does not answer")
                good += 1
            except UpdateError as error:
                good = 0
                if error.output != last:
                    self.note(f"Not yet: {error.output}")
                    last = error.output
                if time.monotonic() > deadline or self.restarts() >= 3:
                    raise
        self.note("Odysseus answers.")

    def boxes(self):
        services = self.services()
        return [name for name in BOXES if name in services]

    def stop_boxes(self):
        """A command that goes on during the back-up would change files halfway through the copy."""
        self.boxes_stopped = True
        names = self.boxes()
        if names:
            self.compose("stop", *names, timeout=120)

    def start_boxes(self, *options):
        """Start what runs the commands of threads. An update never fails on this, the next check tries again."""
        try:
            names = self.boxes()
            if not names:
                return
            self.docker_answers()
            self.refuse_links()
            # Docker would make a missing folder as root, and then the commands cannot use it.
            for name in MOUNTED:
                if name.startswith("project_threads"):
                    (self.data / name).mkdir(mode=0o700, exist_ok=True)
            self.compose("up", "-d", "--no-deps", "--pull", "never", *options, *names)
        except (UpdateError, OSError) as error:
            self.note(f"The containers next to Odysseus did not all start: {error}")

    def restarts(self):
        try:
            container = self.container()
            count = self.run(
                "docker", "inspect", "--format", "{{.RestartCount}}", *container, timeout=30, quiet=True
            )
            return int(count)
        except (UpdateError, ValueError):
            return 0

    # Going back and finishing

    def undo(self, run, error):
        """Go back to the version and the data from before a failed change."""
        self.note(f"Failed: {error}")
        changed = run["step"] >= RESTART
        if changed and run["action"] == "install":
            self.state["skipped"] = run["to"]
        run["undoing"] = True
        run["reason"] = str(error)
        try:
            self.save()
            running = run.get("restored") and self.answers()
            if changed and not running:
                self.show_container_log()
                self.compose("stop", "--timeout", str(STOP_SECONDS), SERVICE, timeout=120)
            if self.head() != run["from"]:
                self.move(run, run["from"])
            if changed and run["backup"] and not run.get("restored"):
                if run.get("interrupted") and not run.get("putting_back"):
                    self.keep_newer_data(run)
                run["putting_back"] = True
                self.save()
                self.put_back(run["image"], run["backup"])
            if changed:
                # From here on new work of the user can come in, so the backup may never go over it again.
                run["restored"] = True
                self.save()
            if not running and (changed or run.get("stopped")):
                self.up()
                self.wait_until_healthy(ANSWERS)
            run["message"] = "restored" if changed else f"{error} Nothing was changed."
        except (UpdateError, OSError) as second:
            self.note(f"Going back failed too: {second}")
            run["message"] = f"Going back to the previous version did not work yet: {second}"
            self.end(run, "recovery_needed")
            return
        if changed:
            old, self.state["failed_backup"] = self.state["failed_backup"], run["backup"]
        else:
            old, run["backup"] = run["backup"], ""
        self.end(run, "failed")
        if old != run["backup"]:
            self.remove_backup(old)

    def answers(self):
        try:
            self.probe(ANSWERS)
        except UpdateError:
            return False
        return True

    def keep_newer_data(self, run):
        """After a shutdown Docker starts the new version by itself, so there can be new work in it already."""
        name = f"kept-{datetime.now():%Y%m%d-%H%M%S}.tar"
        try:
            self.copy_data(run["image"], name)
        except (UpdateError, OSError) as error:
            self.note(f"The data of the new version was not kept: {error}")
            run["kept"] = "failed"
            return
        run["kept"] = str(self.backups / name)
        self.note(f"The data of the new version is in {run['kept']}")
        for old in sorted(self.backups.glob("kept-*.tar"))[:-1]:
            self.remove_backup(old.name)

    def show_container_log(self):
        try:
            self.note(self.compose("logs", "--no-color", "--tail", "80", SERVICE, timeout=30))
        except UpdateError:
            pass

    def finish(self, run):
        installed = run["action"] == "install"
        self.state["current"] = {"commit": run["to"], "installed_at": time.time()}
        self.state["previous"] = run["from"] if installed else ""
        self.state["previous_backup"] = run["backup"] if installed else ""
        self.state["previous_at"] = run["started_at"] if installed else None
        self.state["skipped"] = "" if installed else run["from"]
        self.end(run, "done")
        self.remove_old_backups()

    def end(self, run, status):
        # Their program is mounted from this folder, so after a change they have to start again.
        if status != "recovery_needed" and (self.boxes_stopped or run["step"] >= RESTART):
            self.start_boxes("--force-recreate")
        run["status"] = status
        run["finished_at"] = time.time()
        try:
            self.look()
        except UpdateError as error:
            self.state["error"] = str(error)
        self.save()

    def unfinished(self):
        return (self.state["run"] or {}).get("status") in UNFINISHED

    def recover(self):
        """Complete or undo a change that was cut off, for example by a shutdown. Say if there was one."""
        if not self.unfinished():
            return False
        run = self.state["run"]
        self.log = open(self.private / LOG_FILE, "a", encoding="utf-8")
        cut_off = run["status"] == "running"
        self.note("The previous run was cut off." if cut_off else "Trying to go back once more.")
        try:
            self.docker_answers()
            self.remove_halves()
            self.remove_old_locks()
            if cut_off:
                run["interrupted"] = True
                self.unfreeze()
                self.stop_boxes()
                if run.get("moved", True):
                    self.repair_files(run)
            head = self.head()
        except (UpdateError, OSError) as error:
            self.note(f"This has to wait: {error} {getattr(error, 'output', '')}")
            return True
        if head not in (run["from"], run["to"]):
            run["message"] = "Somebody changed the version by hand, so the update stopped."
            self.end(run, "failed")
            return True
        if not cut_off or run.get("undoing"):
            self.undo(run, run.get("reason") or "The update was interrupted.")
            return True
        try:
            if head != run["to"]:
                raise UpdateError("The update was interrupted.")
            self.fetch_images()
            self.start(run)
        except (UpdateError, OSError, ValueError) as error:
            self.undo(run, error)
        else:
            self.finish(run)
        return True

    def unfreeze(self):
        """Older versions of this program froze the container during a backup."""
        container = self.container()
        if container:
            paused = self.run("docker", "inspect", "--format", "{{.State.Paused}}", *container, timeout=30)
            if paused == "true":
                self.run("docker", "unpause", *container, timeout=30)

    def remove_old_locks(self):
        """A shutdown in the middle of a git command leaves its lock behind."""
        for lock in GIT_LOCKS:
            path = self.root / ".git" / lock
            try:
                made = path.stat().st_mtime
            except FileNotFoundError:
                continue
            if made < started_at() or time.time() - made > LOCK_IS_OLD_SECONDS:
                self.note(f"Removing the leftover .git/{lock}")
                path.unlink()

    def repair_files(self, run):
        """Git can be cut off halfway through its files. They were clean before, so none of them is the user's."""
        head = self.head()
        try:
            self.git("ls-files", "--stage", quiet=True)
        except UpdateError:
            (self.root / ".git" / "index").unlink(missing_ok=True)
        other = run["to"] if head == run["from"] else run["from"]
        if head in (run["from"], run["to"]):
            # Taking over the files of both versions leaves no stray file of either.
            self.git("reset", "--quiet", "--hard", other)
            self.git("reset", "--quiet", "--hard", head)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "install", "rollback", "rollback_data"))
    action = parser.parse_args().action
    updater = Updater(Path(__file__).resolve().parents[1])
    with open(updater.private / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another update is running.") from None
        updater.state = updater.load()
        try:
            getattr(updater, action)()
        except (UpdateError, OSError) as error:
            updater.note(f"Stopped: {error}")
            raise SystemExit(f"The updater stopped: {error}") from None


if __name__ == "__main__":
    main()
