"""Odysseus Companion: keep local models on this laptop and run them with llama.cpp.

Odysseus runs in Docker and cannot reach the GPU. This part runs on Windows. The page
leaves requests as files in data/laptop-models/requests, this program does the work and
writes what is going on to data/laptop-models/state.json. A request can only name one of
the actions in Models.perform, a Hugging Face model and a model that is already here.
"""

import configparser
import ctypes
import json
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import companion_gpu
from companion_downloads import (
    Cancelled,
    DownloadError,
    Progress,
    download,
    engine_files,
    model_files,
)
from companion_gguf import CONTEXTS, GB, OVERHEAD_BYTES, context_choices, context_size, needs, overhead
from companion_power import Power
from laptop_meter import MemoryStatus

PORT = 18460
LOOK_SECONDS = 1
GPU_SECONDS = 5
START_SECONDS = 60
STOP_SECONDS = 20
IDLE_SECONDS = 15 * 60
MOST_MODELS = 4
SPARE_BYTES = 5 * 1000**3
KEEP_ENGINES = 2
CREATE_NO_WINDOW = 0x08000000
MODEL_ID = re.compile(r"[A-Za-z0-9][\w.-]{0,150}")
QUANT = re.compile(r"(?:UD-)?(?:IQ|Q)\d(?:_[A-Z0-9]+)*|MXFP4|BF16|F16|F32", re.IGNORECASE)
SPLIT = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)
KEY = re.compile(r"[\w-]{20,200}")
# llama.cpp crashes on start when a variable such as OPENAI_API_KEY exists.
SECRET_VARIABLE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)$", re.IGNORECASE)
RUNTIME = ("msvcp140*.dll", "vcruntime140*.dll", "concrt140.dll", "vccorlib140.dll")
RUNTIME_PAGE = "https://aka.ms/vs/17/release/vc_redist.arm64.exe"
IN_MEMORY = ("loaded", "loading")
OPTIONS = {"cache-type-k": "q8_0", "cache-type-v": "q8_0", "flash-attn": "on"}
# How many MiB of old conversations each model keeps in normal memory: what llama.cpp does by itself, and less when memory
# is short. A model such as Qwen4 can only go on from a checkpoint, and one of those takes 68 MB there. So with less memory
# there are fewer of them, else one conversation fills it all and chats that take turns are read again from the start.
CACHES = (8192, 6144, 4096, 2048)
MIB_PER_CHECKPOINT = 256
SLOT_TRIES = 5
GPU_FREE = re.compile(r"\(\d+ MiB, (\d+) MiB free\)")
# What Hermes found to work well for a model is worth keeping. Paths and sizes are not.
HERMES_OPTIONS = {
    "spec-type",
    "spec-draft-n-max",
    "spec-draft-backend-sampling",
    "backend-sampling",
    "lazy-mode",
    "top-k",
    "top-p",
    "min-p",
    "temp",
}


class ModelError(Exception):
    """Says in plain words why something could not be done."""


def write_json(path, content):
    temporary = path.with_name(path.name + ".tmp")
    for _ in range(5):
        try:
            temporary.write_text(json.dumps(content, indent=1), encoding="utf-8")
            os.replace(temporary, path)
            return
        except OSError:
            # Odysseus can be reading the file at this moment.
            time.sleep(0.05)


def _write_text_atomic(path, content):
    temporary = path.with_name(path.name + ".tmp")
    for _ in range(5):
        try:
            temporary.write_text(content, encoding="utf-8")
            os.replace(temporary, path)
            return
        except OSError:
            time.sleep(0.05)


def _read_log_tail(path, max_bytes):
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            if size > max_bytes:
                fh.seek(size - max_bytes)
            else:
                fh.seek(0)
            raw = fh.read()
    except OSError:
        return ""
    return raw.decode("utf-8", errors="replace")


def read_json(path, fallback):
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback
    return content if isinstance(content, type(fallback)) else fallback


def is_projector(name):
    return Path(name).name.lower().startswith("mmproj")


def model_id(files):
    """Name a model after its file, because one repo holds many versions."""
    main = next((Path(name).name for name in files if not is_projector(name)), "")
    return SPLIT.sub("", main).removesuffix(".gguf").replace("+", "-")


def quant_of(name):
    found = QUANT.findall(name)
    return found[-1].upper() if found else ""


def free_memory():
    """Return what Windows can still hand out; graphics memory comes out of this too."""
    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("Windows did not say how much memory is free")
    return status.available_page_file


def free_ram():
    """Return the normal memory that is free. The memory that was given to the GPU is not in it."""
    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("Windows did not say how much memory is free")
    return status.available_physical


