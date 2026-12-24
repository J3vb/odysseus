"""Odysseus Companion: see which programs run on the laptop and what they use. Only for Windows.

One question to Windows gives every process with its memory, processor time and parent, also those
of the system. The graphics figures come from the counters that Task Manager shows. The page only
gets names and numbers: a command line can hold a password, so it never leaves this file.
"""

import contextlib
import ctypes
import json
import os
import re
import struct
import threading
import time
from pathlib import Path

import companion_gpu
from companion_models import read_json, write_json

LOOK_SECONDS = 3
FILE = "laptop-programs.json"
MB = 1 << 20
SMALL_BYTES = 100 * MB
SMALL_PERCENT = 2
MOST_SMALL = 200
CHAIN_LENGTH = 6
# Windows counts in steps of 100 nanoseconds, from the year 1601.
TICKS = 10_000_000
EPOCH = 11_644_473_600
ENGINE_COUNTER = r"\GPU Engine(*)\Utilization Percentage"
ENGINE = re.compile(r"pid_(\d+)_.*?(luid_.*)")
PDH_FMT_DOUBLE = 0x200
PDH_MORE_DATA = 0x800007D2
TOO_SMALL = 0xC0000004
LIMITED = 0x1000
COMMAND_LINE = 60

LINUX = {"vmmemwsl", "vmmem", "wsl", "wslservice", "wslhost", "wslrelay", "docker desktop", "docker", "com.docker.backend",
         "com.docker.build", "com.docker.service", "docker-sandbox"}  # fmt: skip
# Everything on the desktop starts from these, so they say nothing about who started a program.
STARTERS = {"explorer", "services", "svchost", "wininit", "winlogon", "userinit", "sihost", "system", "taskhostw", "runtimebroker"}
# Programs that call themselves something else than people do.
NAMES = {
    "bash": "Bash", "chrome": "Chrome", "claude": "Claude", "cmd": "Command Prompt", "code": "Visual Studio Code",
    "msedge": "Edge", "node": "Node.js", "powershell": "PowerShell", "pwsh": "PowerShell", "python": "Python",
    "pythonw": "Python", "unrealeditor": "Unreal Editor", "unrealeditor-cmd": "Unreal Editor",
}  # fmt: skip
# Our own scripts, which run in the Python of the laptop.
OURS = {"companion_voice_engine.py": "voice", "companion_pictures_engine.py": "pictures", "laptop_meter.py": "companion"}
PROJECT = re.compile(r"([^\\/\"]+)\.uproject\b", re.IGNORECASE)


class CounterValue(ctypes.Structure):
    _fields_ = [("status", ctypes.c_uint32), ("value", ctypes.c_double)]


class CounterItem(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("value", CounterValue)]


class Text(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint16), ("room", ctypes.c_uint16), ("text", ctypes.c_void_p)]


# Asking Windows


def parse_processes(content, address):
    """Read the list Windows gives. address is where content stood in memory, because names are pointers into it."""
    found, start = [], 0
    while True:
        following, _, memory = struct.unpack_from("<IIq", content, start)
        created, user, kernel = struct.unpack_from("<qqq", content, start + 32)
        length, _, _, pointer = struct.unpack_from("<HHIQ", content, start + 56)
        pid, parent = struct.unpack_from("<QQ", content, start + 80)
        place = pointer - address
        name = content[place : place + length].decode("utf-16-le", errors="replace") if pointer else ""
        # Process 0 is the time in which nothing runs.
        if pid:
            found.append(
                {"pid": pid, "parent": parent, "name": name, "memory": max(0, memory), "created": created, "busy": user + kernel}
            )
        if not following:
            return found
        start += following


def read_processes():
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtQuerySystemInformation.restype = ctypes.c_uint32
    ntdll.NtQuerySystemInformation.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    size = MB
    for _ in range(8):
        room, needed = ctypes.create_string_buffer(size), ctypes.c_uint32(0)
        status = ntdll.NtQuerySystemInformation(5, room, size, ctypes.byref(needed))
        if status == 0:
            return parse_processes(room.raw, ctypes.addressof(room))
        if status != TOO_SMALL:
            break
        size = max(size * 2, needed.value + MB)
    raise OSError("Windows did not tell which programs run")


