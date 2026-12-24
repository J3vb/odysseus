"""Odysseus Companion: look for Odysseus updates and install them when asked.

Odysseus runs in Docker inside WSL and cannot restart itself. This part runs on
Windows, reads which button was clicked from a file in the data folder and starts
scripts/odysseus_update.py inside WSL. That file can only name one of ACTIONS; what
an update does and where it comes from is fixed in odysseus_update.py.
"""

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path, PureWindowsPath

ACTIONS = ("check", "install", "rollback", "rollback_data")
REQUEST_FILE = "odysseus-update-request.json"
REQUEST_BYTES = 1024
REPORT_FILE = "odysseus-update-companion.json"
LOOK_SECONDS = 2
CHECK_SECONDS = 30 * 60
# The updater stops waiting for Docker and GitHub by itself. This is for a WSL that hangs. A check
# can also have to put a backup back.
CHECK_TIMEOUT = 60 * 60
CHANGE_TIMEOUT = 3 * 60 * 60
WSL_HOSTS = ("wsl.localhost", "wsl$")
CREATE_NO_WINDOW = 0x08000000


def wsl_location(folder):
    """Split \\\\wsl.localhost\\Ubuntu\\home\\me into ("Ubuntu", "/home/me")."""
    path = PureWindowsPath(folder)
    host, _, distro = path.drive.lstrip("\\").partition("\\")
    if host.lower() not in WSL_HOSTS or not distro:
        return None
    return distro, "/" + "/".join(path.parts[1:])


def take_request(path):
    """Read and remove the request, so one click never runs twice.

    The container writes it, so it can be anything: a link, a pipe that never ends or a huge file.
    """
    try:
        found = path.lstat()
        text = None
        special = getattr(found, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        if stat.S_ISREG(found.st_mode) and not special and found.st_size <= REQUEST_BYTES:
            with open(path, "rb") as file:
                text = file.read(REQUEST_BYTES)
        path.unlink()
        action = json.loads(text)["action"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return action if action in ACTIONS else None


def words(output):
    """The last line of what a command said. WSL itself writes in another encoding than Linux."""
    lines = output.replace(b"\0", b"").decode("utf-8", errors="replace").strip().splitlines()
    return lines[-1].strip()[:300] if lines else ""


def fingerprint(folder):
    """Change when an update brings a new version of Odysseus Companion itself."""
    digest = hashlib.sha256()
    for path in sorted([*folder.glob("laptop_meter*.py"), *folder.glob("companion_*.py")]):
        digest.update(path.read_bytes())
    return digest.digest()


def starts(script):
    """Try the new version of this program before the running one makes way for it."""
    with tempfile.TemporaryDirectory() as folder:
        command = [sys.executable, str(script), "--once", "--output", f"{folder}/test.json"]
        try:
            return (
                subprocess.run(command, timeout=60, creationflags=CREATE_NO_WINDOW).returncode == 0
            )
        except (OSError, subprocess.SubprocessError):
            return False


class Updates:
    def __init__(self, scripts, data, on_new_version, run=subprocess.run):
        self.scripts = Path(scripts)
        self.request = Path(data) / REQUEST_FILE
        self.report_file = Path(data) / REPORT_FILE
        self.location = wsl_location(self.scripts.parent)
        self.on_new_version = on_new_version
        self._run = run
        self._fingerprint = fingerprint(self.scripts)

    def start(self):
        if self.location:
            threading.Thread(target=self.watch, daemon=True).start()

    def watch(self):
        # A click from before this start is old; nobody expects it to happen now.
        take_request(self.request)
        next_check = 0
        while True:
            action = take_request(self.request)
            if action is None and time.monotonic() >= next_check:
                action = "check"
            if action:
                self.perform(action)
                next_check = time.monotonic() + CHECK_SECONDS
            time.sleep(LOOK_SECONDS)

    def perform(self, action):
        distro, folder = self.location
        command = ["wsl.exe", "-d", distro, "--cd", folder, "--exec"]
        command += ["python3", "scripts/odysseus_update.py", action]
        try:
            # Not a pipe: what WSL started can hold it open, and then the timeout does not help.
            with tempfile.TemporaryFile() as output:
                result = self._run(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    timeout=CHECK_TIMEOUT if action == "check" else CHANGE_TIMEOUT,
                    env={**os.environ, "WSL_UTF8": "1"},
                    creationflags=CREATE_NO_WINDOW,
                )
                output.seek(0)
                said = words(output.read())
            problem = ""
            if result.returncode:
                problem = said or f"The updater stopped with code {result.returncode}."
        except subprocess.TimeoutExpired:
            problem = "WSL or Docker did not answer in time."
        except OSError as error:
            problem = f"WSL did not start: {error}"
        self.report(problem)
        if action != "check":
            # Clicks made while Odysseus was being changed were meant for the old version.
            take_request(self.request)
        # A check can finish or undo an update that was cut off.
        self.restart_when_changed()

    def report(self, problem):
        """Let the page show why an update did not even start."""
        try:
            handle, temporary = tempfile.mkstemp(prefix=f"{REPORT_FILE}.", dir=self.report_file.parent)
            with open(handle, "w", encoding="utf-8") as file:
                json.dump({"problem": problem}, file)
            os.chmod(temporary, 0o644)
            os.replace(temporary, self.report_file)
        except OSError:
            # WSL is probably away, and then the page is too.
            pass

    def restart_when_changed(self):
        try:
            current = fingerprint(self.scripts)
        except OSError:
            return
        if current != self._fingerprint:
            self._fingerprint = current
            if starts(self.scripts / "laptop_meter.py"):
                self.on_new_version()
