"""Pictures in Projects: from the tool of a thread to Odysseus Companion and back, with a stand-in for the model."""
import asyncio
import json
import sys
import tarfile
import threading
import time
import zipfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import companion_pictures as companion
from routes.laptop_pictures_routes import setup_laptop_pictures_routes
from src.project_threads import pictures
from src.project_threads.git_ops import GitError
from src.project_threads.pictures import MAKE_PICTURES, Laptop
from src.project_threads.tools import ToolError
from tests.test_project_threads import FakeModel, call, git, repo, settle, setup  # noqa: F401

GB = companion.GB
PNG = b"\x89PNG\r\n\x1a\n"
ENGINE = """
import json, sys, time
from pathlib import Path
work = Path(sys.argv[sys.argv.index("--work") + 1])
job = json.loads((work / "job.json").read_text())
if "slow" in job["prompt"]:
    time.sleep(30)
if "crash" in job["prompt"]:
    sys.exit(3)
for number in range(1, job["count"] + 1):
    (work / f"{number}.png").write_bytes(b"\\x89PNG\\r\\n\\x1a\\n" + f"{job['prompt']} {job['width']} {number}".encode())
"""


class Memory:
    free = 20 * GB

    def __call__(self):
        return self.free


@pytest.fixture
def laptop_side(tmp_path, monkeypatch):
    program = tmp_path / "engine.py"
    program.write_text(ENGINE)
    monkeypatch.setattr(companion, "ENGINE", program)
    side = companion.Pictures(tmp_path / "shared", tmp_path / "local", Memory(), sys.executable)
    companion.write_json(side.folder / "installed.json", {"program": companion.PROGRAM, "model": companion.REVISION})
    return side


@pytest.fixture
def laptop(laptop_side, monkeypatch):
    """The side of Odysseus, with a Companion that looks for requests all the time."""
    monkeypatch.setattr(pictures, "_LOOK_S", 0.02)
    end = threading.Event()

    def work():
        workers = []
        while not end.wait(0.02):
            for request in laptop_side.take_requests():
                workers.append(threading.Thread(target=laptop_side.handle, args=(request,)))
                workers[-1].start()
        for worker in workers:
            worker.join()

    thread = threading.Thread(target=work)
    thread.start()
    yield Laptop(laptop_side.shared, lambda: {"available": True, "stale": False, **laptop_side.state()})
    end.set()
    thread.join()


def request(**changes):
    return {"action": "make", "id": "a" * 32, "prompt": "a ship", "count": 1, "shape": "square", **changes}


def result_of(side, name="a" * 32):
    return json.loads((side.made / name / "result.json").read_text())


# Odysseus Companion

def test_pictures_arrive_and_nothing_stays_behind(laptop_side):
    laptop_side.handle(request(count=2, shape="wide"))
    assert result_of(laptop_side)["ok"]
    assert (laptop_side.made / ("a" * 32) / "2.png").read_bytes() == PNG + b"a ship 1344 2"
    assert not (laptop_side.folder / "work").exists()
    assert laptop_side.state()["status"] == "ready"


@pytest.mark.parametrize("change", [
    {"prompt": ""}, {"prompt": "x" * 3000}, {"prompt": 5}, {"count": 0}, {"count": 9}, {"count": True}, {"shape": "huge"}])
def test_a_wrong_request_is_refused(laptop_side, change):
    laptop_side.handle(request(**change))
    assert result_of(laptop_side)["error"] and not result_of(laptop_side)["ok"]


@pytest.mark.parametrize("name", ["../../x", "", None, "A" * 32])
def test_a_wrong_id_writes_nothing(laptop_side, name):
    laptop_side.handle(request(id=name))
    assert not list(laptop_side.made.iterdir())


def test_no_start_without_room_and_a_sleeping_model_counts(laptop_side):
    models_state = laptop_side.shared.parent / "laptop-models" / "state.json"
    models_state.parent.mkdir()
    models_state.write_text(json.dumps({"models": [{"status": "sleeping", "memory": 8 * GB}, {"status": "loaded", "memory": 9 * GB}]}))
    assert laptop_side.room() == 12 * GB
    laptop_side.handle(request())
    assert result_of(laptop_side)["why"] == "memory"


def test_the_program_stops_when_the_memory_runs_out(laptop_side):
    def soon():
        time.sleep(0.5)
        laptop_side._memory.free = 2 * GB

    threading.Thread(target=soon).start()
    started = time.monotonic()
    laptop_side.handle(request(prompt="slow"))
    assert result_of(laptop_side)["why"] == "memory" and time.monotonic() - started < 10


def test_a_crash_is_told(laptop_side):
    laptop_side.handle(request(prompt="crash"))
    assert "engine.log" in result_of(laptop_side)["error"]


