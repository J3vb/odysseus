"""Hearing and speaking from Odysseus Companion, without the real speech libraries."""

import hashlib
import io
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import wave
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import companion_voice as companion
import companion_voice_engine as engine
from companion_downloads import DownloadError

KEY = "a-key-that-is-long-enough"


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class FakeVad:
    """Hears speech in every sample that is not zero."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.position, self.start, self.pieces = 0, None, []

    def accept_waveform(self, samples):
        if not len(samples):
            return
        if samples.any() and self.start is None:
            self.start = self.position
        elif not samples.any() and self.start is not None:
            size = self.position - self.start
            self.pieces.append(SimpleNamespace(start=self.start, samples=[0.1] * size))
            self.start = None
        self.position += len(samples)

    def is_speech_detected(self):
        return self.start is not None

    def empty(self):
        return not self.pieces

    @property
    def front(self):
        return self.pieces[0]

    def pop(self):
        self.pieces.pop(0)


def sound(seconds, loud=True):
    return (b"\x00\x10" if loud else b"\x00\x00") * int(engine.RATE * seconds)


def test_ears_tell_what_was_said_and_how_long_it_is_quiet():
    ears = engine.Ears(FakeVad(), lambda samples: f" {len(samples)} ", numpy)
    assert ears.listen(sound(1)) == {"speaking": True, "heard": [], "missed": False, "quiet": 0}
    assert ears.listen(sound(0.5, loud=False)) == {"speaking": False, "heard": ["16000"], "missed": False, "quiet": 0.5}
    assert ears.listen(sound(1, loud=False))["quiet"] == 1.5
    ears.start()
    assert ears.listen(sound(0.25, loud=False)) == {"speaking": False, "heard": [], "missed": False, "quiet": 0.25}


def test_a_sample_cut_in_two_is_put_back_together():
    ears = engine.Ears(FakeVad(), lambda samples: "", numpy)
    whole = sound(0.1)
    ears.listen(whole[:7])
    ears.listen(whole[7:])
    assert ears._heard_samples == 1600


def test_the_start_of_a_word_is_heard_too():
    pieces = []
    ears = engine.Ears(FakeVad(), lambda samples: pieces.append(samples) or "x", numpy)
    for part in (sound(1, loud=False), sound(1), sound(0.1, loud=False), sound(1), sound(1, loud=False)):
        ears.listen(part)
    lead = int(engine.LEAD_SECONDS * engine.RATE)
    assert [len(piece) for piece in pieces] == [engine.RATE + lead, engine.RATE + 1600]
    assert not pieces[0][:lead].any() and pieces[0][lead:].all()


def test_a_long_talk_does_not_fill_the_memory():
    pieces = []
    ears = engine.Ears(FakeVad(), lambda samples: pieces.append(samples) or "x", numpy)
    for _ in range(50):
        ears.listen(sound(1, loud=False))
    ears.listen(sound(1))
    ears.listen(sound(1, loud=False))
    assert len(ears._recent) == engine.KEEP_SECONDS * engine.RATE
    assert pieces[0][-engine.RATE:].all()


@pytest.mark.parametrize("seconds, fails, heard, missed", [
    (2, 1, ["dag"], False), (2, 2, ["dag"], False), (2, 9, [], True), (0.5, 9, [], False)])
def test_a_sentence_without_text_is_tried_again_and_then_told(seconds, fails, heard, missed):
    answers = iter(["  "] * fails + ["dag"])
    ears = engine.Ears(FakeVad(), lambda samples: next(answers), numpy)
    ears.listen(sound(seconds))
    found = ears.listen(sound(0.5, loud=False))
    assert (found["heard"], found["missed"]) == (heard, missed)


@pytest.fixture
def server(tmp_path):
    (tmp_path / "voices" / "nathalie").mkdir(parents=True)
    ears = engine.Ears(FakeVad(), lambda samples: "hallo", numpy)
    mouth = engine.Mouth(tmp_path / "voices", lambda place: lambda text: ([0.5, -2.0], 22050), numpy)
    with engine.Engine(0, KEY, "v1", ears, mouth) as running:
        threading.Thread(target=running.serve_forever, args=(0.05,), daemon=True).start()
        yield running
        running.shutdown()


def call(server, path, body=None, key=KEY):
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.server_address[1]}{path}", data=body, headers={"Authorization": f"Bearer {key}"}
    )
    with urllib.request.urlopen(request, timeout=5) as answer:
        return answer.read()


def test_the_server_hears_and_speaks(server):
    assert json.loads(call(server, "/health")) == {"version": "v1"}
    call(server, "/listen", sound(1))
    assert json.loads(call(server, "/listen", sound(1, loud=False)))["heard"] == ["hallo"]
    with wave.open(io.BytesIO(call(server, "/speak", b'{"text": "Dag", "voice": "nathalie"}'))) as file:
        assert (file.getframerate(), file.getnframes()) == (22050, 2)
        # Too loud a sample is cut off instead of wrapped around.
        assert numpy.frombuffer(file.readframes(2), "<i2").tolist() == [16383, -32767]


@pytest.mark.parametrize("path, body, key, code", [
    ("/health", None, "wrong", 401),
    ("/listen", b"", "wrong", 401),
    ("/nothing", b"", KEY, 404),
    ("/speak", b'{"text": "Dag", "voice": "../hearing"}', KEY, 400),
    ("/speak", b'{"text": " ", "voice": "nathalie"}', KEY, 400),
])
def test_the_server_refuses(server, path, body, key, code):
    with pytest.raises(urllib.error.HTTPError) as error:
        call(server, path, body, key)
    assert error.value.code == code


def test_the_server_stops_when_nobody_uses_it(server, monkeypatch):
    monkeypatch.setattr(engine, "IDLE_SECONDS", -1)
    time.sleep(0.3)
    server.server_close()
    with pytest.raises(OSError):
        call(server, "/health")


class FakeEngine:
    def __init__(self):
        self.running = False
        self.broken = False

    def version(self):
        return "v1" if self.running else None

    def start(self):
        if self.broken:
            raise companion.VoiceError("Voice did not start.")
        self.running = True

    def stop(self):
        self.running = False


class FakeWeb:
    """Hugging Face and the Python package index with small made-up files."""

    def __init__(self):
        self.damaged = set()
        self.asked = []

    def wheel(self, name):
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as file:
            file.writestr(f"{name.replace('-', '_')}/__init__.py", "")
        return content.getvalue()

    def open(self, url, start=0):
        self.asked.append(url)
        if url.startswith(companion.PYPI) and url.endswith("/json"):
            name = url.split("/")[4]
            content = self.wheel(name)
            answer = {"urls": [
                {"filename": f"{name}-1-cp39-cp39-other.whl", "url": "no", "size": 1, "digests": {"sha256": "0" * 64}},
                {"filename": f"{name}-1-py3-none-any.whl", "url": f"https://files/{name}", "size": len(content),
                 "digests": {"sha256": hashlib.sha256(content).hexdigest()}}]}
            content = json.dumps(answer).encode()
        elif url.startswith("https://files/"):
            content = self.wheel(url.rpartition("/")[2])
        elif "/tree/" in url:
            repo, _, folder = url.partition("/tree/" + "a" * 40)
            content = json.dumps([self.entry(repo, name) for name in self.names(repo)
                                  if name.rpartition("/")[0] == folder.strip("/")]).encode()
        elif "/resolve/" in url:
            name = url.partition("/resolve/" + "a" * 40 + "/")[2]
            content = b"x" * len(name) if name in self.damaged else name.encode()
        else:
            content = json.dumps({"sha": "a" * 40}).encode()
        answer = io.BytesIO(content[start:])
        answer.status = 206 if start else 200
        return answer

    def names(self, repo):
        return next(names for place, names in (companion.HEARING, *companion.VOICES.values()) if repo.endswith(place))

    def entry(self, repo, name):
        content = name.encode()
        entry = {"path": name, "size": len(content),
                 "oid": hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()}
        if name.endswith(".onnx"):
            entry["lfs"] = {"oid": hashlib.sha256(content).hexdigest()}
        return entry


@pytest.fixture
def web(monkeypatch):
    web = FakeWeb()
    real_json, real_download = companion.get_json, companion.download
    monkeypatch.setattr(companion, "get_json", lambda url, fetch=None: real_json(url, web.open))
    monkeypatch.setattr(companion, "download", lambda *args: real_download(*args, fetch=web.open, pause=0))
    real_small = companion.fetch_small
    monkeypatch.setattr(companion, "fetch_small", lambda file, target: real_small(file, target, web.open))
    monkeypatch.setattr(companion, "SPARE_BYTES", 0)
    return web


@pytest.fixture
def voice(tmp_path, web):
    return companion.Voice(tmp_path / "data", tmp_path / "voice", FakeEngine())


def test_install_brings_everything_and_a_second_voice_only_itself(voice, web):
    assert voice.state()["status"] == "absent"
    voice.handle({"action": "install", "voice": "nathalie"})
    state = voice.state()
    assert (state["error"], state["status"], state["voices"]) == ("", "stopped", ["nathalie"])
    assert (voice.folder / "packages/silero_vad/__init__.py").exists()
    assert (voice.folder / "voices/nathalie/espeak-ng-data/lang/gmw/nl").exists()
    assert not list(voice.folder.rglob("*.new"))
    assert set(state["sizes"]) == {"hearing", "nathalie"}
    hearing = voice.folder / companion.HEARING_FOLDER
    assert state["sizes"]["hearing"] == sum(file.stat().st_size for file in hearing.iterdir()) > 0

    web.asked.clear()
    voice.handle({"action": "install", "voice": "supertonic"})
    assert voice.state()["voices"] == ["nathalie", "supertonic"]
    assert all("supertonic" in url for url in web.asked)


@pytest.mark.parametrize("name", ["tokens.txt", "encoder.int8.onnx"])
def test_a_damaged_file_leaves_no_half_model(voice, web, name):
    web.damaged.add(name)
    voice.handle({"action": "install", "voice": "nathalie"})
    assert "damaged" in voice.state()["error"]
    assert not (voice.folder / companion.HEARING_FOLDER).exists()
    web.damaged.clear()
    voice.handle({"action": "install", "voice": "nathalie"})
    assert voice.state()["status"] == "stopped"


def test_the_hearing_model_of_an_earlier_version_makes_room(voice):
    old = voice.folder / "hearing"
    old.mkdir()
    (old / "cohere-encoder.int8.onnx").write_bytes(b"old")
    voice.handle({"action": "install", "voice": "nathalie"})
    assert voice.state()["error"] == ""
    assert [item.name for item in old.iterdir()] == ["parakeet-v3"]


def test_a_package_that_does_not_fit_this_python_is_refused():
    answer = {"urls": [{"filename": "numpy-1-cp39-cp39-win_arm64.whl"}]}
    with pytest.raises(DownloadError):
        companion.package_file("numpy", "1", lambda url: io.BytesIO(json.dumps(answer).encode()))


def test_start_stop_and_delete(voice):
    voice.handle({"action": "start"})
    assert "not on the laptop" in voice.state()["error"]
    voice.handle({"action": "install", "voice": "rdh"})
    voice.handle({"action": "start"})
    assert voice.state()["status"] == "running"
    voice.handle({"action": "delete"})
    assert voice.state()["status"] == "absent"
    assert not (voice.folder / companion.HEARING_FOLDER).exists()


@pytest.mark.parametrize("request_", [{}, {"action": "format"}, {"action": "install", "voice": "../x"},
                                      {"action": "install", "voice": ["nathalie"]}])
def test_only_known_requests_do_something(voice, request_):
    voice.handle(request_)
    assert voice.state()["error"]
    assert voice.state()["status"] == "absent"


def test_cancel_works_while_an_install_is_going_on(voice):
    (voice.requests / "1.json").write_text('{"action": "cancel"}')
    assert voice.take_requests() == []
    assert voice._cancelled.is_set()


def test_the_real_program_is_started_with_the_key_in_a_file(tmp_path, monkeypatch):
    """Start a stand-in for the engine, to check the command line, the version and stopping."""
    program = tmp_path / "engine.py"
    program.write_text(
        f"import sys\nsys.path.insert(0, {str(Path(engine.__file__).parent)!r})\n"
        "import companion_voice_engine as engine\n"
        "engine.load_ears = lambda folder: None\nengine.main()\n")
    monkeypatch.setattr(companion, "ENGINE", program)
    monkeypatch.setenv("SOME_API_KEY", "secret")
    key_file = tmp_path / "key"
    key_file.write_text(KEY)
    running = companion.Engine(tmp_path, key_file, free_port())
    running.start()
    try:
        assert running.version() == companion.engine_version()
        program.write_text(program.read_text() + "# newer\n")
        running.start()
        assert running.version() == companion.engine_version()
    finally:
        running.stop()
    assert running.version() is None
