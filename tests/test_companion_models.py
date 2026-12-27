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
import companion_gpu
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
        elif isinstance(value, list) and isinstance(value[0], bool):
            body += struct.pack("<IIQ", 9, 7, len(value)) + bytes(value)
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
        self.asleep = []
        self.calls = []
        self.broken = set()
        self.number = None

    def pid(self):
        return 1 if self.running else None

    def build(self):
        return self.number

    def models(self):
        if not self.running:
            return None
        asleep = dict.fromkeys(self.asleep, {"value": "sleeping"})
        return {name: {"value": "loaded"} for name in self.loaded} | asleep

    def active(self):
        return self.loaded + self.asleep

    def start(self, build, margin=0):
        self.calls.append(("start", build))
        if build in self.broken:
            raise companion.ModelError("llama.cpp did not start.")
        self.running, self.number, self.margin = True, build, margin

    def stop(self):
        self.running, self.loaded = False, []

    def reload(self):
        self.calls.append(("reload",))

    def slots(self, name):
        self.calls.append(("slots", name))
        return {"count": 4, "context": 262144}

    def load(self, name):
        self.loaded.append(name)

    def unload(self, name):
        (self.loaded if name in self.loaded else self.asleep).remove(name)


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
        lambda: 30 * GB,
    )
    engine(made, 100)
    made.engine.gpu_free = lambda build: 110000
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


def test_layers_without_a_conversation_are_not_counted(tmp_path):
    drafts = {"llama__block_count": 41, "llama__nextn_predict_layers": 1}
    every = {"llama__full_attention_interval": 4, **drafts}
    write_gguf(tmp_path / "a.gguf", **every)
    assert gguf.needs([tmp_path / "a.gguf"])["per_token"] == round(11 * 4 * 256 * 34 / 32)
    recurrent = [index % 4 != 3 and index != 40 for index in range(41)]
    write_gguf(tmp_path / "b.gguf", llama__attention__recurrent_layers=recurrent, **drafts)
    assert gguf.needs([tmp_path / "b.gguf"])["per_token"] == round(11 * 4 * 256 * 34 / 32)


def test_estimate_is_close_to_what_was_measured(models):
    measured = {"A": (20_516_000_000, 902_822_144, 11968, 262144, 31.3e9, 33e9)}
    measured["B"] = (639_447_744, 0, 60928, 32768, 3.7e9, 4.7e9)
    for name, (resident, extra, per_token, context, low, high) in measured.items():
        need = {"resident": resident, "per_token": per_token}
        files = [{"name": "mmproj-a.gguf", "size": extra}]
        entry = {"need": need, "files": files, "context": context}
        assert low <= models.library.memory(name, entry) <= high


def test_other_files_are_refused(tmp_path):
    (tmp_path / "a.gguf").write_bytes(b"<html>")
    with pytest.raises(ValueError):
        gguf.needs([tmp_path / "a.gguf"])


