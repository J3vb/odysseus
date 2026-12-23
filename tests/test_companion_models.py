"""Running local models with llama.cpp from Odysseus Companion."""

import io
import json
import struct
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import companion_gguf as gguf
import companion_models as companion

GB = 1 << 30
QWEN = "Qwen4-35B-A3B-UD-IQ4_XS"


def text(value):
    return struct.pack("<Q", len(value)) + value.encode()


def write_gguf(path, size=0, **settings):
    """Write a small but valid model file with one part."""
    values = {
        "general.architecture": "llama",
        "llama.block_count": 10,
        "llama.context_length": 131072,
        "llama.embedding_length": 1024,
        "llama.attention.head_count": 8,
        "llama.attention.head_count_kv": 4,
        **{key.replace("__", "."): value for key, value in settings.items()},
    }
    body = b"GGUF" + struct.pack("<IQQ", 3, 1, len(values))
    for key, value in values.items():
        body += text(key)
        if isinstance(value, str):
            body += struct.pack("<I", 8) + text(value)
        elif isinstance(value, list):
            body += struct.pack("<IIQ", 9, 4, len(value)) + struct.pack(f"<{len(value)}I", *value)
        else:
            body += struct.pack("<II", 4, value)
    body += text("weights") + struct.pack("<IQIQ", 1, 4, 0, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as file:
        file.write(body)
        file.truncate(max(size, len(body)))


class FakeServer:
    def __init__(self, folder):
        self.presets = folder / "presets.ini"
        self.running = False
        self.loaded = []
        self.calls = []
        self.broken = set()
        self.number = None

    def pid(self):
        return 1 if self.running else None

    def build(self):
        return self.number

    def models(self):
        return {name: {"value": "loaded"} for name in self.loaded} if self.running else None

    def active(self):
        return list(self.loaded)

    def start(self, build, margin=0):
        self.calls.append(("start", build))
        if build in self.broken:
            raise companion.ModelError("llama.cpp did not start.")
        self.running, self.number, self.margin = True, build, margin

    def stop(self):
        self.running, self.loaded = False, []

    def reload(self):
        self.calls.append(("reload",))

    def load(self, name):
        self.loaded.append(name)

    def unload(self, name):
        self.loaded.remove(name)


@pytest.fixture
def models(tmp_path):
    folder = tmp_path / "own"
    folder.mkdir()
    server = FakeServer(folder)
    made = companion.Models(
        tmp_path / "data",
        folder,
        tmp_path / "hermes",
        server,
        lambda: 40 * GB - sum(sizes(made, name) for name in server.loaded),
        lambda: {"total_mb": 64000, "used_mb": 4000},
    )
    engine(made, 100)
    return made


def sizes(models, name):
    return models.library.all()[name]["files"][0]["size"]


def engine(models, build):
    place = models.engine.folder / str(build)
    place.mkdir()
    (place / "llama-server.exe").touch()


def have(models, name, size=GB, **more):
    write_gguf(models.library.folder / name / f"{name}.gguf", size)
    files = [{"name": f"{name}.gguf", "size": size}]
    models.library.put(name, {"repo": "a/b", "quant": "Q4", "files": files, "status": "ready", **more})


def test_memory_a_model_needs(tmp_path):
    write_gguf(tmp_path / "a.gguf", 2 * GB)
    need = gguf.needs([tmp_path / "a.gguf"])
    assert need["resident"] == 2 * GB
    assert need["per_token"] == round(4 * 10 * 256 * 34 / 32)
    assert need["longest"] == 131072
    assert not need["drafts"]


def test_large_parts_stay_on_disk(tmp_path):
    write_gguf(tmp_path / "a.gguf", 6 * GB)
    assert gguf.needs([tmp_path / "a.gguf"])["resident"] < GB


def test_layers_with_their_own_number_of_heads(tmp_path):
    write_gguf(tmp_path / "a.gguf", llama__attention__head_count_kv=[4, 0, 2])
    assert gguf.needs([tmp_path / "a.gguf"])["per_token"] == round(6 * 256 * 34 / 32)


def test_other_files_are_refused(tmp_path):
    (tmp_path / "a.gguf").write_bytes(b"<html>")
    with pytest.raises(ValueError):
        gguf.needs([tmp_path / "a.gguf"])


@pytest.mark.parametrize(
    ("room", "size"), [(100 * GB, 131072), (4 * GB, 32768), (0, 8192)]
)
def test_conversation_length_follows_the_memory(room, size):
    need = {"resident": GB, "per_token": 40000, "longest": 131072}
    assert gguf.context_size(need, 0, room) == size


@pytest.mark.parametrize(
    ("name", "quant"),
    [(QWEN, "UD-IQ4_XS"), ("Qwen4-9B-Q4_K_M", "Q4_K_M"), ("x-BF16", "BF16"), ("plain", "")],
)
def test_quant_comes_from_the_name(name, quant):
    assert companion.quant_of(name) == quant


def test_model_is_named_after_its_first_file():
    names = ["mmproj-F16.gguf", f"x/{QWEN}-00001-of-00002.gguf"]
    assert companion.model_id(names) == QWEN


def test_install_downloads_and_then_runs(models, monkeypatch):
    file = {"name": "m/Example-Q4_K_M.gguf", "size": 2000, "url": "https://x", "sha256": "0"}
    monkeypatch.setattr(companion, "model_files", lambda repo, names: [file])
    monkeypatch.setattr(companion, "download", lambda file, target, *_: write_gguf(target, 2000))
    models.handle({"action": "install", "repo": "a/b", "files": [file["name"]], "run": True})
    assert models.state()["models"][0]["status"] == "downloading"
    models.fetch(models._downloads.get())
    models._run_ready()
    assert models.server.loaded == ["Example-Q4_K_M"]
    state = models.state()["models"][0]
    assert (state["status"], state["run"], state["quant"]) == ("loaded", False, "Q4_K_M")
    models._run_ready()
    assert models.server.loaded == ["Example-Q4_K_M"]


def test_full_disk_is_refused(models, monkeypatch):
    file = {"name": "Big-Q4.gguf", "size": 1 << 60}
    monkeypatch.setattr(companion, "model_files", lambda repo, names: [file])
    models.handle({"action": "install", "repo": "a/b", "files": ["Big-Q4.gguf"]})
    assert "free space" in models.state()["error"]
    assert not models.library.all()


def test_failed_download_can_be_resumed(models, monkeypatch):
    have(models, "A", status="downloading")
    (models.library.folder / "A" / "A.gguf").unlink()

    def drop(*_):
        raise companion.DownloadError("The connection keeps dropping.")

    monkeypatch.setattr(companion, "download", drop)
    models.fetch("A")
    assert models.state()["models"][0]["status"] == "failed"
    models.handle({"action": "resume", "model": "A"})
    assert models._downloads.get_nowait() == "A"


def test_cancelled_download_does_not_start(models):
    have(models, "A", status="downloading")
    models.handle({"action": "cancel", "model": "A"})
    models.fetch("A")
    assert models.library.all()["A"]["status"] == "cancelled"


def test_two_models_that_fit_are_loaded_together(models):
    have(models, "A")
    have(models, "B")
    models.handle({"action": "load", "model": "A"})
    models.handle({"action": "load", "model": "B"})
    assert models.server.loaded == ["A", "B"]
    assert models.server.margin == 60000 - 36 * 1024


def test_model_that_does_not_fit_next_to_another_replaces_it(models, monkeypatch):
    monkeypatch.setattr(gguf, "LAZY_BYTES", 100 * GB)
    have(models, "A", 20 * GB)
    have(models, "B", 25 * GB)
    models.handle({"action": "load", "model": "A"})
    models.handle({"action": "load", "model": "B"})
    assert models.server.loaded == ["B"]


def test_model_that_never_fits_says_so(models, monkeypatch):
    monkeypatch.setattr(gguf, "LAZY_BYTES", 100 * GB)
    have(models, "A", 50 * GB)
    models.handle({"action": "load", "model": "A"})
    assert "needs 52 GB of memory and 40 GB is free" in models.state()["error"]
    assert not models.server.loaded


def test_delete_unloads_and_removes_the_files(models):
    have(models, "A")
    models.handle({"action": "load", "model": "A"})
    models.handle({"action": "delete", "model": "A"})
    assert not models.server.loaded
    assert not (models.library.folder / "A").exists()
    assert not models.state()["models"]


@pytest.mark.parametrize("name", ["../own", "..", "nothing", "", 5, None, ["A"]])
def test_only_known_models_can_be_deleted(models, name):
    have(models, "A")
    models.handle({"action": "delete", "model": name})
    assert models.state()["error"]
    assert (models.library.folder / "A" / "A.gguf").exists()


def test_unknown_action_is_refused(models):
    have(models, "A")
    models.handle({"action": "format", "model": "A"})
    assert "does not exist" in models.state()["error"]


def test_presets_name_every_ready_model(models):
    have(models, "A")
    have(models, "B", status="downloading")
    models._write_presets()
    presets = models.server.presets.read_text()
    assert "[A]" in presets and "[B]" not in presets
    assert f"model = {models.library.folder / 'A' / 'A.gguf'}" in presets
    assert "ctx-size = 131072" in presets


def test_hermes_model_is_linked_with_its_settings(models):
    shelf = models.hermes / "models"
    for name in (f"{QWEN}-00001-of-00002.gguf", f"{QWEN}-00002-of-00002.gguf"):
        write_gguf(shelf / name)
    write_gguf(shelf / "assets" / "mmproj-Qwen4-35B-A3B-BF16.gguf")
    write_gguf(shelf / "assets" / "mmproj-Other-7B-F16.gguf")
    presets = models.hermes / "runtimes" / "llamacpp" / "presets.ini"
    presets.parent.mkdir(parents=True)
    presets.write_text(f"[{QWEN}]\nctx-size = 221184\nspec-type = draft-mtp\nmodel = C:\\x.gguf\n")
    assert [found["id"] for found in models.state()["found"]] == [QWEN]

    models.handle({"action": "adopt", "model": QWEN})
    assert models.state()["error"] == ""
    assert models.state()["found"] == []
    entry = models.library.all()[QWEN]
    assert entry["options"] == {"spec-type": "draft-mtp"}
    assert len(entry["files"]) == 3
    main, projector = models.library.paths(QWEN, entry)
    assert main.name.endswith("00001-of-00002.gguf")
    assert projector.name == "mmproj-Qwen4-35B-A3B-BF16.gguf"

    models.handle({"action": "delete", "model": QWEN})
    assert (shelf / f"{QWEN}-00001-of-00002.gguf").exists()


def test_new_engine_that_does_not_start_is_undone(models, monkeypatch):
    models.start()

    def install(*_):
        engine(models, 200)
        return 200

    monkeypatch.setattr(models.engine, "install", install)
    models.server.broken.add(200)
    models.handle({"action": "update"})
    assert models.server.number == 100 and models.server.running
    assert models.engine.builds() == [100]
    assert "old one is back" in models.state()["error"]


def test_engine_is_unpacked_into_one_folder(tmp_path, monkeypatch):
    def archive(files):
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as made:
            for name in files:
                made.writestr(name, name)
        return content.getvalue()

    parts = {"a.zip": archive(["bin/llama-server.exe", "ggml.dll"]), "b.zip": archive(["cudart.dll"])}
    files = [{"name": name, "size": len(content)} for name, content in parts.items()]
    monkeypatch.setattr(companion, "engine_files", lambda: (300, files))
    monkeypatch.setattr(
        companion, "download", lambda file, target, *_: target.write_bytes(parts[file["name"]])
    )
    (tmp_path / "hermes").mkdir()
    (tmp_path / "hermes" / "msvcp140.dll").touch()
    made = companion.Engine(tmp_path, [tmp_path / "hermes"])
    assert made.install(lambda _: None, lambda: False) == 300
    names = sorted(path.name for path in (tmp_path / "engine" / "300").iterdir())
    assert names == ["cudart.dll", "ggml.dll", "llama-server.exe", "msvcp140.dll"]
    assert [path.name for path in (tmp_path / "engine").iterdir()] == ["300"]


def test_missing_microsoft_files_are_explained(tmp_path, monkeypatch):
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
    with pytest.raises(companion.ModelError, match="Microsoft"):
        companion.Engine(tmp_path)._add_runtime(tmp_path)


def test_server_is_started_without_secrets(tmp_path, monkeypatch):
    seen = {}

    class Process:
        pid = 77

        def __init__(self, command, **options):
            seen.update(options, command=command)

        def poll(self):
            return None

    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setattr(companion, "port_answers", lambda port: False)
    monkeypatch.setattr(companion.subprocess, "Popen", Process)
    made = companion.Engine(tmp_path)
    server = companion.Server(tmp_path, made, "secret-key", lambda pid: made.program(5))
    monkeypatch.setattr(server, "models", lambda: {})
    server.start(5, 1000)
    assert "OPENAI_API_KEY" not in seen["env"]
    assert "secret-key" not in " ".join(seen["command"])
    assert (tmp_path / "server.key").read_bytes() == b"secret-key"
    assert server.pid() == 77 and server.build() == 5


def test_another_program_with_the_same_number_is_not_ours(tmp_path):
    (tmp_path / "server.json").write_text(json.dumps({"pid": 5, "program": "a.exe", "build": 1}))
    server = companion.Server(tmp_path, companion.Engine(tmp_path), "k", lambda pid: Path("b.exe"))
    assert server.pid() is None


def test_requests_run_in_order_and_once(models):
    for number, action in ((2, "b"), (1, "a")):
        (models.requests / f"{number}.json").write_text(json.dumps({"action": action}))
    (models.requests / "3.json").write_text("[broken")
    assert models.take_requests() == [{"action": "a"}, {"action": "b"}, {}]
    assert models.take_requests() == []