def cache_size(room):
    """Return the MiB for old conversations. The conversations that are busy take about as much again."""
    return next((size for size in CACHES if 2 * (size << 20) <= room), CACHES[-1])


def safe_environment():
    return {name: value for name, value in os.environ.items() if not SECRET_VARIABLE.search(name)}


def port_answers(port):
    with socket.socket() as probe:
        probe.settimeout(0.3)
        return probe.connect_ex(("127.0.0.1", port)) == 0


class Library:
    """The models in our own folder and what is known about them."""

    def __init__(self, folder):
        self.folder = folder / "models"
        self.folder.mkdir(parents=True, exist_ok=True)
        self._path = folder / "models.json"
        self._lock = threading.Lock()
        self._models = read_json(self._path, {})

    def all(self):
        with self._lock:
            return {name: dict(entry) for name, entry in self._models.items()}

    def put(self, name, entry):
        with self._lock:
            self._models[name] = entry
            write_json(self._path, self._models)

    def change(self, name, **values):
        with self._lock:
            if name in self._models:
                self._models[name].update(values)
                write_json(self._path, self._models)

    def place(self, name):
        if not MODEL_ID.fullmatch(name):
            raise ModelError("This is not a valid model.")
        return self.folder / name

    def remove(self, name):
        shutil.rmtree(self.place(name), ignore_errors=True)
        with self._lock:
            self._models.pop(name, None)
            write_json(self._path, self._models)

    def ready(self):
        return {name: entry for name, entry in self.all().items() if entry["status"] == "ready"}

    def paths(self, name, entry):
        """Return the file llama.cpp must open and the one for reading images."""
        files = sorted(self.place(name) / Path(file["name"]).name for file in entry["files"])
        main = next(file for file in files if not is_projector(file.name))
        return main, next((file for file in files if is_projector(file.name)), None)

    def need(self, name, entry):
        """Return the memory this model needs, read once from its files."""
        if "need" not in entry:
            main, _ = self.paths(name, entry)
            files = [main.parent / Path(file["name"]).name for file in entry["files"]]
            entry["need"] = needs([file for file in files if not is_projector(file.name)])
            self.change(name, need=entry["need"])
        extra = sum(file["size"] for file in entry["files"] if is_projector(file["name"]))
        return entry["need"], extra

    def memory(self, name, entry):
        """Estimate what this model takes in memory, or None when its files are unreadable."""
        try:
            need, extra = self.need(name, entry)
        except (OSError, ValueError, TypeError, StopIteration):
            return None
        context = entry.get("context") or CONTEXTS[-1]
        fixed = need["resident"] + extra + overhead(need["resident"])
        return round(fixed + context * need["per_token"])

    def least(self, name, entry):
        """Estimate what this model takes at the very least, with a short conversation."""
        return self.memory(name, {**entry, "context": CONTEXTS[-1]})

    def set_context(self, name, entry, room):
        need, extra = self.need(name, entry)
        chosen = entry.get("chosen", 0)
        entry["context"] = context_size(need, extra, room, chosen)
        self.change(name, context=entry["context"], used=chosen)

    def contexts(self, name, entry, room):
        """Return what a person can choose for the length of the conversation, for the page."""
        try:
            need, extra = self.need(name, entry)
        except (OSError, ValueError, TypeError, StopIteration):
            return []
        return context_choices(need, extra, room)

    def presets(self, room):
        lines = []
        for name, entry in sorted(self.ready().items()):
            main, projector = self.paths(name, entry)
            options = {**OPTIONS}
            try:
                if not entry.get("context"):
                    self.set_context(name, entry, room)
                options["ctx-size"] = entry["context"]
                if entry["need"]["drafts"]:
                    options["spec-type"] = "draft-mtp"
                    # llama.cpp guesses 3 words ahead by itself. For Qwen4 that is slower than 2:
                    # https://unsloth.ai/docs/models/qwen4
                    options["spec-draft-n-max"] = 2
            except (OSError, ValueError, TypeError):
                options["ctx-size"] = CONTEXTS[-1]
            # A model that was loaded before this was measured keeps what it has.
            options["cache-ram"] = entry.get("cache", CACHES[-1])
            options["ctx-checkpoints"] = options["cache-ram"] // MIB_PER_CHECKPOINT
            options.update(entry.get("options", {}))
            lines += [f"[{name}]", f"model = {main}"]
            if projector:
                lines.append(f"mmproj = {projector}")
            lines += [f"{key} = {value}" for key, value in options.items()]
            lines.append("")
        return "\n".join(lines)