def test_cancel_stops_the_program(laptop_side):
    worker = threading.Thread(target=laptop_side.handle, args=(request(prompt="slow"),))
    worker.start()
    time.sleep(0.5)
    (laptop_side.requests / "1.json").write_text(json.dumps({"action": "cancel", "id": "a" * 32}))
    assert laptop_side.take_requests() == []
    worker.join(10)
    assert not worker.is_alive() and not list(laptop_side.made.iterdir())


def test_delete_and_unknown_requests(laptop_side):
    (laptop_side.folder / "model").mkdir()
    laptop_side.handle({"action": "format"})
    assert laptop_side.state()["error"]
    laptop_side.handle({"action": "delete"})
    assert laptop_side.state()["status"] == "absent" and not (laptop_side.folder / "model").exists()


def test_python_and_its_packages_become_one_folder(tmp_path):
    (tmp_path / "python").mkdir()
    (tmp_path / "python/python.exe").write_text("new")
    with tarfile.open(tmp_path / "p.tar.gz", "w:gz") as file:
        file.add(tmp_path / "python", "python")
    with zipfile.ZipFile(tmp_path / "a.whl", "w") as file:
        for name in ("a/__init__.py", "a-1.data/data/share/a.1", "../out.py"):
            file.writestr(name, "x")
    place = tmp_path / "program"
    place.mkdir()
    (place / "old").write_text("old")
    companion.unpack_program([tmp_path / "p.tar.gz", tmp_path / "a.whl"], place)
    site = place / "Lib/site-packages"
    assert sorted(item.name for item in site.iterdir()) == ["a", "out.py"]
    assert (place / "python.exe").exists() and not (place / "old").exists() and not (tmp_path / "program.unpacked").exists()


def test_every_file_is_pinned():
    files = [*companion.program_files(), *companion.model_files()]
    assert len({file["name"] for file in files}) == len(files) == 66 + 19
    assert all(file["url"].startswith("https://") and len(file["sha256"]) == 64 and file["size"] > 0 for file in files)


def test_install_only_brings_what_is_missing(laptop_side, monkeypatch):
    brought = []

    def bring(files, coming, progress, before, cancelled):
        brought.append(coming.name)
        coming.mkdir()
        return before

    monkeypatch.setattr(companion, "bring_in", bring)
    companion.write_json(laptop_side.folder / "installed.json", {"program": companion.PROGRAM, "model": "old"})
    assert laptop_side.state()["status"] == "absent"
    laptop_side.handle({"action": "install"})
    assert (laptop_side.state()["error"], laptop_side.state()["status"]) == ("", "ready")
    assert brought == ["model.new"]


# A thread and the main chat

def make(**changes):
    return call("make_pictures", **{"description": "a ship", "name": "ship", **changes})


async def start(setup, laptop, *steps):
    runner, project, fake = setup
    runner.pictures.laptop = laptop
    fake.script["thread"] = [*steps]
    return runner.start_thread(project, "Pictures", "make a ship")["id"]


@pytest.mark.asyncio
async def test_a_thread_makes_shows_and_saves_pictures(setup, laptop):
    runner, project, fake = setup
    chat_id = await start(setup, laptop, [make(count=2)], [call("save_picture", name="ship.png", path="art/ship.png")],
                          [call("save_picture", name="other.png", path="art/x.png")], [{"delta": "Done"}])
    await settle(runner)
    chat, messages = runner.store.get_chat(chat_id), runner.store.list_messages(chat_id)
    assert chat["status"] == "done" and chat["change_count"].startswith("1 ")
    made = next(message for message in messages if message["meta"].get("name") == "make_pictures")
    assert [item["name"] for item in made["meta"]["pictures"]] == ["ship.png", "ship 2.png"]
    assert "no picture with the name" in messages[-2]["content"]
    assert (Path(runner.clone_path(chat)) / "art/ship.png").read_bytes().startswith(PNG)
    assert [item["kind"] for item in runner.store.list_shown_files(project["id"])] == ["image", "image"]
    seen = [part for message in fake.requests[1][1] if isinstance(message["content"], list) for part in message["content"]]
    assert "What you just made" in seen[0]["text"] and sum(part["type"] == "image_url" for part in seen) == 2


@pytest.mark.asyncio
async def test_a_thread_waits_for_memory_and_goes_on_by_itself(setup, laptop, laptop_side):
    runner, _, _ = setup
    laptop_side._memory.free = 7 * GB
    chat_id = await start(setup, laptop, [make()], [{"delta": "Done"}])
    await settle(runner)
    chat = runner.store.get_chat(chat_id)
    assert chat["status"] == "waiting" and "free memory" in chat["summary"]
    assert runner.pictures.shown(chat)["free"] == 7 * GB
    runner.pictures.look()
    assert not runner.is_working(chat_id)
    laptop_side._memory.free = 18 * GB
    runner.pictures.look()
    await settle(runner)
    chat = runner.store.get_chat(chat_id)
    assert chat["status"] == "done" and runner.pictures.shown(chat) is None and not chat["asked"]
    results = [message for message in runner.store.list_messages(chat_id) if message["role"] == "tool"]
    assert len(results) == 1 and results[0]["meta"]["ok"]