@contextlib.contextmanager
def opened(pid):
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(LIMITED, False, pid)
    try:
        yield handle
    finally:
        if handle:
            kernel32.CloseHandle(handle)


def path_of(handle):
    ask = ctypes.WinDLL("kernel32").QueryFullProcessImageNameW
    ask.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_void_p]
    size, name = ctypes.c_uint32(2048), ctypes.create_unicode_buffer(2048)
    return name.value if ask(handle, 0, name, ctypes.byref(size)) else ""


def command_of(handle):
    ask = ctypes.WinDLL("ntdll").NtQueryInformationProcess
    ask.restype = ctypes.c_uint32
    ask.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    room = ctypes.create_string_buffer(ctypes.sizeof(Text) + 70_000)
    if ask(handle, COMMAND_LINE, room, len(room), ctypes.byref(ctypes.c_uint32(0))):
        return ""
    text = Text.from_buffer(room)
    return ctypes.wstring_at(text.text, text.length // 2) if text.text else ""


def description_of(path):
    """The name a program gives itself, as Task Manager shows it."""
    version = ctypes.WinDLL("version")
    version.GetFileVersionInfoSizeW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p]
    version.GetFileVersionInfoW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    version.VerQueryValueW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p]
    size = version.GetFileVersionInfoSizeW(path, None)
    if not size:
        return ""
    room = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(path, 0, size, room):
        return ""
    value, length = ctypes.c_void_p(), ctypes.c_uint32(0)
    if not version.VerQueryValueW(room, r"\VarFileInfo\Translation", ctypes.byref(value), ctypes.byref(length)) or length.value < 4:
        return ""
    language, table = struct.unpack("<HH", ctypes.string_at(value.value, 4))
    where = rf"\StringFileInfo\{language:04x}{table:04x}\FileDescription"
    if not version.VerQueryValueW(room, where, ctypes.byref(value), ctypes.byref(length)) or not length.value:
        return ""
    return ctypes.wstring_at(value.value).strip()


def look_up(pid):
    """What Windows tells about one process. Nothing about the protected ones of the system."""
    with opened(pid) as handle:
        if not handle:
            return {"path": "", "command": "", "description": ""}
        path = path_of(handle)
        return {"path": path, "command": command_of(handle), "description": description_of(path) if path else ""}


def with_window():
    """The process numbers that show a window."""
    user32, found = ctypes.WinDLL("user32"), set()
    user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    def each(window, _):
        if user32.IsWindowVisible(window):
            pid = ctypes.c_uint32(0)
            user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
            found.add(pid.value)
        return 1

    user32.EnumWindows.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.EnumWindows(ctypes.cast(each, ctypes.c_void_p), None)
    return found


class GpuLoad:
    """How busy each process keeps the graphics chip. Windows needs two looks to know that."""

    def __init__(self):
        self._pdh = ctypes.WinDLL("pdh")
        for name in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData", "PdhGetFormattedCounterArrayW"):
            getattr(self._pdh, name).restype = ctypes.c_uint32
        self._query, self._counter = ctypes.c_void_p(), ctypes.c_void_p()
        if self._pdh.PdhOpenQueryW(None, None, ctypes.byref(self._query)) or self._pdh.PdhAddEnglishCounterW(
            self._query, ENGINE_COUNTER, None, ctypes.byref(self._counter)
        ):
            raise OSError("Windows does not count the use of the graphics chip")
        self._pdh.PdhCollectQueryData(self._query)

    def read(self):
        if self._pdh.PdhCollectQueryData(self._query):
            return {}
        length, count = ctypes.c_uint32(0), ctypes.c_uint32(0)
        ask = (self._counter, PDH_FMT_DOUBLE, ctypes.byref(length), ctypes.byref(count))
        if self._pdh.PdhGetFormattedCounterArrayW(*ask, None) != PDH_MORE_DATA:
            return {}
        room = ctypes.create_string_buffer(length.value)
        if self._pdh.PdhGetFormattedCounterArrayW(*ask, room):
            return {}
        items = ctypes.cast(room, ctypes.POINTER(CounterItem))
        return busiest((items[index].name, items[index].value.value) for index in range(count.value))