class Engine:
    """The official llama.cpp server for this laptop."""

    def __init__(self, folder, runtimes=()):
        self.folder = folder / "engine"
        self.folder.mkdir(parents=True, exist_ok=True)
        self._runtimes = runtimes

    def builds(self):
        """List the installed build numbers, newest first."""
        found = [
            int(path.name)
            for path in self.folder.iterdir()
            if path.name.isdigit() and self.program(path.name).is_file()
        ]
        return sorted(found, reverse=True)

    def program(self, build):
        return self.folder / str(build) / "llama-server.exe"

    def gpu_free(self, build):
        """Return the MiB llama.cpp thinks the GPU has free, or None when it does not say."""
        program = self.program(build)
        try:
            answer = subprocess.run(
                [str(program), "--list-devices"],
                cwd=program.parent,
                env=safe_environment(),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=START_SECONDS,
                creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        found = GPU_FREE.findall(answer.stdout.decode("utf-8", "replace"))
        return max(map(int, found), default=None)

    def install(self, on_change, cancelled):
        build, files = engine_files()
        if build in self.builds():
            return build
        progress = Progress(sum(file["size"] for file in files), on_change)
        unpacked = self.folder / f"{build}.new"
        shutil.rmtree(unpacked, ignore_errors=True)
        before = 0
        for file in files:
            archive = self.folder / file["name"]
            download(file, archive, lambda done, start=before: progress.report(start + done), cancelled)
            with zipfile.ZipFile(archive) as content:
                content.extractall(unpacked)
            before += file["size"]
        program = next(unpacked.rglob("llama-server.exe"), None)
        if not program:
            raise ModelError("The llama.cpp download has no server in it.")
        # One folder with everything, because Windows looks for libraries next to a program.
        for path in list(unpacked.rglob("*")):
            if path.is_file() and path.parent != program.parent:
                os.replace(path, program.parent / path.name)
        self._add_runtime(program.parent)
        program.parent.replace(self.folder / str(build))
        shutil.rmtree(unpacked, ignore_errors=True)
        for file in files:
            (self.folder / file["name"]).unlink(missing_ok=True)
        return build

    def _add_runtime(self, place):
        """Add the Microsoft libraries llama.cpp needs when Windows does not have them."""
        system = Path(os.environ.get("SYSTEMROOT", "C:/Windows")) / "System32"
        if (system / "msvcp140.dll").exists():
            return
        for folder in self._runtimes:
            for pattern in RUNTIME:
                for path in folder.rglob(pattern):
                    if not (place / path.name).exists():
                        shutil.copy2(path, place / path.name)
        if not (place / "msvcp140.dll").exists():
            raise ModelError(f"First install the Microsoft C++ files for ARM64: {RUNTIME_PAGE}")

    def remove(self, build):
        shutil.rmtree(self.folder / str(build), ignore_errors=True)


def process_program(pid):
    """Return which program has this process number, or None."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        size = ctypes.c_uint32(1024)
        name = ctypes.create_unicode_buffer(size.value)
        found = kernel32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size))
        return Path(name.value) if found else None
    finally:
        kernel32.CloseHandle(handle)


def last_error(log):
    """Return the last line of a log that tells what went wrong."""
    try:
        lines = log.read_text(encoding="utf-8", errors="replace")[-20_000:].splitlines()
    except OSError:
        return ""
    wrong = [line.strip() for line in lines if re.search(r"error|fail|unable|out of memory", line, re.I)]
    return f"Its log says: {wrong[-1][:300]}" if wrong else ""


class Server:
    """One llama.cpp server that loads and swaps the models itself.

    It keeps running when Odysseus Companion restarts for an update of its own.
    """

    def __init__(self, folder, engine, key, program_of=process_program):
        self._folder = folder
        self._engine = engine
        self._key = key
        self._program_of = program_of
        self._pid_path = folder / "server.json"
        self.presets = folder / "presets.ini"
        self.log = folder / "server.log"

    def _call(self, path, body=None, timeout=5):
        request = urllib.request.Request(
            f"http://127.0.0.1:{PORT}{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as answer:
                return json.load(answer)
        except urllib.error.HTTPError as error:
            try:
                reason = json.load(error)["error"]["message"]
            except (OSError, ValueError, KeyError, TypeError):
                reason = f"error {error.code}"
            raise ModelError(f"llama.cpp says: {reason}") from error

    def pid(self):
        """Return the process number, but only while it really is our server."""
        known = read_json(self._pid_path, {})
        if not known:
            return None
        program = self._program_of(known["pid"])
        return known["pid"] if program and program == Path(known["program"]) else None

    def build(self):
        return read_json(self._pid_path, {}).get("build")

    def models(self):
        """Return the state llama.cpp gives each model, or None when it does not answer."""
        try:
            data = self._call("/models").get("data", [])
        except (OSError, ValueError, ModelError):
            return None
        return {model["id"]: model.get("status") or {} for model in data}

    def slots(self, name):
        """Return how many conversations a loaded model holds and how long each can be, or None."""
        try:
            found = self._call(f"/slots?model={urllib.parse.quote(name)}&autoload=false")
            return {"count": len(found), "context": min(slot["n_ctx"] for slot in found)}
        except (OSError, ValueError, KeyError, TypeError, ModelError):
            return None

    def start(self, build, margin=None):
        if port_answers(PORT):
            raise ModelError(f"Another program uses port {PORT}.")
        program = self._engine.program(build)
        command = [str(program), "--host", "127.0.0.1", "--port", str(PORT)]
        command += ["--models-preset", str(self.presets), "--no-ui"]
        if margin is None:
            command += ["--models-max", "1"]
        else:
            command += ["--models-max", str(MOST_MODELS), "--models-memory-margin", str(margin)]
        command += ["--jinja", "--sleep-idle-seconds", str(IDLE_SECONDS)]
        # The file and not the command line, where every program could read the key.
        key_file = self._folder / "server.key"
        key_file.write_bytes(self._key.encode())
        command += ["--api-key-file", str(key_file)]
        # The reason of a crash is in the log of the time before.
        if self.log.exists() and self.log.stat().st_size:
            os.replace(self.log, self.log.with_name("server.previous.log"))
        try:
            with self.log.open("wb") as log:
                process = subprocess.Popen(
                    command,
                    cwd=program.parent,
                    env=safe_environment(),
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
        except OSError as error:
            raise ModelError(f"Windows did not start llama.cpp: {error.strerror}.") from error
        write_json(self._pid_path, {"pid": process.pid, "program": str(program), "build": build})
        until = time.monotonic() + START_SECONDS
        while time.monotonic() < until:
            if self.models() is not None:
                return
            if process.poll() is not None:
                break
            time.sleep(0.5)
        self.stop()
        said = last_error(self.log)
        raise ModelError(f"llama.cpp did not start. {said or 'See server.log in the Odysseus folder.'}")

    def stop(self):
        pid = self.pid()
        if pid:
            # The server runs each model in a process of its own; /T takes those along.
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
        self._pid_path.unlink(missing_ok=True)

    def reload(self):
        self._call("/models?reload=1", timeout=30)

    def load(self, name):
        self._call("/models/load", {"model": name}, timeout=30)

    def active(self):
        """Return the models that have a process of their own, asleep or not."""
        models = self.models() or {}
        return [name for name, status in models.items() if status.get("value") != "unloaded"]

    def unload(self, name):
        """Unload and wait until the memory is really free again."""
        self._call("/models/unload", {"model": name}, timeout=30)
        until = time.monotonic() + STOP_SECONDS
        while name in self.active():
            if time.monotonic() > until:
                raise ModelError("The model does not stop. Try again, or stop the models.")
            time.sleep(0.5)


def hermes_models(folder):
    """Find models Hermes already downloaded, so 32 GB does not have to come in twice."""
    paths = sorted(folder.rglob("*.gguf")) if folder.is_dir() else []
    found = {}
    for path in paths:
        if path.relative_to(folder).parts[0] != "assets" and not is_projector(path.name):
            found.setdefault(model_id([path.name]), []).append(path)
    for path in paths:
        # mmproj-Qwen4-35B-A3B-BF16.gguf belongs to Qwen4-35B-A3B-UD-IQ4_XS.
        family = QUANT.sub("", path.stem[len("mmproj") :]).strip("-_.").lower()
        for name, files in found.items():
            if is_projector(path.name) and family and name.lower().startswith(f"{family}-"):
                files.append(path)
    return found


def hermes_options(presets, name):
    """Read the settings Hermes uses for a model."""
    settings = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        settings.read_string(presets.read_text(encoding="utf-8"))
        found = dict(settings[name])
    except (OSError, ValueError, KeyError, configparser.Error):
        return {}
    return {key: value for key, value in found.items() if key in HERMES_OPTIONS}


class Models:
    def __init__(self, data, folder=None, hermes=None, server=None, memory=free_memory, ram=free_ram, power=None):
        local = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        self.folder = Path(folder or local / "Odysseus")
        self.folder.mkdir(parents=True, exist_ok=True)
        self.shared = Path(data) / "laptop-models"
        self.requests = self.shared / "requests"
        self.requests.mkdir(parents=True, exist_ok=True)
        self.hermes = Path(hermes or local / "hermes")
        self.library = Library(self.folder)
        self.engine = Engine(self.folder, [self.hermes / "tools"])
        self._key = self._read_key()
        self.server = server or Server(self.folder, self.engine, self._key)
        self._memory = memory
        self._ram = ram
        self._power = power or Power()
        self._slots = {}
        self._settings_path = self.folder / "settings.json"
        self._settings = read_json(self._settings_path, {})
        self._cancelled = set()
        self._fetching = None
        self._downloads = queue.Queue()
        self._engine_state = None
        self._error = ""
        self._notice = ""
        self._gpu_use = None
        self._busy = ""
        self._synced_log_stamp = None

    def _read_key(self):
        """Odysseus reads this key too, to talk to the server."""
        path = self.shared / "key"
        try:
            key = path.read_text(encoding="utf-8").strip()
        except OSError:
            key = ""
        if not KEY.fullmatch(key):
            key = secrets.token_urlsafe(32)
            path.write_text(key, encoding="utf-8")
        return key

    def _remember(self, **values):
        self._settings.update(values)
        write_json(self._settings_path, self._settings)

    # What the page sees

    def _room(self, statuses):
        """Return what one model could have with the others unloaded."""
        ready = self.library.ready()
        loaded = [name for name, status in statuses.items() if status.get("value") in IN_MEMORY and name in ready]
        return self._measure() + sum(self.library.memory(name, ready[name]) or 0 for name in loaded)

    def state(self):
        running = self.server.models() if self.server.pid() else None
        room = self._room(running or {})
        models = []
        for name, entry in sorted(self.library.all().items()):
            status, error = entry["status"], entry.get("error") or ""
            live = (running or {}).get(name, {})
            if status == "ready" and live.get("value") in (*IN_MEMORY, "sleeping"):
                status = live["value"]
            elif status == "ready" and live.get("failed"):
                error = "This model did not load. Most likely there is not enough free memory."
            is_active = status in (*IN_MEMORY, "sleeping")
            models.append(
                {
                    "id": name,
                    "quant": entry["quant"],
                    "size": sum(file["size"] for file in entry["files"]),
                    "status": status,
                    "error": error,
                    "memory": self.library.memory(name, entry) if entry["status"] == "ready" else None,
                    "least": self.library.least(name, entry) if entry["status"] == "ready" else None,
                    "context": entry.get("context"),
                    "chosen": entry.get("chosen", 0),
                    # A model in memory keeps its length until it loads again.
                    "again": is_active and entry.get("chosen", 0) != entry.get("used", 0),
                    "contexts": self.library.contexts(name, entry, room) if entry["status"] == "ready" else [],
                    "cache": self._cache_of(entry) if is_active else None,
                    "slots": self._slots_of(name, status),
                    "run": bool(entry.get("run")),
                    "images": any(is_projector(file["name"]) for file in entry["files"]),
                    "repo": entry["repo"],
                    "progress": entry.get("progress"),
                }
            )
        known = {model["id"] for model in models}
        return {
            "time": round(time.time(), 1),
            "server": self._busy or ("running" if running is not None else "stopped"),
            "error": self._error,
            "notice": self._notice,
            "build": self.server.build() or next(iter(self.engine.builds()), None),
            "engine": self._engine_state,
            "port": PORT,
            # For the speed test in Odysseus: the GPU is slow with the screen off or on battery.
            **self._power.state(),
            "gpu_use": self._gpu_use,
            "free_bytes": shutil.disk_usage(self.folder).free,
            "room_bytes": room,
            "models": models,
            "found": [
                {
                    "id": name,
                    "quant": quant_of(name),
                    "size": sum(path.stat().st_size for path in files),
                }
                for name, files in hermes_models(self.hermes / "models").items()
                if name not in known
            ],
        }

    def _sync_server_log(self):
        log_path = getattr(self.server, "log", None)
        if not log_path:
            return
        log_path = Path(log_path)
        prev_path = log_path.with_name("server.previous.log")

        def stat_of(path):
            try:
                st = path.stat()
                return (st.st_mtime_ns, st.st_size)
            except OSError:
                return None

        stamp = (stat_of(prev_path), stat_of(log_path))
        if stamp == (None, None) and self._synced_log_stamp is None:
            return
        target = self.shared / "server.log"
        if stamp == self._synced_log_stamp and target.exists():
            return

        prev_text = _read_log_tail(prev_path, 16_000) if stamp[0] is not None else ""
        curr_text = _read_log_tail(log_path, 64_000) if stamp[1] is not None else ""
        sections = []
        if prev_text:
            sections.append(f"=== Previous server.log ===\n{prev_text.rstrip()}")
        if curr_text or stamp[1] is not None:
            sections.append(f"=== Current server.log ===\n{curr_text}")
        text = "\n\n".join(sections)
        for secret in {self._key, getattr(self.server, "_key", "")}:
            if secret:
                text = text.replace(secret, "[REDACTED]")
        _write_text_atomic(target, text)
        self._synced_log_stamp = stamp

    def write_state(self):
        write_json(self.shared / "state.json", self.state())
        self._sync_server_log()

    # What a request may ask

    def perform(self, request):
        action, name = request.get("action"), request.get("model", "")
        if not isinstance(action, str) or not isinstance(name, str):
            raise ModelError("Odysseus asked for something that does not exist.")
        if action == "install":
            self.install(request.get("repo"), request.get("files"), request.get("run") is True)
        elif action == "adopt":
            self.adopt(name)
        elif action == "start":
            self.start()
        elif action == "stop":
            self._remember(running=False)
            self.server.stop()
        elif action == "update":
            self.update()
        elif name not in self.library.all():
            raise ModelError("This model is not on the laptop.")
        elif action == "cancel":
            self.cancel(name)
        elif action == "resume":
            self.resume(name)
        elif action == "delete":
            self.delete(name)
        elif action == "load":
            self.load(name)
        elif action == "unload":
            self.server.unload(name)
        elif action == "context":
            self.choose_context(name, request.get("context"))
        elif action == "reload":
            if name in self.server.active():
                self.server.unload(name)
            self.load(name)
        else:
            raise ModelError("Odysseus asked for something that does not exist.")

    def install(self, repo, names, run=False):
        if not isinstance(repo, str) or not isinstance(names, list):
            raise ModelError("This is not a valid model.")
        files = model_files(repo, [str(name) for name in names])
        name = model_id(names)
        self.library.place(name)
        if name in self.library.all():
            raise ModelError("This model is already on the laptop.")
        size = sum(file["size"] for file in files)
        if size + SPARE_BYTES > shutil.disk_usage(self.folder).free:
            raise ModelError("There is not enough free space on the laptop.")
        entry = {"repo": repo, "quant": quant_of(name), "files": files, "status": "downloading"}
        entry["run"] = run
        self.library.put(name, entry)
        self._cancelled.discard(name)
        self._downloads.put(name)

    def resume(self, name):
        if self.library.all()[name]["status"] in ("cancelled", "failed"):
            self._cancelled.discard(name)
            self.library.change(name, status="downloading", error="")
            self._downloads.put(name)

    def adopt(self, name):
        """Use the files of Hermes. A hard link takes no space and outlives Hermes."""
        found = hermes_models(self.hermes / "models").get(name)
        if not found:
            raise ModelError("This model is not in the folder of Hermes.")
        if name in self.library.all():
            raise ModelError("This model is already on the laptop.")
        place = self.library.place(name)
        place.mkdir(exist_ok=True)
        files = []
        for path in found:
            target = place / path.name
            if not target.exists():
                os.link(path, target)
            files.append({"name": path.name, "size": path.stat().st_size})
        presets = self.hermes / "runtimes" / "llamacpp" / "presets.ini"
        entry = {"repo": "", "quant": quant_of(name), "files": files, "status": "ready"}
        entry["options"] = hermes_options(presets, name)
        self.library.put(name, entry)
        self._renew()

    def cancel(self, name):
        if self.library.all()[name]["status"] == "downloading":
            self._cancelled.add(name)
            self.library.change(name, status="cancelled")

    def delete(self, name):
        self.cancel(name)
        until = time.monotonic() + STOP_SECONDS
        while self._fetching == name and time.monotonic() < until:
            time.sleep(0.2)
        if self.server.pid() and name in self.server.active():
            self.server.unload(name)
        entry = self.library.all()[name]
        self.library.remove(name)
        if self.library.place(name).exists():
            # Part of it can be gone already, so it is no longer a model that works.
            again = {**entry, "status": "failed", "error": "Windows still uses this model."}
            self.library.put(name, again)
            raise ModelError("Windows still uses this model. Try to delete it again.")
        self._renew()

    def _measure(self):
        """Return the memory a model may use, with a reserve for Windows itself."""
        free = self._memory()
        return free - max(2 * GB, free // 10)

    @staticmethod
    def _cache_of(entry):
        size = entry.get("cache", CACHES[-1])
        return {"mb": size, "checkpoints": size // MIB_PER_CHECKPOINT, "most": size == CACHES[0]}

    def _slots_of(self, name, status):
        """Ask once for each time a model loads. A sleeping model is left alone, asking could wake it up."""
        if status not in ("loaded", "sleeping"):
            self._slots.pop(name, None)
            return None
        found, tries = self._slots.get(name, (None, 0))
        # Not for ever: a question can count as use, and then the model never goes to sleep.
        if status == "loaded" and not found and tries < SLOT_TRIES:
            found = self.server.slots(name)
            self._slots[name] = found, tries + 1
        return found

    def _promised(self, names):
        """Return what the old conversations of these models can still grow to, above the least that is always there."""
        known = self.library.ready()
        return sum(known[name].get("cache", CACHES[-1]) - CACHES[-1] for name in names if name in known) << 20

    def _set_cache(self, name, entry):
        """Choose the memory for old conversations, so that this model and what can be loaded next to it still fit."""
        active = [other for other in self.server.active() if other != name] if self.server.pid() else []
        left = self._measure() - (self.library.memory(name, entry) or 0) - self._promised(active)
        # llama.cpp loads another model by itself when it fits, so its place stays free.
        others = [self.library.least(other, about) or 0 for other, about in self.library.ready().items() if other not in (name, *active)]
        left -= max((need for need in others if need <= left), default=0)
        entry["cache"] = cache_size(min(left, self._ram()))
        self.library.change(name, cache=entry["cache"])

    def _write_presets(self):
        room = self._settings.get("room") or self._measure()
        self.server.presets.write_text(self.library.presets(room), encoding="utf-8")

    def _renew(self):
        """Let a running server know that the list of models changed."""
        self._write_presets()
        if self.server.pid():
            self.server.reload()

    def choose_context(self, name, size):
        """Keep the length that a person chose, 0 for the longest that fits. It counts from the next load."""
        entry = self.library.ready().get(name)
        if not entry:
            raise ModelError("This model is not downloaded yet.")
        room = self._room(self.server.models() or {} if self.server.pid() else {})
        sizes = [choice["size"] for choice in self.library.contexts(name, entry, room)]
        if type(size) is not int or size not in (0, *sizes):
            raise ModelError("This length is not possible for this model.")
        self.library.change(name, chosen=size)
        entry["chosen"] = size
        if self.server.pid() and name in self.server.active():
            if entry.get("context") == (size or sizes[0]):
                self.library.change(name, used=size)
            return
        self.library.set_context(name, entry, room)
        self._renew()

    def load(self, name):
        """Load next to the other models when there is room, else in their place."""
        entry = self.library.ready().get(name)
        if not entry:
            raise ModelError("This model is not downloaded yet.")
        self.start()
        if name in self.server.active():
            return
        need, extra = self.library.need(name, entry)
        wanted = need["resident"] + extra + overhead(need["resident"])

        def reserved():
            return sum(self._sleepers().values()) + self._promised(self.server.active())

        for other in [*self._sleepers(), *self.server.active()]:
            if wanted + reserved() <= self._measure():
                break
            if other in self.server.active():
                self.server.unload(other)
        free = self._memory()
        if wanted > free:
            raise ModelError(
                f"This model needs {wanted / GB:.0f} GB of memory and {free / GB:.0f} GB is free. "
                "Close some programs, or unload the model in Hermes."
            )
        self.library.set_context(name, entry, self._measure())
        self._set_cache(name, entry)
        self._renew()
        self.server.load(name)

    def _sleepers(self):
        """Return the sleeping models with the memory each takes back when it wakes up."""
        known, states = self.library.ready(), self.server.models() or {}
        return {
            name: self.library.memory(name, known[name]) or 0
            for name, status in states.items()
            if status.get("value") == "sleeping" and name in known
        }

    def _margin(self, build):
        """Return the MiB of graphics memory that only seems free, or None when unknown.

        The GPU shares its memory with Windows, and Windows runs out first. llama.cpp only
        looks at the GPU when it decides which models can stay loaded together. It also does
        not count the overhead, so that of two models is kept apart here.
        """
        free = self.engine.gpu_free(build)
        if free is None:
            return None
        usable = max(0, self._measure() - 2 * OVERHEAD_BYTES) * 10 // 13
        return max(0, free - usable // (1 << 20))

    def _run_ready(self):
        """Start the models that were downloaded with Run."""
        for name, entry in self.library.ready().items():
            if entry.get("run"):
                self.library.change(name, run=False)
                self.handle({"action": "load", "model": name})

    def _install_engine(self):
        def on_change(progress):
            self._engine_state = progress

        self._engine_state = {"done": 0, "total": 0, "seconds_left": None}
        try:
            return self.engine.install(on_change, lambda: False)
        finally:
            self._engine_state = None

    def start(self, build=None):
        if self.server.pid():
            return
        self._busy = "starting"
        try:
            build = build or next(iter(self.engine.builds()), None) or self._install_engine()
            self._remember(room=self._measure())
            self._write_presets()
            for name, entry in self.library.ready().items():
                self._set_cache(name, entry)
            self._write_presets()
            self.server.start(build, self._margin(build))
            self._remember(running=True)
        finally:
            self._busy = ""

    def update(self):
        """Go to the newest llama.cpp, and back when it does not start."""
        before = self.engine.builds()
        self._busy = "updating"
        try:
            build = self._install_engine()
        finally:
            self._busy = ""
        if build in before:
            self._notice = f"You already have the newest llama.cpp ({build})."
            return
        self._notice = f"llama.cpp is updated to {build}."
        if self.server.pid():
            if self.server.active():
                self._notice += " Your models were unloaded for it. They load again when you use them."
            old = self.server.build()
            self.server.stop()
            try:
                self.start(build)
            except ModelError as error:
                self._notice = ""
                self.engine.remove(build)
                self.start(old)
                raise ModelError("The new llama.cpp did not start, so the old one is back.") from error
        for extra in self.engine.builds()[KEEP_ENGINES:]:
            self.engine.remove(extra)

    # Work in the background

    def fetch(self, name):
        entry = self.library.all().get(name)
        if not entry or entry["status"] != "downloading":
            return
        files = entry["files"]

        def on_change(progress):
            self.library.change(name, progress=progress)

        def cancelled():
            return name in self._cancelled

        total = sum(file["size"] for file in files)
        progress = Progress(total, on_change)
        before = 0
        try:
            for file in files:
                target = self.library.place(name) / Path(file["name"]).name
                if not target.exists():
                    download(
                        file, target, lambda done, start=before: progress.report(start + done), cancelled
                    )
                before += file["size"]
        except Cancelled:
            part = target.with_name(target.name + ".part")
            done = before + (part.stat().st_size if part.exists() else 0)
            on_change({"done": done, "total": total, "seconds_left": None})
            return
        except (DownloadError, OSError) as error:
            self.library.change(name, status="failed", error=str(error))
            return
        self.library.change(name, status="ready", progress=None, error="")
        try:
            self._renew()
        except (OSError, ValueError, ModelError):
            self._error = "Stop and start the models once to see the new model."

    def _fetch_all(self):
        while True:
            name = self._downloads.get()
            self._fetching = name
            try:
                self.fetch(name)
            finally:
                self._fetching = None

    def take_requests(self):
        """Read and remove the requests in the order they were made."""
        found = []
        for path in sorted(self.requests.glob("*.json")):
            found.append(read_json(path, {}))
            path.unlink(missing_ok=True)
        return found

    def handle(self, request):
        self._error = self._notice = ""
        try:
            self.perform(request)
        except (ModelError, DownloadError) as error:
            self._error = str(error)
        except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
            self._error = f"That did not work: {error}"

    def _watch(self):
        # A click from before this start is old; nobody expects it to happen now.
        self.take_requests()
        for name, entry in self.library.all().items():
            if entry["status"] == "downloading":
                self._downloads.put(name)
        if self._settings.get("running") and not self.server.pid():
            self.handle({"action": "start"})
        while True:
            for request in self.take_requests():
                self.handle(request)
            self._run_ready()
            time.sleep(LOOK_SECONDS)

    def look_at_gpu(self):
        """See how much graphics memory our models, Hermes and other programs really use."""
        processes = companion_gpu.read_processes()
        if processes is None:
            self._gpu_use = None
            return
        use = companion_gpu.split(processes, process_program, self.engine.folder, self.hermes)
        names = list(hermes_models(self.hermes / "models"))
        # Hermes does not tell which model it has loaded, but with one model that is clear.
        use["hermes_model"] = names[0] if len(names) == 1 else ""
        self._gpu_use = use

    def _watch_gpu(self):
        while True:
            try:
                self.look_at_gpu()
            except (OSError, ValueError):
                self._gpu_use = None
            time.sleep(GPU_SECONDS)

    def _tell(self):
        while True:
            try:
                self.write_state()
            except (OSError, ValueError):
                pass
            time.sleep(LOOK_SECONDS)

    def run(self):
        self._power.watch()
        for work in (self._fetch_all, self._watch, self._watch_gpu, self._tell):
            threading.Thread(target=work, daemon=True).start()