@pytest.mark.asyncio
async def test_the_user_goes_on_without_pictures(setup, laptop, laptop_side):
    runner, _, _ = setup
    laptop_side._memory.free = 7 * GB
    chat_id = await start(setup, laptop, [make()], [{"delta": "Done"}])
    await settle(runner)
    question = runner.pictures.shown(runner.store.get_chat(chat_id))["id"]
    with pytest.raises(GitError):
        runner.pictures.go_on_without(chat_id, "other")
    with pytest.raises(GitError):
        runner.commands.answer({"id": "x"}, chat_id, question, "once")
    runner.pictures.go_on_without(chat_id, question)
    await settle(runner)
    result = next(message for message in runner.store.list_messages(chat_id) if message["role"] == "tool")
    assert "without pictures" in result["content"] and runner.store.get_chat(chat_id)["status"] == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["message", "stop"])
async def test_a_message_or_stop_ends_the_waiting(setup, laptop, laptop_side, how):
    runner, _, _ = setup
    laptop_side._memory.free = 7 * GB
    chat_id = await start(setup, laptop, [make()], [{"delta": "Done"}])
    await settle(runner)
    if how == "stop":
        await runner.stop(chat_id)
    else:
        runner.send(chat_id, "leave it")
    await settle(runner)
    chat = runner.store.get_chat(chat_id)
    assert chat["status"] == ("stopped" if how == "stop" else "done") and not chat["asked"]
    result = next(message for message in runner.store.list_messages(chat_id) if message["role"] == "tool")
    assert result["meta"]["name"] == "make_pictures" and not result["meta"]["ok"]


@pytest.mark.asyncio
async def test_the_main_chat_makes_pictures_but_does_not_wait(setup, laptop, laptop_side):
    runner, project, fake = setup
    runner.pictures.laptop = laptop
    main = runner.store.main_chat(project["id"])["id"]
    fake.script["main"] = [[make()], [{"delta": "Look"}], [make()], [{"delta": "No room"}]]
    runner.send(main, "a ship please")
    await settle(runner)
    laptop_side._memory.free = 7 * GB
    runner.send(main, "another")
    await settle(runner)
    results = [message for message in runner.store.list_messages(main) if message["role"] == "tool"]
    assert [message["meta"]["ok"] for message in results] == [True, False]
    assert "17 GB must be free" in results[1]["content"] and runner.store.get_chat(main)["status"] == "idle"


@pytest.mark.asyncio
async def test_without_the_model_there_is_no_tool(setup, laptop, laptop_side):
    runner, _, fake = setup
    laptop_side.handle({"action": "delete"})
    await start(setup, laptop, [{"delta": "Done"}])
    await settle(runner)
    assert not {"make_pictures", "save_picture"} & fake.requests[0][2]


@pytest.mark.asyncio
async def test_stop_while_pictures_are_made(setup, laptop, laptop_side):
    runner, _, _ = setup
    chat_id = await start(setup, laptop, [make(description="slow")])
    while laptop_side.state()["status"] != "making":
        await asyncio.sleep(0.02)
    await runner.stop(chat_id)
    assert runner.store.get_chat(chat_id)["status"] == "stopped"
    for _ in range(200):
        if laptop_side.state()["status"] == "ready":
            break
        await asyncio.sleep(0.02)
    assert laptop_side.state()["status"] == "ready"


@pytest.mark.parametrize("arguments", [
    {"description": ""}, {"description": "x" * 2001}, {"count": 5}, {"count": "many"}, {"count": True}, {"shape": "round"}])
def test_wrong_arguments_are_told(arguments):
    with pytest.raises(ToolError):
        pictures.Pictures._read({"description": "a", "name": "b", **arguments})


def test_names_are_cleaned():
    read = pictures.Pictures._read
    assert read({"description": " a ", "name": "../../x y.png", "count": "2"}) == ("a", "x y", 2, "square")
    assert read({"description": "a", "name": "///"})[1] == "picture"
    assert MAKE_PICTURES["function"]["name"] in pictures.Pictures.names


# The page

def test_the_page_can_only_ask_for_known_things(laptop_side):
    from core.middleware import require_admin
    from routes.odysseus_update_routes import require_person

    known = {"available": True, "stale": False, **laptop_side.state()}
    app = FastAPI()
    app.include_router(setup_laptop_pictures_routes(Laptop(laptop_side.shared, lambda: known)))
    client = TestClient(app)
    assert client.get("/api/laptop-pictures").status_code in (401, 403)
    app.dependency_overrides = {require_admin: lambda: None, require_person: lambda: None}
    assert client.get("/api/laptop-pictures").json()["status"] == "ready"
    assert client.post("/api/laptop-pictures", json={"action": "make"}).status_code == 422
    assert client.post("/api/laptop-pictures", json={"action": "install"}).json()["waiting"]
    known["stale"] = True
    assert client.post("/api/laptop-pictures", json={"action": "delete"}).status_code == 409
