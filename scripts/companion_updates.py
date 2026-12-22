"""Odysseus Companion: look for Odysseus updates and install them when asked.

Odysseus runs in Docker inside WSL and cannot restart itself. This part runs on
Windows, reads which button was clicked from a file in the data folder and starts
scripts/odysseus_update.py inside WSL. That file can only name one of ACTIONS; what
an update does and where it comes from is fixed in odysseus_update.py.
"""

import hashlib
import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path, PureWindowsPath

ACTIONS = ("check", "install", "rollback")
REQUEST_FILE = "odysseus-update-request.json"
LOOK_SECONDS = 2
CHECK_SECONDS = 30 * 60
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
    """Read and remove the request, so one click never runs twice."""
    try:
        text = path.read_text(encoding="utf-8")
        path.unlink()
    except OSError:
        return None
    try:
        action = json.loads(text)["action"]
    except (ValueError, KeyError, TypeError):
        return None
    return action if action in ACTIONS else None


def fingerprint(folder):
    """Change when an update brings a new version of Odysseus Companion itself."""
    digest = hashlib.sha256()
    for path in sorted([*folder.glob("laptop_meter*.py"), folder / "companion_updates.py"]):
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
            self._run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError:
            return
        if action == "check":
            return
        # Clicks made while Odysseus was being changed were meant for the old version.
        take_request(self.request)
        self.restart_when_changed()

    def restart_when_changed(self):
        try:
            current = fingerprint(self.scripts)
        except OSError:
            return
        if current != self._fingerprint:
            self._fingerprint = current
            if starts(self.scripts / "laptop_meter.py"):
                self.on_new_version()