@pytest.mark.parametrize(
    ("room", "size"), [(100 * GB, 131072), (4 * GB, 16384), (0, 8192)]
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


def test_stopped_download_shows_what_is_there(models, monkeypatch):
    have(models, "A", status="downloading")
    (models.library.folder / "A" / "A.gguf").rename(models.library.folder / "A" / "A.gguf.part")

    def stop(*_):
        raise companion.Cancelled

    monkeypatch.setattr(companion, "download", stop)
    models.fetch("A")
    assert models.library.all()["A"]["progress"] == {"done": GB, "total": GB, "seconds_left": None}


def test_one_model_at_a_time_when_the_gpu_is_unknown(models):
    models.engine.gpu_free = lambda build: None
    models.handle({"action": "start"})
    assert models.server.margin is None


def test_two_models_that_fit_are_loaded_together(models):
    have(models, "A")
    have(models, "B")
    models.handle({"action": "load", "model": "A"})
    models.handle({"action": "load", "model": "B"})
    assert models.server.loaded == ["A", "B"]
    assert models.server.margin == 110000 - (36 - 3) * 1024 * 10 // 13


def test_model_that_does_not_fit_next_to_another_replaces_it(models, monkeypatch):
    monkeypatch.setattr(gguf, "LAZY_BYTES", 100 * GB)
    have(models, "A", 20 * GB)
    have(models, "B", 25 * GB)
    models.handle({"action": "load", "model": "A"})
    models.handle({"action": "load", "model": "B"})
    assert models.server.loaded == ["B"]


def test_sleeping_model_keeps_its_place_only_when_it_can_wake_up(models, monkeypatch):
    monkeypatch.setattr(gguf, "LAZY_BYTES", 100 * GB)
    for name, size in (("A", 20), ("B", 2), ("C", 1), ("D", 15)):
        have(models, name, size * GB)
    models.handle({"action": "load", "model": "C"})
    models.server.asleep = ["A"]
    models.handle({"action": "load", "model": "B"})
    assert models.server.active() == ["C", "B", "A"]
    models.handle({"action": "load", "model": "D"})
    assert models.server.active() == ["C", "B", "D"]


def test_model_that_never_fits_says_so(models, monkeypatch):
    monkeypatch.setattr(gguf, "LAZY_BYTES", 100 * GB)
    have(models, "A", 50 * GB)
    models.handle({"action": "load", "model": "A"})
    assert "needs 66 GB of memory and 40 GB is free" in models.state()["error"]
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


def test_a_model_that_drafts_guesses_two_words_ahead(models):
    have(models, "A")
    have(models, "B")
    have(models, "C", options={"spec-draft-n-max": "1"})
    for name in ("B", "C"):
        write_gguf(models.library.folder / name / f"{name}.gguf", GB, llama__nextn_predict_layers=1)
    models._write_presets()
    plain, two, own = models.server.presets.read_text().split("\n\n")[:3]
    assert "spec-" not in plain
    assert "spec-type = draft-mtp\nspec-draft-n-max = 2" in two
    assert "spec-draft-n-max = 1" in own and own.count("n-max") == 1


def cache_lines(models):
    return [line for line in models.server.presets.read_text().splitlines() if line.startswith(("cache-ram", "ctx-ch"))]


@pytest.mark.parametrize(
    "room, size", [(100, 8192), (16, 8192), (15.9, 6144), (8, 4096), (7.9, 2048), (0, 2048), (-5, 2048)]
)
def test_old_conversations_get_less_when_memory_is_short(room, size):
    assert companion.cache_size(room * GB) == size


def test_a_model_keeps_what_llama_cpp_keeps_by_itself_when_there_is_room(models):
    have(models, "A", 2 * GB)
    models.handle({"action": "load", "model": "A"})
    assert cache_lines(models) == ["cache-ram = 8192", "ctx-checkpoints = 32"]
    assert shown(models)["cache"] == {"mb": 8192, "checkpoints": 32, "most": True}


def test_short_normal_memory_falls_back_to_the_old_limit(models):
    models._ram = lambda: 5 * GB
    have(models, "A", 2 * GB)
    models.handle({"action": "load", "model": "A"})
    assert cache_lines(models) == ["cache-ram = 2048", "ctx-checkpoints = 8"]
    assert shown(models)["cache"] == {"mb": 2048, "checkpoints": 8, "most": False}


def test_place_for_another_model_stays_free(models):
    have(models, "A", 2 * GB)
    need = {"resident": 14 * GB, "per_token": 1000, "longest": 8192, "drafts": False}
    have(models, "B", need=need)
    models.handle({"action": "load", "model": "A"})
    assert shown(models)["cache"]["mb"] == 4096


def test_a_model_that_is_loaded_keeps_its_cache_until_it_loads_again(models):
    have(models, "A", 2 * GB)
    models.server.running, models.server.loaded = True, ["A"]  # by a version that did not write it down
    models._renew()
    assert cache_lines(models) == ["cache-ram = 2048", "ctx-checkpoints = 8"]
    models.handle({"action": "reload", "model": "A"})
    assert cache_lines(models) == ["cache-ram = 8192", "ctx-checkpoints = 32"]


def test_slots_are_asked_once_for_each_load(models):
    have(models, "A")
    assert shown(models)["slots"] is None
    models.handle({"action": "load", "model": "A"})
    assert shown(models)["slots"] == shown(models)["slots"] == {"count": 4, "context": 262144}
    assert models.server.calls.count(("slots", "A")) == 1
    models.server.loaded, models.server.asleep = [], ["A"]
    assert shown(models)["slots"]["count"] == 4 and models.server.calls.count(("slots", "A")) == 1
    models.handle({"action": "unload", "model": "A"})
    assert shown(models)["slots"] is None


def test_slots_without_an_answer_are_not_asked_for_ever(models, monkeypatch):
    have(models, "A")
    asked = []
    monkeypatch.setattr(models.server, "slots", asked.append)
    models.handle({"action": "load", "model": "A"})
    for _ in range(20):
        assert shown(models)["slots"] is None
    assert len(asked) == companion.SLOT_TRIES


def test_slots_are_read_from_the_server_and_never_load_a_model(tmp_path, monkeypatch):
    server = companion.Server(tmp_path, None, "key")
    asked = []
    monkeypatch.setattr(server, "_call", lambda path: asked.append(path) or [{"id": 0, "n_ctx": 65536}, {"id": 1, "n_ctx": 65536}])
    assert server.slots("A.1 b") == {"count": 2, "context": 65536}
    assert asked == ["/slots?model=A.1%20b&autoload=false"]
    for answer in ([], [{}], {"error": 1}):
        monkeypatch.setattr(server, "_call", lambda path, answer=answer: answer)
        assert server.slots("A") is None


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


def test_update_says_what_happened(models, monkeypatch):
    have(models, QWEN)
    models.server.running = True
    models.server.loaded = [QWEN]
    monkeypatch.setattr(models.engine, "builds", lambda: [100])
    monkeypatch.setattr(models.engine, "install", lambda on_change, cancelled: 100)
    models.handle({"action": "update"})
    assert models.state()["notice"] == "You already have the newest llama.cpp (100)."
    assert models.server.loaded == [QWEN]
    monkeypatch.setattr(models.engine, "install", lambda on_change, cancelled: 101)
    models.handle({"action": "update"})
    assert models.state()["notice"].startswith("llama.cpp is updated to 101. Your models were unloaded")
    models.handle({"action": "nothing"})
    assert models.state()["notice"] == ""


def test_graphics_memory_is_divided_over_programs(tmp_path):
    ours, hermes = tmp_path / "Odysseus" / "engine", tmp_path / "hermes"
    programs = {
        1: ours / "100" / "llama-server.exe",
        2: ours / "100" / "llama-server.exe",
        3: hermes / "runtimes" / "llama-server.exe",
        4: tmp_path / "opera.exe",
        5: tmp_path / "dwm.exe",
        7: tmp_path / "small.exe",
    }
    lines = [("pid_1_luid_0x0_0x1_phys_0", GB), ("pid_1_luid_0x0_0x2_phys_0", GB), ("pid_2_luid", 5 * GB)]
    lines += [("pid_3_x", 24 * GB), ("pid_4_x", GB), ("pid_5_x", GB), ("pid_6_x", GB), ("pid_7_x", 5), (None, 9)]
    use = companion_gpu.split(companion_gpu.add_up(lines), programs.get, ours, hermes)
    assert (use["ours"], use["hermes"]) == (7 * GB, 24 * GB)
    assert use["others"] == [{"name": "Windows", "bytes": 2 * GB}, {"name": "opera", "bytes": GB}]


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


def test_free_memory_is_read_from_llama_cpp(tmp_path, monkeypatch):
    lines = b"Available devices:\r\n  CUDA0: RTX (6144-core GPU) (112363 MiB, 112163 MiB free)\r\n"
    answer = companion.subprocess.CompletedProcess([], 0, lines)
    monkeypatch.setattr(companion.subprocess, "run", lambda *_, **__: answer)
    made = companion.Engine(tmp_path)
    assert made.gpu_free(5) == 112163
    answer.stdout = b"Available devices:"
    assert made.gpu_free(5) is None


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
    server.start(5)
    assert seen["command"][seen["command"].index("--models-max") + 1] == "1"
    server.start(5, 1000)
    assert seen["command"][seen["command"].index("--models-memory-margin") + 1] == "1000"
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


def long_model(models, name="A"):
    have(models, name, need={"resident": GB, "per_token": 40000, "longest": 262144, "drafts": False})


def shown(models, name="A"):
    return next(model for model in models.state()["models"] if model["id"] == name)


def test_choices_for_the_conversation_follow_the_model_and_the_memory():
    need = {"resident": GB, "per_token": 40000, "longest": 131072}
    choices = gguf.context_choices(need, 0, 6 * GB)
    assert [(choice["size"], choice["fits"]) for choice in choices] == [
        (131072, False),
        (65536, True),
        (32768, True),
    ]
    assert choices[1]["bytes"] == 65536 * 40000
    short = gguf.context_choices({**need, "longest": 16384}, 0, 100 * GB)
    assert [choice["size"] for choice in short] == [16384, 8192]


def test_chosen_conversation_length_is_never_passed():
    need = {"resident": GB, "per_token": 40000, "longest": 262144}
    assert gguf.context_size(need, 0, 100 * GB) == 262144
    assert gguf.context_size(need, 0, 100 * GB, 65536) == 65536
    assert gguf.context_size(need, 0, 4 * GB, 65536) == 16384


def test_chosen_length_counts_when_the_model_loads(models):
    long_model(models)
    models.handle({"action": "context", "model": "A", "context": 65536})
    assert "ctx-size = 65536" in models.server.presets.read_text()
    models.handle({"action": "load", "model": "A"})
    model = shown(models)
    assert (model["context"], model["chosen"], model["again"]) == (65536, 65536, False)
    models.handle({"action": "context", "model": "A", "context": 0})
    models.handle({"action": "reload", "model": "A"})
    model = shown(models)
    assert (model["context"], model["chosen"], model["again"]) == (262144, 0, False)


def test_loaded_model_keeps_its_length_until_it_loads_again(models):
    long_model(models)
    models.handle({"action": "load", "model": "A"})
    before = shown(models)["memory"]
    models.handle({"action": "context", "model": "A", "context": 32768})
    model = shown(models)
    assert (model["context"], model["chosen"], model["again"]) == (262144, 32768, True)
    assert model["memory"] == before and models.server.loaded == ["A"]
    models.handle({"action": "reload", "model": "A"})
    model = shown(models)
    assert (model["context"], model["again"]) == (32768, False)
    assert model["memory"] < before and models.server.loaded == ["A"]


@pytest.mark.parametrize("size", [1000, -1, "65536", True, None, 524288])
def test_other_lengths_are_refused(models, size):
    long_model(models)
    models.handle({"action": "context", "model": "A", "context": size})
    assert models.state()["error"] == "This length is not possible for this model."
    assert shown(models)["chosen"] == 0


def test_state_reports_whether_each_model_can_see_images(models):
    have(models, "TextOnly")
    have(models, "Vision")
    vision = models.library.all()["Vision"]
    vision["files"].append({"name": "mmproj-Vision-F16.gguf", "size": 1234})
    models.library.put("Vision", vision)

    assert shown(models, "TextOnly")["images"] is False
    assert shown(models, "Vision")["images"] is True


def test_write_state_exports_redacted_server_log_tail(models):
    models.server.log = models.folder / "server.log"
    prev_log = models.folder / "server.previous.log"
    secret = models._key

    prev_log.write_text(f"prev noise\nauth={secret}\n", encoding="utf-8")
    models.server.log.write_text("x" * 70_000 + f"\ncurrent line token={secret}\n", encoding="utf-8")

    models.write_state()

    exported = models.shared / "server.log"
    assert exported.exists()
    content = exported.read_text(encoding="utf-8")
    assert "=== Previous server.log ===" in content
    assert "=== Current server.log ===" in content
    assert secret not in content
    assert "[REDACTED]" in content
    assert "current line token=[REDACTED]" in content
    # Current tail is capped around 64_000 bytes (not the full 70_000+ bytes).
    assert len(content) < 66_000

    # Unchanged logs do not rewrite shared/server.log on subsequent write_state() calls.
    mtime_ns = exported.stat().st_mtime_ns
    models.write_state()
    assert exported.stat().st_mtime_ns == mtime_ns

