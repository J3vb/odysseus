"""The route between the Cookbook and the local models of Odysseus Companion."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.middleware import INTERNAL_TOOL_HEADER, require_admin
from routes import laptop_models_routes as routes
from src import llm_core, local_answers

GB = 1 << 30
MODEL = {"id": "A-Q4", "status": "ready"}
STATE = {"time": 1, "server": "running", "port": 18460, "models": [MODEL], "found": [], "error": ""}


class World:
    def __init__(self, folder):
        self.folder = folder / "laptop-models"
        (self.folder / "requests").mkdir(parents=True)
        self.registered = []
        self.now = 0
        self.models = routes.LaptopModels(
            folder, lambda *what: self.registered.append(what), lambda: self.now
        )
        app = FastAPI()
        app.include_router(routes.setup_laptop_models_routes(self.models))
        app.dependency_overrides[require_admin] = lambda: None
        self.client = TestClient(app)

    def tell(self, **changes):
        (self.folder / "state.json").write_text(json.dumps({**STATE, **changes}))

    def measure(self):
        gpu = {"name": "RTX Spark N1X", "total_mb": 64000, "used_mb": 4000}
        stats = {"time": 1, "gpu": gpu, "ram": {"total_mb": 65536, "used_mb": 32768}}
        (self.folder.parent / "laptop-meter.json").write_text(json.dumps(stats))

    def requests(self):
        return [json.loads(path.read_text()) for path in sorted(self.folder.glob("requests/*"))]

    def post(self, **body):
        return self.client.post("/api/laptop-models", json=body)


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_without_companion_nothing_can_be_asked(world):
    assert world.client.get("/api/laptop-models").json()["companion"] is False
    assert world.post(action="start").status_code == 409
    assert world.requests() == []


def test_companion_that_stopped_is_noticed(world):
    world.tell()
    assert world.models.read()["companion"] is True
    world.now = 60
    assert world.models.read()["companion"] is False


def test_clicks_are_passed_on_in_order(world):
    world.tell()
    assert world.post(action="load", model="A-Q4").json()["waiting"] is True
    world.post(action="install", repo="a/b", files=["x.gguf"], run=True, model="ignored")
    world.post(action="stop")
    assert world.requests() == [
        {"action": "load", "model": "A-Q4"},
        {"action": "install", "repo": "a/b", "files": ["x.gguf"], "run": True},
        {"action": "stop"},
    ]


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"action": "delete", "model": "../x"}, 404),
        ({"action": "adopt", "model": "A-Q4"}, 404),
        ({"action": "install", "repo": "../../x", "files": ["x.gguf"]}, 422),
        ({"action": "install", "repo": "a/b"}, 422),
        ({"action": "format"}, 422),
    ],
)
def test_wrong_requests_are_refused(world, body, status):
    world.tell()
    assert world.post(**body).status_code == status
    assert world.requests() == []


LOADED = {**MODEL, "status": "loaded", "slots": {"count": 4, "context": 262144}}


def test_answers_at_once_are_chosen_here_and_not_by_the_companion(world):
    world.tell(models=[LOADED, {"id": "B", "status": "ready"}])
    assert [model["answers"] for model in world.models.read()["models"]] == [1, 1]
    chosen = world.post(action="answers", model="A-Q4", answers=2)
    assert chosen.status_code == 200
    assert [model["answers"] for model in chosen.json()["models"]] == [2, 1]
    assert world.requests() == [] and chosen.json()["waiting"] is False
    # The chats find the choice under the name their gate gives this server.
    gate = llm_core._local_model_gate_key("http://host.docker.internal:18460/v1/chat/completions")
    assert json.loads((world.folder / "answers.json").read_text()) == {gate: {"A-Q4": 2}}
    assert local_answers.Answers(world.folder / "answers.json").limit(gate, "A-Q4") == 2
    assert world.post(action="answers", model="A-Q4", answers=1).json()["models"][0]["answers"] == 1


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"model": "A-Q4", "answers": 3}, 422),
        ({"model": "A-Q4", "answers": 8}, 422),
        ({"model": "A-Q4", "answers": 0}, 422),
        ({"model": "nobody", "answers": 2}, 404),
        ({"model": "two", "answers": 4}, 422),
    ],
)
def test_wrong_numbers_of_answers_are_refused(world, body, status):
    world.tell(models=[LOADED, {**LOADED, "id": "two", "slots": {"count": 2, "context": 131072}}])
    assert world.post(action="answers", **body).status_code == status
    assert not (world.folder / "answers.json").exists()


def test_the_speed_test_hears_the_address_the_screen_and_the_power(world):
    assert world.models.server() is None
    assert world.models.conditions() == {"screen": None, "power": None}
    world.tell(screen="on", power="battery")
    assert world.models.server() is None
    (world.folder / "key").write_text("secret\n")
    assert world.models.server() == ("http://host.docker.internal:18460/v1", "secret")
    assert world.models.conditions() == {"screen": "on", "power": "battery"}
    now = world.models.read()
    assert (now["screen"], now["power"]) == ("on", "battery")
    world.tell(server="stopped", screen="off", power="mains")
    assert world.models.server() is None
    assert world.models.conditions() == {"screen": "off", "power": "mains"}
    # A state without a real port is no address, and no reason to stop showing the models.
    for port in (None, "18460@example.test", True, 0, 70000):
        world.tell(port=port, models=[LOADED])
        assert world.models.server() is None
        assert world.models.read()["models"][0]["answers"] == 1
        assert world.post(action="answers", model="A-Q4", answers=2).status_code == 409
    # A Companion that stopped does not know how the screen is now.
    world.now = 60
    assert world.models.conditions() == {"screen": None, "power": None}
    assert world.models.read()["screen"] is None


def test_models_cannot_use_this_route(world):
    world.tell()
    answer = world.client.get("/api/laptop-models", headers={INTERNAL_TOOL_HEADER: "x"})
    assert answer.status_code == 403


def test_server_is_registered_once_and_again_after_a_change(world):
    world.tell()
    world.models.read()
    assert world.registered == []
    (world.folder / "key").write_text("secret")
    world.models.read()
    answer = world.client.get("/api/laptop-models")
    assert world.registered == [(18460, "secret", ["A-Q4"])]
    assert "secret" not in answer.text
    world.tell(time=2, models=[MODEL, {"id": "B", "status": "downloading"}])
    world.models.read()
    assert len(world.registered) == 1
    world.tell(time=3, models=[MODEL, {"id": "B", "status": "loaded"}])
    world.models.read()
    assert world.registered[-1] == (18460, "secret", ["A-Q4", "B"])


def test_versions_group_parts_and_add_the_image_file():
    files = [
        ("README.md", 1),
        ("M-Q8_0-00001-of-00002.gguf", 10),
        ("M-Q8_0-00002-of-00002.gguf", 10),
        ("sub/M-UD-IQ4_XS.gguf", 5),
        ("M-Q6_K-00001-of-00002.gguf", 5),
        ("mmproj-F32.gguf", 4),
        ("mmproj-F16.gguf", 2),
        ("imatrix_x.gguf", 1),
    ]
    found = routes.group_versions([{"rfilename": name, "size": size} for name, size in files])
    assert [(version["quant"], version["size"]) for version in found] == [("UD-IQ4_XS", 7), ("Q8_0", 22)]
    assert found[1]["files"] == [
        "M-Q8_0-00001-of-00002.gguf",
        "M-Q8_0-00002-of-00002.gguf",
        "mmproj-F16.gguf",
    ]
    assert found[0]["id"] == "M-UD-IQ4_XS"


@pytest.mark.parametrize(
    ("size", "room", "label"),
    [(10, 20, "fits"), (19, 20, "later"), (70, 20, "too_big"), (10, None, "unknown")],
)
def test_fit(size, room, label):
    assert routes.fit(size * GB, room and room * GB, {"total_mb": 64000}) == label


def test_versions_are_shown_with_their_fit(world, monkeypatch):
    async def files(repo):
        return [{"rfilename": "M-Q4_K_M.gguf", "size": 5 * GB}]

    monkeypatch.setattr(routes, "hub_files", files)
    world.tell(room_bytes=20 * GB, free_bytes=9)
    world.measure()
    answer = world.client.get("/api/laptop-models/versions", params={"repo": "a/b"}).json()
    assert answer["versions"][0]["fit"] == "fits"
    assert world.client.get("/api/laptop-models/versions?repo=x").status_code == 422


def test_changed_versions_of_a_model_are_left_out():
    found = [
        "Mungert/DMind-3-GGUF",
        "MaziyarPanahi/Meta-Llama-3.1-8B-Instruct-GGUF",
        "mlabonne/Meta-Llama-3.1-8B-Instruct-abliterated-GGUF",
        "bartowski/Meta-Llama-3.1-8B-Instruct-GGUF",
        "unsloth/Llama-3.1-8B-Instruct-GGUF",
    ]
    assert routes.same_model(found, "meta-llama/Llama-3.1-8B-Instruct") == [found[4], found[3], found[1]]
    assert routes.same_model(["bartowski/openai_gpt-oss-20b-GGUF"], "openai/gpt-oss-20b")


def test_helper_files_are_not_versions():
    names = ["eagle3-gpt-oss-20b-Q8_0.gguf", "gpt-oss-20b-MXFP4.gguf", "MTP/mtp-x-Q8_0.gguf"]
    found = routes.group_versions([{"rfilename": name, "size": 1} for name in names])
    assert [version["quant"] for version in found] == ["MXFP4"]


def test_gguf_version_of_someone_else_is_found(world, monkeypatch):
    async def files(repo):
        if repo == "gone/M-GGUF":
            raise routes.HTTPException(404)
        name = "M-Q4_K_M.gguf" if repo == "good/M-GGUF" else "model.safetensors"
        return [{"rfilename": name, "size": GB}]

    async def others(repo):
        return ["gone/M-GGUF", "empty/M-GGUF", "good/M-GGUF"] if repo == "maker/M" else []

    monkeypatch.setattr(routes, "hub_files", files)
    monkeypatch.setattr(routes, "gguf_repos", others)
    found = world.client.get("/api/laptop-models/versions", params={"repo": "maker/M"}).json()
    assert (found["repo"], found["versions"][0]["quant"]) == ("good/M-GGUF", "Q4_K_M")
    nothing = world.client.get("/api/laptop-models/versions", params={"repo": "maker/N"}).json()
    assert (nothing["repo"], nothing["versions"]) == ("maker/N", [])


def test_moving_chats_needs_a_running_server(world):
    moved = []

    class Switch:
        def count_elsewhere(self, url, models):
            return {"server": "Hermes", "models": models, "projects": 1, "chats": 0}

        def move_here(self, url, models):
            moved.append((url, models))

    world.models._switch = Switch()
    (world.folder / "key").write_text("secret")
    assert world.client.post("/api/laptop-models/move-here").status_code == 409
    world.tell(server="stopped")
    assert world.client.get("/api/laptop-models").json()["elsewhere"] is None
    world.now += 1
    world.tell(time=2)
    found = world.client.get("/api/laptop-models").json()["elsewhere"]
    assert found["server"] == "Hermes"
    assert world.client.post("/api/laptop-models/move-here").status_code == 200
    assert moved == [("http://host.docker.internal:18460/v1", found["models"])]


def test_cookbook_ranks_for_the_laptop_only_while_companion_runs(world):
    container = {"has_gpu": False, "gpu_vram_gb": 0, "total_ram_gb": 31.3, "cpu_cores": 20}
    assert world.models.hardware(container) is container
    world.tell()
    world.measure()
    system = world.models.hardware(container)
    assert (system["laptop"], system["gpu_name"]) == (True, "RTX Spark N1X")
    assert (system["gpu_vram_gb"], system["total_ram_gb"]) == (62.5, 64.0)
    assert system["cpu_cores"] == 20


def test_length_of_the_conversation_is_passed_on(world):
    world.tell()
    world.post(action="context", model="A-Q4", context=65536)
    world.post(action="reload", model="A-Q4", context=5)
    assert world.requests() == [
        {"action": "context", "model": "A-Q4", "context": 65536},
        {"action": "reload", "model": "A-Q4"},
    ]
    assert world.post(action="context", model="A-Q4", context=-1).status_code == 422
    assert world.post(action="context", model="B").status_code == 404
