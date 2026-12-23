"""Odysseus Companion: download the picture model and make pictures for Projects.

The page and the threads leave requests as files in data/laptop-pictures/requests, like
companion_models.py. companion_pictures_engine.py makes the pictures in a process of its
own that ends after each request, so the memory is free again right away.
"""

import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from companion_downloads import Cancelled, DownloadError, Progress, open_url
from companion_models import (
    CREATE_NO_WINDOW,
    SPARE_BYTES,
    free_memory,
    read_json,
    safe_environment,
    write_json,
)
from companion_pictures_parts import PROGRAM, PYTHON, REVISION, model_files, program_files
from companion_voice import bring_in

LOOK_SECONDS = 1
GB = 1024**3
# Measured on the laptop: 12 GB at the most, and Windows needs a reserve of 5 GB.
NEED_BYTES = 17 * GB
# Below this other programs start to fail, so the picture program has to go.
LEAST_BYTES = 3 * GB
UNPACK_BYTES = 4 * GB
MOST_SECONDS = 10 * 60
MOST_PICTURES = 4
MOST_PROMPT = 2_000
SIZES = {"square": (1024, 1024), "wide": (1344, 768), "tall": (768, 1344)}
JOB = re.compile(r"[0-9a-f]{32}")
KEEP_SECONDS = 24 * 60 * 60
ENGINE = Path(__file__).resolve().with_name("companion_pictures_engine.py")


class PictureError(Exception):
    """Says in plain words why something could not be done."""


class NoRoom(PictureError):
    """There is not enough free memory now. Later there can be."""


def python_file():
    """The publisher of Python for this program does not list the size, so ask the server."""
    url, checksum = PYTHON
    try:
        with open_url(url) as answer:
            size = int(answer.headers["Content-Length"])
    except (OSError, TypeError, ValueError) as error:
        raise DownloadError("No connection to the website of Python.") from error
    return {"name": "python.tar.gz", "url": url, "size": size, "sha256": checksum}


def unpack_program(paths, place):
    """Put Python and its packages together in one folder, without an installer."""
    unpacked = place.with_name(f"{place.name}.unpacked")
    shutil.rmtree(unpacked, ignore_errors=True)
    python, *packages = paths
    with tarfile.open(python) as content:
        content.extractall(unpacked, filter="data")
    target = unpacked / "python" / "Lib" / "site-packages"
    for path in packages:
        with zipfile.ZipFile(path) as content:
            for entry in content.infolist():
                # Such a folder holds manuals and commands, which this program does not need.
                if not entry.filename.partition("/")[0].endswith(".data"):
                    content.extract(entry, target)
    shutil.rmtree(place, ignore_errors=True)
    if place.exists():
        raise PictureError("Windows still uses the picture program. Try it again.")
    (unpacked / "python").replace(place)
    shutil.rmtree(unpacked, ignore_errors=True)


def clean_job(request):
    """Check a request for pictures and return what the program needs."""
    job, prompt, count = request.get("id"), request.get("prompt"), request.get("count")
    if not isinstance(job, str) or not JOB.fullmatch(job):
        raise PictureError("Odysseus asked for something that does not exist.")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MOST_PROMPT:
        raise PictureError(f"The description must have 1 to {MOST_PROMPT} characters.")
    if type(count) is not int or not 1 <= count <= MOST_PICTURES:
        raise PictureError(f"Ask for 1 to {MOST_PICTURES} pictures.")
    if request.get("shape") not in SIZES:
        raise PictureError("This shape does not exist.")
    width, height = SIZES[request["shape"]]
    return {"prompt": prompt.strip(), "count": count, "width": width, "height": height}


