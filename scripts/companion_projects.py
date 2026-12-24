"""Odysseus Companion: notifications about threads, and keeping the laptop awake.

Odysseus writes in a file in the data folder which threads need the user and how many
are working (src/project_threads/laptop.py). This part reads it on Windows. It writes
back only whether the laptop is kept awake, for the settings page.
"""

import ctypes
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlencode
from xml.sax.saxutils import escape, quoteattr

STATE_FILE = "laptop-projects.json"
ANSWER_FILE = "laptop-projects-companion.json"
LOOK_SECONDS = 2
# Odysseus writes at least every 10 seconds. After this long it is not running.
STALE_SECONDS = 30
# Odysseus is really down after this many looks in a row. Looks and not minutes, because a laptop that sleeps does not look.
DOWN_LOOKS = 150
SETTINGS_FILE = "laptop-projects-settings.json"
UPDATE_FILE = "odysseus-update.json"
# At the start only news that is still fresh is shown.
FRESH_SECONDS = 120
APP_ID = "Odysseus.Companion"
APP_KEY = rf"Software\Classes\AppUserModelId\{APP_ID}"
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
CREATE_NO_WINDOW = 0x08000000

# The text goes in through the environment, so nothing in a title can become a command.
SHOW_TOAST = """
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($env:ODYSSEUS_TOAST)
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
$toast.Tag = $env:ODYSSEUS_TOAST_TAG
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:ODYSSEUS_TOAST_APP).Show($toast)
"""


class PowerStatus(ctypes.Structure):
    _fields_ = [
        ("ac_line", ctypes.c_ubyte),
        ("battery_flag", ctypes.c_ubyte),
        ("battery_percent", ctypes.c_ubyte),
        ("saver", ctypes.c_ubyte),
        ("battery_seconds", ctypes.c_uint32),
        ("battery_full_seconds", ctypes.c_uint32),
    ]


def is_plugged_in():
    status = PowerStatus()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return False
    return status.ac_line == 1


def set_awake(awake):
    """Windows ties this to the calling thread and forgets it when that thread ends."""
    function = ctypes.windll.kernel32.SetThreadExecutionState
    function.argtypes = [ctypes.c_uint32]
    function.restype = ctypes.c_uint32
    if not function(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if awake else 0)):
        raise OSError("SetThreadExecutionState failed")


def register_app(icon):
    """Give the notifications the name and icon of Odysseus instead of those of PowerShell."""
    import winreg

    folder = Path(os.environ["LOCALAPPDATA"]) / "Odysseus"
    folder.mkdir(parents=True, exist_ok=True)
    copy = folder / "notification-icon.png"
    shutil.copyfile(icon, copy)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, APP_KEY) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "Odysseus")
        winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(copy))


def plain(text):
    """Drop characters that XML does not allow."""
    return "".join(c for c in str(text) if c in "\t\n" or " " <= c < "\ud800" or "\ue000" <= c <= "\ufffd" or c > "\uffff")


def toast_xml(item, url):
    link = url
    if item.get("project_id"):
        link += "/?" + urlencode({"project": item["project_id"], "thread": item["chat_id"]})
    elif item.get("problem_id"):
        link += "/?" + urlencode({"problem": item["problem_id"]})
    lines = [item["title"], item["why"]]
    if item.get("project"):
        lines.append(f"Project: {item['project']}")
    texts = "".join(f"<text>{escape(plain(line))}</text>" for line in lines)
    button = "Open thread" if item.get("chat_id") else "See the problem" if item.get("problem_id") else "Open Odysseus"
    return (
        f'<toast activationType="protocol" launch={quoteattr(link)}>'
        f'<visual><binding template="ToastGeneric">{texts}</binding></visual>'
        f'<actions><action content="{button}" activationType="protocol" arguments={quoteattr(link)}/></actions>'
        "</toast>"
    )