def busiest(items):
    """A chip has engines that work side by side. Like Task Manager, count the busiest one of each process."""
    engines = {}
    for name, value in items:
        if match := ENGINE.match(name or ""):
            engine = (int(match[1]), match[2])
            engines[engine] = engines.get(engine, 0) + max(0, value)
    found = {}
    for (pid, _), value in engines.items():
        found[pid] = max(found.get(pid, 0), value)
    return found


# Making sense of it


def stem(name):
    return name[:-4] if name.lower().endswith(".exe") else name


def inside(path, folder):
    return path.lower().replace("/", "\\").startswith(folder.lower().replace("/", "\\").rstrip("\\") + "\\")


class Programs:
    def __init__(self, data, local=None, windows=None, own=None, ask=look_up):
        self._data = Path(data)
        self._local = str(local or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Odysseus")
        self._hermes = str(Path(self._local).with_name("hermes"))
        self._windows = str(windows or os.environ.get("SYSTEMROOT", r"C:\Windows"))
        self._own = own or os.getpid()
        self._ask = ask
        # Also the parents that are gone, as long as something they started still runs.
        self._known = {}
        self._before = {}

    def _remember(self, processes):
        """Look up what is new and forget what no running process comes from any more."""
        alive = {}
        for process in processes:
            key = (process["pid"], process["created"])
            alive[key] = process
            if key not in self._known:
                self._known[key] = {"name": stem(process["name"]).lower(), "created": process["created"], **self._ask(process["pid"])}
                self._known[key]["title"] = self._title(process, self._known[key])
        latest = {}
        for key in self._known:
            if key[1] > latest.get(key[0], (0, -1))[1]:
                latest[key[0]] = key
        for key, process in alive.items():
            if "parent" not in self._known[key]:
                parent = latest.get(process["parent"])
                # Windows gives the number of a parent that is gone to another process later on.
                self._known[key]["parent"] = parent if parent and parent != key and parent[1] <= key[1] else None
        needed = set()
        for key in alive:
            while key and key in self._known and key not in needed:
                needed.add(key)
                key = self._known[key]["parent"]
        self._known = {key: value for key, value in self._known.items() if key in needed}
        return alive

    def _title(self, process, about):
        name = stem(process["name"])
        if inside(about["path"], self._hermes):
            return "Hermes"
        return NAMES.get(name.lower()) or about["description"][:80] or name or "Unknown program"

    def _line(self, key):
        """The process with what started it, from the first program to itself."""
        line, seen = [], set()
        while key and key in self._known and key not in seen:
            about = self._known[key]
            if line and about["name"] in STARTERS:
                break
            seen.add(key)
            line.append(about)
            key = about["parent"]
        return line[::-1]

    def _place(self, key, line):
        """Return the group and row of a process."""
        about = self._known[key]
        name, path, command = about["name"], about["path"], about["command"].lower()
        if name.startswith("python"):
            for script, row in OURS.items():
                if script in command:
                    return "odysseus", row
        if path and inside(path, self._local):
            return "odysseus", "models" if name == "llama-server" else "companion"
        if name in LINUX:
            return "odysseus", "linux"
        if key[0] == self._own:
            return "odysseus", "companion"
        if any(self._is_claude(part) for part in line):
            return "claude", "Claude" if self._is_claude(about) else self._row(about)
        if not path or inside(path, self._windows):
            return "windows", ""
        return "other", self._row(about)

    @staticmethod
    def _is_claude(about):
        return about["name"] == "claude" or (about["name"] == "node" and "claude-code" in about["command"].lower())

    @staticmethod
    def _row(about):
        project = PROJECT.search(about["command"])
        return f"{about['title']}\n{project[1].strip()}" if project else about["title"]

    def look(self, processes, now, cores, gpu_memory, gpu_load, windows):
        """Add the processes up to programs, and the programs to Odysseus, Claude, the others and Windows."""
        alive = self._remember(processes)
        busy = {key: process["busy"] for key, process in alive.items()}
        before, passed = self._before.get("busy", {}), now - self._before.get("at", now)
        self._before = {"busy": busy, "at": now}
        groups = {name: {} for name in ("odysseus", "claude", "other", "windows")}
        for key, process in alive.items():
            line = self._line(key)
            group, row = self._place(key, line)
            ticks = max(0, busy[key] - before[key]) if key in before else 0
            program = groups[group].setdefault(
                row, {"memory": 0, "gpu_memory": 0, "cpu": 0, "gpu": 0, "processes": 0, "window": False, "biggest": (-1, None)}
            )
            program["memory"] += process["memory"]
            program["gpu_memory"] += gpu_memory.get(key[0], 0)
            program["cpu"] += 100 * ticks / TICKS / passed / cores if passed > 0 else 0
            program["gpu"] += gpu_load.get(key[0], 0)
            program["processes"] += 1
            program["window"] |= key[0] in windows
            program["biggest"] = max(program["biggest"], (process["memory"], key), key=lambda item: item[0])
        return [self._group(name, rows) for name, rows in groups.items()]

    def _group(self, group, rows):
        total = {name: sum(row[name] for row in rows.values()) for name in ("memory", "gpu_memory", "cpu", "gpu")}
        result = {"id": group, **self._numbers(total), "programs": [], "small": []}
        if group == "windows":
            return result
        for name, row in sorted(rows.items(), key=lambda item: -(item[1]["memory"] + item[1]["gpu_memory"])):
            title, _, project = name.partition("\n")
            program = {"name": title, **self._numbers(row), "processes": row["processes"]}
            big = max(row["memory"], row["gpu_memory"]) >= SMALL_BYTES or max(row["cpu"], row["gpu"]) >= SMALL_PERCENT
            if group == "odysseus":
                result["programs"].append(program)
            elif not big:
                result["small"].append(program)
            else:
                key = row["biggest"][1]
                line = [about["title"] for about in self._line(key)]
                chain = [step for index, step in enumerate(line) if index == 0 or step != line[index - 1]]
                program |= {
                    "project": project,
                    "window": row["window"],
                    "chain": chain[-CHAIN_LENGTH:] if len(chain) > 1 else [],
                    "started": round(key[1] / TICKS - EPOCH),
                }
                result["programs"].append(program)
        result["small"] = result["small"][:MOST_SMALL]
        return result

    @staticmethod
    def _numbers(row):
        return {
            "memory": row["memory"], "gpu_memory": row["gpu_memory"],
            "cpu": round(row["cpu"], 1), "gpu": round(min(100, row["gpu"]), 1),
        }  # fmt: skip

    def loaded_models(self):
        models = read_json(self._data / "laptop-models" / "state.json", {}).get("models", [])
        return [model["id"] for model in models if model.get("status") in ("loading", "loaded")]

    def measure(self, load):
        try:
            gpu_memory = companion_gpu.read_processes() or {}
        except (OSError, ValueError):
            gpu_memory = {}
        groups = self.look(
            read_processes(), time.monotonic(), os.cpu_count() or 1, gpu_memory, load.read() if load else {}, with_window()
        )
        return {"time": round(time.time(), 1), "models": self.loaded_models(), "groups": groups}

    def watch(self):
        try:
            load = GpuLoad()
        except (OSError, AttributeError):
            load = None
        while True:
            try:
                write_json(self._data / FILE, self.measure(load))
            except (OSError, ValueError, AttributeError, struct.error):
                # The page then says that this is not up to date.
                pass
            time.sleep(LOOK_SECONDS)

    def run(self):
        threading.Thread(target=self.watch, daemon=True).start()


if __name__ == "__main__":
    # Shows what the page would get, without writing anything.
    programs, chip = Programs(Path(__file__).resolve().parents[1] / "data"), GpuLoad()
    programs.measure(chip)
    time.sleep(LOOK_SECONDS)
    print(json.dumps(programs.measure(chip), indent=1))