class Pictures:
    def __init__(self, data, folder=None, memory=free_memory, python=None):
        local = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        self.folder = Path(folder or local / "Odysseus" / "pictures")
        self.folder.mkdir(parents=True, exist_ok=True)
        self.shared = Path(data) / "laptop-pictures"
        self.requests, self.made = self.shared / "requests", self.shared / "made"
        for place in (self.requests, self.made):
            place.mkdir(parents=True, exist_ok=True)
        self._models_state = Path(data) / "laptop-models" / "state.json"
        self._memory = memory
        self._python = python or self.folder / "program" / "python.exe"
        self._progress = None
        self._busy = ""
        self._error = ""
        self._stop_install = threading.Event()
        self._stopped = set()

    # What Odysseus sees

    def room(self):
        """Return the free memory, without what a sleeping model takes back when it wakes up."""
        models = read_json(self._models_state, {}).get("models", [])
        asleep = sum(model.get("memory") or 0 for model in models if model.get("status") == "sleeping")
        return max(0, self._memory() - asleep)

    def is_installed(self):
        return read_json(self.folder / "installed.json", {}) == {"program": PROGRAM, "model": REVISION}

    def state(self):
        return {
            "time": round(time.time(), 1),
            "status": self._busy or ("ready" if self.is_installed() else "absent"),
            "progress": self._progress,
            "error": self._error,
            "free": self.room(),
            "need": NEED_BYTES,
        }

    def write_state(self):
        write_json(self.shared / "state.json", self.state())

    # What a request may ask

    def perform(self, request):
        action = request.get("action")
        if action == "install":
            self.install()
        elif action == "delete":
            (self.folder / "installed.json").unlink(missing_ok=True)
            for name in ("program", "program.new", "program.unpacked", "model", "model.new"):
                shutil.rmtree(self.folder / name, ignore_errors=True)
        else:
            raise PictureError("Odysseus asked for something that does not exist.")

    def install(self):
        self._busy = "installing"
        self._stop_install.clear()
        self._progress = {"done": 0, "total": 0, "seconds_left": None}
        known = read_json(self.folder / "installed.json", {})
        wanted = []
        if known.get("program") != PROGRAM:
            wanted.append(("program", PROGRAM, [python_file(), *program_files()]))
        if known.get("model") != REVISION:
            wanted.append(("model", REVISION, model_files()))
        total = sum(file["size"] for _, _, files in wanted for file in files)
        if total + UNPACK_BYTES + SPARE_BYTES > shutil.disk_usage(self.folder).free:
            raise PictureError("There is not enough free space on the laptop.")

        def on_change(progress):
            self._progress = progress

        progress, before = Progress(total, on_change), 0
        for name, version, files in wanted:
            coming, place = self.folder / f"{name}.new", self.folder / name
            before = bring_in(files, coming, progress, before, self._stop_install.is_set)
            if name == "program":
                unpack_program([coming / file["name"] for file in files], place)
                shutil.rmtree(coming, ignore_errors=True)
            else:
                shutil.rmtree(place, ignore_errors=True)
                coming.replace(place)
            known[name] = version
            write_json(self.folder / "installed.json", known)

    def make(self, request):
        """Make pictures and leave them, with how it went, in a folder for this request."""
        name = request.get("id")
        if not isinstance(name, str) or not JOB.fullmatch(name):
            return
        place, work = self.made / name, self.folder / "work"
        result = {"ok": False, "why": "", "free": 0}
        try:
            job = clean_job(request)
            if not self.is_installed():
                raise PictureError("The picture model is not on the laptop yet.")
            self._busy = "making"
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir()
            self._run(name, job, work)
            place.mkdir(exist_ok=True)
            for number in range(1, job["count"] + 1):
                shutil.copyfile(work / f"{number}.png", place / f"{number}.png")
            result["ok"] = True
        except NoRoom as error:
            result |= {"why": "memory", "error": str(error), "free": self.room()}
        except PictureError as error:
            result["error"] = str(error)
        except (OSError, ValueError) as error:
            result["error"] = f"That did not work: {error}"
        finally:
            self._busy = ""
            shutil.rmtree(work, ignore_errors=True)
        if name in self._stopped:
            self._stopped.discard(name)
            shutil.rmtree(place, ignore_errors=True)
            return
        place.mkdir(exist_ok=True)
        # Last, because Odysseus takes the pictures as soon as this is there.
        write_json(place / "result.json", result)

    def _run(self, name, job, work):
        if name in self._stopped:
            raise PictureError("Stopped.")
        free = self.room()
        if free < NEED_BYTES:
            raise NoRoom(f"Pictures need {NEED_BYTES / GB:.0f} GB of free memory, now it is {free / GB:.1f} GB.")
        write_json(work / "job.json", job)
        environment = safe_environment() | {
            "HF_HOME": str(self.folder / "cache"),
            "HF_HUB_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "PYTHONNOUSERSITE": "1",
            "PYTHONUTF8": "1",
        }
        command = [str(self._python), str(ENGINE), "--model", str(self.folder / "model"), "--work", str(work)]
        with (self.folder / "engine.log").open("wb") as log:
            process = subprocess.Popen(
                command,
                cwd=work,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
        until = time.monotonic() + MOST_SECONDS
        try:
            while process.poll() is None:
                if name in self._stopped:
                    raise PictureError("Stopped.")
                if self._memory() < LEAST_BYTES:
                    raise NoRoom("The memory ran out while the pictures were being made.")
                if time.monotonic() > until:
                    raise PictureError("Making the pictures took too long.")
                time.sleep(0.3)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
        if process.returncode:
            raise PictureError("The picture program stopped. See pictures\\engine.log in the Odysseus folder.")

    # Work in the background

    def take_requests(self):
        found = []
        for path in sorted(self.requests.glob("*.json")):
            request = read_json(path, {})
            path.unlink(missing_ok=True)
            if request.get("action") == "cancel":
                if isinstance(request.get("id"), str) and JOB.fullmatch(request["id"]):
                    self._stopped.add(request["id"])
                else:
                    self._stop_install.set()
            else:
                found.append(request)
        return found

    def handle(self, request):
        if request.get("action") == "make":
            self.make(request)
            return
        self._error = ""
        try:
            self.perform(request)
        except Cancelled:
            pass
        except (PictureError, DownloadError) as error:
            self._error = str(error)
        except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
            self._error = f"That did not work: {error}"
        finally:
            self._busy, self._progress = "", None

    def clean_up(self):
        """Remove pictures that nobody came for, for example because Odysseus restarted."""
        for place in self.made.iterdir():
            if place.is_dir() and time.time() - place.stat().st_mtime > KEEP_SECONDS:
                shutil.rmtree(place, ignore_errors=True)

    def run(self):
        # A click from before this start is old; nobody expects it to happen now.
        self.take_requests()
        self.clean_up()
        worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pictures")

        def watch():
            while True:
                try:
                    for request in self.take_requests():
                        worker.submit(self.handle, request)
                    self.write_state()
                except (OSError, ValueError):
                    pass
                time.sleep(LOOK_SECONDS)

        threading.Thread(target=watch, daemon=True).start()