def show_toast(item, url):
    root = os.environ.get("SystemRoot", r"C:\Windows")
    powershell = rf"{root}\System32\WindowsPowerShell\v1.0\powershell.exe"
    environment = {
        **os.environ,
        "ODYSSEUS_TOAST": toast_xml(item, url),
        "ODYSSEUS_TOAST_TAG": item.get("chat_id") or (f"problem-{item['problem_id']}" if item.get("problem_id") else "test"),
        "ODYSSEUS_TOAST_APP": APP_ID,
    }
    subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", SHOW_TOAST],
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
        creationflags=CREATE_NO_WINDOW,
    )


class Projects:
    def __init__(self, data, url, show=show_toast, awake=set_awake, plugged_in=is_plugged_in,
                 clock=time.monotonic):
        self._state_path = Path(data) / STATE_FILE
        self._answer_path = Path(data) / ANSWER_FILE
        self._url = url.rstrip("/")
        self._show = show
        self._set_awake = awake
        self._plugged_in = plugged_in
        self._clock = clock
        self._beat = None
        self._alive_at = None
        self._last_news = None
        self._awake = False
        self._answer = None
        self._down = 0
        self.note = ""

    def start(self):
        threading.Thread(target=self.watch, daemon=True).start()

    def watch(self):
        try:
            register_app(Path(__file__).resolve().parents[1] / "static" / "icons" / "icon-192.png")
        except OSError:
            # Only the name and the icon are missing then.
            pass
        while True:
            try:
                self.look()
            except Exception:
                # One bad round must not end the notifications; the next round tries again.
                pass
            time.sleep(LOOK_SECONDS)

    def _read(self):
        """The state of Odysseus, or None when it is not running."""
        try:
            state = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = None
        if isinstance(state, dict):
            beat = state.get("beat")
            # The clocks of Windows and WSL can differ, so only a change counts.
            if self._beat is not None and beat != self._beat:
                self._alive_at = self._clock()
            self._beat = beat
        alive = self._alive_at is not None and self._clock() - self._alive_at <= STALE_SECONDS
        return state if alive and isinstance(state, dict) else None

    def look(self):
        state = self._read()
        self._keep_awake(state or {})
        if state:
            self._down = 0
            self._tell(state)
        else:
            self._look_down()

    def _file(self, name):
        try:
            found = json.loads(self._state_path.with_name(name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def _look_down(self):
        """Odysseus cannot say itself that it is down, so that is done here, once."""
        if self._down >= DOWN_LOOKS:
            return
        if (self._file(UPDATE_FILE).get("run") or {}).get("status") == "running":
            self._down = 0
            return
        self._down += 1
        if self._down == DOWN_LOOKS and self._file(SETTINGS_FILE).get("notify") is not False:
            why = "Look in Docker Desktop if its containers are running, or restart the laptop."
            try:
                self._show({"title": "Odysseus does not answer", "why": why}, self._url)
            except (OSError, subprocess.SubprocessError):
                pass

    def _keep_awake(self, state):
        working = state.get("working") or 0
        plugged_in = self._plugged_in()
        wanted = bool(working and state.get("keep_awake") and plugged_in)
        if wanted != self._awake:
            self._set_awake(wanted)
            self._awake = wanted
        threads = "1 thread is working" if working == 1 else f"{working} threads are working"
        self.note = f"Staying awake, {threads}" if wanted else ""
        answer = {"awake": wanted, "plugged_in": plugged_in}
        if answer != self._answer:
            temporary = self._answer_path.with_name(self._answer_path.name + ".tmp")
            try:
                temporary.write_text(json.dumps(answer), encoding="utf-8")
                os.replace(temporary, self._answer_path)
            except OSError:
                return
            self._answer = answer

    def _tell(self, state):
        news = state.get("news") or []
        if self._last_news is None:
            old = [item["id"] for item in news if state["beat"] - item["at"] > FRESH_SECONDS]
            self._last_news = max(old, default=0)
        for item in news:
            if item["id"] > self._last_news:
                # First remember it, so a notification that fails is not tried for ever.
                self._last_news = item["id"]
                try:
                    self._show(item, self._url)
                except (OSError, subprocess.SubprocessError):
                    pass
