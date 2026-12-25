"""Odysseus Companion: download the speech models and run the program that hears and speaks.

The page leaves requests as files in data/laptop-voice/requests, like companion_models.py.
The work itself happens in companion_voice_engine.py, on the processor of the laptop, so
the graphics memory stays free for the language model.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import sysconfig
import threading
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from companion_downloads import (
    HUB,
    Cancelled,
    DownloadError,
    Progress,
    download,
    get_json,
    open_url,
)
from companion_models import (
    CREATE_NO_WINDOW,
    KEY,
    SECRET_VARIABLE,
    SPARE_BYTES,
    port_answers,
    read_json,
    write_json,
)

PORT = 18461
LOOK_SECONDS = 1
START_SECONDS = 60
PYPI = "https://pypi.org/pypi"
# Version 2 of sherpa-onnx can no longer pronounce Dutch text for the Piper voices.
PACKAGES = {
    "sherpa-onnx": "1.13.8",
    "sherpa-onnx-core": "1.13.8",
    "numpy": "2.5.5",
    "silero-vad": "6.3",
}
HEARING = (
    "csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8",
    ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"),
)
HEARING_FOLDER = "hearing/parakeet-v3"
# What eSpeak needs to know how Dutch, and an English word in between, is pronounced.
ESPEAK = tuple(
    f"espeak-ng-data/{name}"
    for name in (
        "phontab",
        "phonindex",
        "phondata",
        "intonations",
        "nl_dict",
        "en_dict",
        "lang/gmw/nl",
        "lang/gmw/en",
    )
)
VOICES = {
    "nathalie": (
        "csukuangfj/vits-piper-nl_BE-nathalie-medium",
        ("nl_BE-nathalie-medium.onnx", "tokens.txt", *ESPEAK),
    ),
    "rdh": (
        "csukuangfj/vits-piper-nl_BE-rdh-medium",
        ("nl_BE-rdh-medium.onnx", "tokens.txt", *ESPEAK),
    ),
    "supertonic": (
        "csukuangfj2/sherpa-onnx-supertonic-3-tts-int8-2026-05-11",
        (
            "duration_predictor.int8.onnx",
            "text_encoder.int8.onnx",
            "vector_estimator.int8.onnx",
            "vocoder.int8.onnx",
            "tts.json",
            "unicode_indexer.bin",
            "voice.bin",
        ),
    ),
}
ENGINE = Path(__file__).resolve().with_name("companion_voice_engine.py")


class VoiceError(Exception):
    """Says in plain words why something could not be done."""


def package_file(name, version, fetch=open_url):
    """Find the build of a Python package for this laptop and this Python."""
    platform = sysconfig.get_platform().replace("-", "_").replace(".", "_")
    python = f"cp{sys.version_info.major}{sys.version_info.minor}"
    fits = (f"-{python}-{python}-{platform}.whl", f"-py3-none-{platform}.whl", "-py3-none-any.whl")
    for file in get_json(f"{PYPI}/{name}/{version}/json", fetch).get("urls", []):
        if file["filename"].endswith(fits):
            return {
                "name": file["filename"],
                "url": file["url"],
                "size": file["size"],
                "sha256": file["digests"]["sha256"],
            }
    raise DownloadError(f"There is no {name} for this version of Python.")


def repo_files(repo, names, fetch=open_url):
    """Look up the size and checksum of each file, all from one version of the repo."""
    commit = get_json(f"{HUB}/api/models/{repo}", fetch).get("sha", "")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise DownloadError("Hugging Face gave an answer that Odysseus does not understand.")
    known = {}
    for folder in sorted({name.rpartition("/")[0] for name in names}):
        path = f"/{folder}" if folder else ""
        for entry in get_json(f"{HUB}/api/models/{repo}/tree/{commit}{path}", fetch):
            known[entry.get("path")] = entry
    files = []
    for name in names:
        entry = known.get(name)
        if not entry:
            raise DownloadError(f"{name} is not in this model any more.")
        files.append(
            {
                "name": name,
                "url": f"{HUB}/{repo}/resolve/{commit}/{name}",
                "size": entry["size"],
                "sha256": (entry.get("lfs") or {}).get("oid", ""),
                "blob": entry.get("oid", ""),
            }
        )
    return files


def fetch_small(file, target, fetch=open_url):
    """Fetch a small file. Hugging Face only gives those the checksum that git uses."""
    try:
        with fetch(file["url"]) as answer:
            content = answer.read(file["size"] + 1)
    except (urllib.error.HTTPError, OSError) as error:
        raise DownloadError("The connection dropped. Try again.") from error
    if hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest() != file["blob"]:
        raise DownloadError("A file arrived damaged. Try again.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)


def bring_in(files, coming, progress, before, cancelled):
    """Fetch files into one folder. Returns how many bytes are in now, counted from before."""
    for file in files:
        target = coming / file["name"]
        if target.exists():
            pass
        elif file["sha256"]:
            download(file, target, lambda done, start=before: progress.report(start + done), cancelled)
        else:
            fetch_small(file, target)
        before += file["size"]
    return before


def unpack(coming, files, place):
    """Turn downloaded packages into one folder that Python can use."""
    unpacked = place.with_name(f"{place.name}.unpacked")
    shutil.rmtree(unpacked, ignore_errors=True)
    for file in files:
        with zipfile.ZipFile(coming / file["name"]) as content:
            content.extractall(unpacked)
    shutil.rmtree(place, ignore_errors=True)
    unpacked.replace(place)
    shutil.rmtree(coming, ignore_errors=True)


def engine_version():
    return hashlib.sha256(ENGINE.read_bytes()).hexdigest()[:12]


class Engine:
    """The program that hears and speaks. It outlives a restart of Odysseus Companion."""

    def __init__(self, folder, key_file, port=PORT, python=sys.executable):
        self._folder = folder
        self._key_file = key_file
        self._port = port
        self._python = python

    def call(self, path, body=None, timeout=5):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self._port}{path}",
            data=body,
            headers={"Authorization": f"Bearer {self._key_file.read_text(encoding='utf-8').strip()}"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return answer.read()

    def version(self):
        """Return which version runs, or None."""
        if not port_answers(self._port):
            return None
        try:
            return json.loads(self.call("/health"))["version"]
        except (OSError, ValueError, KeyError):
            return None

    def start(self):
        version = engine_version()
        running = self.version()
        if running == version:
            return
        if running is not None:
            self.stop()
        if port_answers(self._port):
            raise VoiceError(f"Another program uses port {self._port}.")
        environment = {
            name: value for name, value in os.environ.items() if not SECRET_VARIABLE.search(name)
        }
        environment["PYTHONPATH"] = str(self._folder / "packages")
        command = [self._python, str(ENGINE), "--folder", str(self._folder)]
        command += ["--key-file", str(self._key_file), "--port", str(self._port)]
        command += ["--version", version]
        with (self._folder / "engine.log").open("wb") as log:
            process = subprocess.Popen(
                command,
                cwd=self._folder,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
        until = time.monotonic() + START_SECONDS
        while time.monotonic() < until:
            if self.version() == version:
                return
            if process.poll() is not None:
                break
            time.sleep(0.2)
        else:
            process.kill()
        raise VoiceError("Voice did not start. See voice\\engine.log in the Odysseus folder.")

    def stop(self):
        try:
            self.call("/stop", b"")
        except OSError:
            return
        until = time.monotonic() + START_SECONDS
        while port_answers(self._port) and time.monotonic() < until:
            time.sleep(0.2)


class Voice:
    def __init__(self, data, folder=None, engine=None):
        local = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        self.folder = Path(folder or local / "Odysseus" / "voice")
        self.folder.mkdir(parents=True, exist_ok=True)
        self.shared = Path(data) / "laptop-voice"
        self.requests = self.shared / "requests"
        self.requests.mkdir(parents=True, exist_ok=True)
        key_file = self.shared / "key"
        if not key_file.exists() or not KEY.fullmatch(key_file.read_text(encoding="utf-8").strip()):
            key_file.write_text(secrets.token_urlsafe(32), encoding="utf-8")
        self.engine = engine or Engine(self.folder, key_file)
        self._progress = None
        self._busy = ""
        self._error = ""
        self._cancelled = threading.Event()

    # What the page sees

    def voices(self):
        return [name for name in VOICES if (self.folder / "voices" / name).is_dir()]

    def sizes(self):
        """How many bytes each model that is here takes on the disk."""
        places = {name: self.folder / "voices" / name for name in self.voices()}
        places["hearing"] = self.folder / HEARING_FOLDER
        return {
            name: sum(file.stat().st_size for file in place.rglob("*") if file.is_file())
            for name, place in places.items()
            if place.is_dir()
        }

    def is_installed(self):
        packages = read_json(self.folder / "packages.json", {})
        return packages == PACKAGES and (self.folder / HEARING_FOLDER).is_dir() and bool(self.voices())

    def state(self):
        status = self._busy
        if not status:
            running = self.engine.version() is not None
            status = "running" if running else "stopped" if self.is_installed() else "absent"
        return {
            "time": round(time.time(), 1),
            "status": status,
            "progress": self._progress,
            "error": self._error,
            "voices": self.voices(),
            "choices": list(VOICES),
            "sizes": self.sizes(),
            "port": PORT,
        }

    def write_state(self):
        write_json(self.shared / "state.json", self.state())

    # What a request may ask

    def perform(self, request):
        action, voice = request.get("action"), request.get("voice")
        if action == "install":
            if voice not in VOICES:
                raise VoiceError("This voice does not exist.")
            self.install(voice)
        elif action == "start":
            if not self.is_installed():
                raise VoiceError("Voice is not on the laptop yet.")
            self._busy = "starting"
            self.engine.start()
        elif action == "stop":
            self.engine.stop()
        elif action == "delete":
            self.engine.stop()
            for name in ("packages", "hearing", "voices"):
                shutil.rmtree(self.folder / name, ignore_errors=True)
            (self.folder / "packages.json").unlink(missing_ok=True)
        else:
            raise VoiceError("Odysseus asked for something that does not exist.")

    def _wanted(self, voice):
        """List what still has to come in, as the folder it belongs in and its files."""
        wanted = []
        if read_json(self.folder / "packages.json", {}) != PACKAGES:
            files = [package_file(name, version) for name, version in PACKAGES.items()]
            wanted.append((self.folder / "packages", files))
        for place, (repo, names) in (
            (self.folder / HEARING_FOLDER, HEARING),
            (self.folder / "voices" / voice, VOICES[voice]),
        ):
            if not place.is_dir():
                wanted.append((place, repo_files(repo, names)))
        return wanted

    def install(self, voice):
        self._busy = "installing"
        self._cancelled.clear()
        self._progress = {"done": 0, "total": 0, "seconds_left": None}
        wanted = self._wanted(voice)
        total = sum(file["size"] for _, files in wanted for file in files)
        if total + SPARE_BYTES > shutil.disk_usage(self.folder).free:
            raise VoiceError("There is not enough free space on the laptop.")

        def on_change(progress):
            self._progress = progress

        progress, before = Progress(total, on_change), 0
        for place, files in wanted:
            # A folder only gets its real name when everything is in it.
            coming = place.with_name(f"{place.name}.new")
            before = bring_in(files, coming, progress, before, self._cancelled.is_set)
            if place.name == "packages":
                self._unpack(coming, files)
            else:
                shutil.rmtree(place, ignore_errors=True)
                coming.replace(place)
        self._remove_old_hearing()

    def _remove_old_hearing(self):
        """An earlier version of Odysseus used another model, which is not needed any more."""
        for old in (self.folder / "hearing").iterdir():
            if old.name == Path(HEARING_FOLDER).name:
                continue
            self.engine.stop()
            shutil.rmtree(old) if old.is_dir() else old.unlink()

    def _unpack(self, coming, files):
        # Windows does not let go of libraries that are in use.
        self.engine.stop()
        unpack(coming, files, self.folder / "packages")
        write_json(self.folder / "packages.json", PACKAGES)

    # Work in the background

    def take_requests(self):
        found = []
        for path in sorted(self.requests.glob("*.json")):
            request = read_json(path, {})
            path.unlink(missing_ok=True)
            if request.get("action") == "cancel":
                self._cancelled.set()
            else:
                found.append(request)
        return found

    def handle(self, request):
        self._error = ""
        try:
            self.perform(request)
        except Cancelled:
            pass
        except (VoiceError, DownloadError) as error:
            self._error = str(error)
        except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
            self._error = f"That did not work: {error}"
        finally:
            self._busy, self._progress = "", None

    def run(self):
        # A click from before this start is old; nobody expects it to happen now.
        self.take_requests()
        worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voice")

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
