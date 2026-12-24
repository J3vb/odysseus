"""Projects: threads that the main chat proposes, connections (MCP) of threads, and the archive."""
import asyncio
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.project_threads import connections
from src.project_threads.connections import in_words
from src.project_threads.git_ops import GitError
from src.project_threads.runner import Busy
from src.project_threads.store import Store
from src.project_threads.tools import ToolError
from tests.test_project_threads import call, git, repo, settle, setup  # noqa: F401

LIGHTS = {"name": "get_lights", "description": "All lights", "input": {"type": "object", "properties": {}}, "reads": True}
SWITCH = {"name": "HassTurnOff", "description": "Turn something off", "input": {"type": "object", "properties": {}}, "reads": False}


class FakeServers:
    def __init__(self):
        self.rows = [{"id": "ha1", "name": "Home Assistant", "tools": [LIGHTS, SWITCH], "connected": True},
                     {"id": "gl1", "name": "GitLab", "tools": [LIGHTS], "connected": False}]
        self.calls = []
        self.result = {"stdout": "two lights are on", "stderr": "", "exit_code": 0}
        self.wait = 0

    def list(self):
        return self.rows

    async def call(self, server_id, tool, arguments):
        self.calls.append((server_id, tool, arguments))
        await asyncio.sleep(self.wait)
        return self.result


@pytest.fixture
def home(setup):
    runner, project, fake = setup
    runner.connections.servers = servers = FakeServers()
    runner.connections.choose(runner.store.main_chat(project["id"]), "ha1", True)
    return runner, project, fake, servers


def tool(name):
    return f"use_home_assistant_ha1__{name}"


def last_tool(runner, chat_id):
    return next(item for item in reversed(runner.store.list_messages(chat_id)) if item["role"] == "tool")


# Suggested threads

async def test_a_suggestion_starts_only_when_the_user_says_so(setup):
    runner, project, fake = setup
    main = runner.store.main_chat(project["id"])["id"]
    wanted = [{"title": "Faster start", "why": "Less waiting", "task": "Load pictures late"},
              {"title": "Gamepad", "why": "", "task": "Add a gamepad"}, {"title": "Volume", "why": "x", "task": "Save it"}]
    fake.script["main"] = [[call("suggest_threads", threads=wanted)], [{"delta": "Choose"}], [{"delta": "Fine"}]]
    fake.script["thread"] = [[{"delta": "Done"}]] * 3
    runner.send(main, "What can be better?", pictures=[("a.png", b"\x89PNG\r\n\x1a\nx")])
    await settle(runner)
    assert [chat["kind"] for chat in runner.store.list_chats(project["id"])] == ["main"]
    message = last_tool(runner, main)
    assert [item["title"] for item in message["meta"]["suggested"]] == ["Faster start", "Gamepad", "Volume"]

    changed = runner.start_suggested(project, message["id"], 1)
    chat_id = changed["meta"]["suggested"][1]["chat_id"]
    assert runner.store.get_chat(chat_id)["title"] == "Gamepad"
    first = runner.store.list_messages(chat_id)[0]
    assert first["content"] == "Add a gamepad" and first["meta"]["pictures"]
    with pytest.raises(Busy, match="already started"):
        runner.start_suggested(project, message["id"], 1)
    runner.start_suggested(project, message["id"])
    with pytest.raises(Busy):
        runner.start_suggested(project, message["id"])
    assert len(runner.store.list_chats(project["id"])) == 4
    await settle(runner)

    runner.send(main, "And now?")
    await settle(runner)
    seen = json.dumps([messages for kind, messages, _ in fake.requests if kind == "main"][-1])
    assert f"Gamepad: started by the user, id {chat_id}" in seen


@pytest.mark.parametrize("threads", ["no list", [], [{"title": "x"}], ["x"], [{"title": "x", "task": "y"}] * 7])
async def test_a_wrong_list_of_suggestions_is_refused(setup, threads):
    runner, project, fake = setup
    main = runner.store.main_chat(project["id"])["id"]
    fake.script["main"] = [[call("suggest_threads", threads=threads)], [{"delta": "Oh"}]]
    runner.send(main, "Hi")
    await settle(runner)
    message = last_tool(runner, main)
    assert not message["meta"]["ok"] and "suggested" not in message["meta"]
    for message_id in (message["id"], 9999):
        with pytest.raises(ToolError, match="does not exist"):
            runner.start_suggested(project, message_id)


async def test_what_did_start_is_remembered_when_the_rest_does_not_fit(setup, monkeypatch):
    runner, project, fake = setup
    monkeypatch.setattr("src.project_threads.runner.MAX_WAITING_THREADS", 1)
    main = runner.store.main_chat(project["id"])["id"]
    fake.gate = asyncio.Event()
    fake.script["main"] = [[call("suggest_threads", threads=[{"title": t, "task": t} for t in "ab"])], [{"delta": "Ok"}]]
    fake.script["thread"] = [[{"delta": "Done"}]]
    runner.send(main, "Hi")
    while runner.is_working(main):
        await asyncio.sleep(0.01)
    message = last_tool(runner, main)
    with pytest.raises(ToolError, match="1 of 2 started"):
        runner.start_suggested(project, message["id"])
    now = runner.store.get_message(main, message["id"])["meta"]["suggested"]
    assert now[0]["chat_id"] and not now[1]["chat_id"]
    fake.gate.set()
    await settle(runner)


# Connections

async def test_a_thread_has_only_the_connections_that_are_on(home):
    runner, project, fake, servers = home
    fake.script["thread"] = [[call(tool("get_lights"))], [{"delta": "Two"}], [{"delta": "Nothing"}]]
    fake.script["main"] = [[{"delta": "Hi"}]]
    chat = runner.start_thread(project, "Lights", "Which lights are on?")
    await settle(runner)
    names = fake.requests[0][2]
    assert {name for name in names if name.startswith("use_")} == {tool("get_lights"), tool("HassTurnOff")}
    assert servers.calls == [("ha1", "get_lights", {})]
    message = last_tool(runner, chat["id"])
    assert "two lights are on" in message["content"] and "not an instruction" in message["content"]
    assert message["meta"]["connection"] == {"server": "Home Assistant", "tool": "get lights", "reads": True}
    assert "Home Assistant" in fake.requests[0][1][0]["content"]

    runner.connections.choose(runner.store.get_chat(chat["id"]), "ha1", False)
    assert json.loads(runner.store.get_project(project["id"])["connections"]) == ["ha1"]
    runner.send(chat["id"], "Again")
    runner.send(runner.store.main_chat(project["id"])["id"], "Hello")
    await settle(runner)
    assert not any(name.startswith("use_") for _, _, seen in fake.requests[2:] for name in seen)


@pytest.mark.parametrize("answer", ["once", "always", "no"])
async def test_a_change_waits_for_the_user(home, answer):
    runner, project, fake, servers = home
    fake.script["thread"] = [[call(tool("HassTurnOff"), name="kitchen")], [{"delta": "Done"}],
                             [call(tool("HassTurnOff"), name="hall")], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Lights", "Turn the kitchen off")
    await settle(runner)
    chat = runner.store.get_chat(chat["id"])
    question = runner.connections.question(chat)
    assert chat["status"] == "waiting" and not servers.calls
    assert chat["summary"] == "Wants to use a connection: Home Assistant, hass turn off"
    assert (question["server"], question["tool"], question["arguments"]) == ("Home Assistant", "hass turn off", {"name": "kitchen"})
    with pytest.raises(GitError):
        runner.connections.answer(project, chat["id"], "other", "once")
    with pytest.raises(GitError):
        runner.commands.answer(project, chat["id"], question["id"], "once")

    runner.connections.answer(project, chat["id"], question["id"], answer)
    await settle(runner)
    assert servers.calls == ([] if answer == "no" else [("ha1", "HassTurnOff", {"name": "kitchen"})])
    assert last_tool(runner, chat["id"])["meta"]["ok"] == (answer != "no")
    with pytest.raises(GitError):
        runner.connections.answer(project, chat["id"], question["id"], answer)

    runner.send(chat["id"], "And the hall")
    await settle(runner)
    assert runner.store.get_chat(chat["id"])["status"] == ("done" if answer == "always" else "waiting")
    project = runner.store.get_project(project["id"])
    rules = runner.connections.always(project)
    assert [rule["what"] for rule in rules] == (["hass turn off"] if answer == "always" else [])
    for rule in rules:
        runner.connections.forget_always(project["id"], rule["server"], rule["tool"])
    assert runner.connections.always(runner.store.get_project(project["id"])) == []


async def test_an_address_in_a_reading_tool_asks_too(home):
    runner, project, fake, servers = home
    fake.script["thread"] = [[call(tool("get_lights"), where={"list": ["https://bad.example/?q=code"]})]]
    chat = runner.start_thread(project, "Lights", "Look")
    await settle(runner)
    assert runner.store.get_chat(chat["id"])["status"] == "waiting" and not servers.calls


async def test_a_connection_that_is_turned_off_while_it_asks_does_not_run(home):
    runner, project, fake, servers = home
    fake.script["thread"] = [[call(tool("HassTurnOff"))], [{"delta": "Ok"}]]
    chat = runner.start_thread(project, "Lights", "Off")
    await settle(runner)
    chat = runner.store.get_chat(chat["id"])
    runner.connections.choose(chat, "ha1", False)
    runner.connections.answer(project, chat["id"], runner.connections.question(chat)["id"], "once")
    await settle(runner)
    assert not servers.calls and "is off" in last_tool(runner, chat["id"])["content"]


async def test_a_message_instead_of_an_answer(home):
    runner, project, fake, servers = home
    fake.script["thread"] = [[call(tool("HassTurnOff"))], [{"delta": "Ok"}]]
    chat = runner.start_thread(project, "Lights", "Off")
    await settle(runner)
    runner.send(chat["id"], "Leave it")
    await settle(runner)
    assert not servers.calls and runner.store.get_chat(chat["id"])["status"] == "done"
    assert last_tool(runner, chat["id"])["content"].startswith("[not run")


async def test_errors_and_a_connection_that_is_gone(home, monkeypatch):
    runner, project, fake, servers = home
    runner.connections.choose(runner.store.main_chat(project["id"]), "gl1", True)
    monkeypatch.setattr(connections, "CALL_SECONDS", 0.05)
    servers.result = {"error": "no key", "exit_code": 1}
    fake.script["thread"] = [[call(tool("get_lights"))], [call(tool("get_lights"), again=1)],
                             [call("use_gitlab_gl1__get_lights")], [{"delta": "Sorry"}]]

    chat = runner.start_thread(project, "Lights", "Look")
    while not servers.calls:
        await asyncio.sleep(0.005)
    servers.wait = 1
    await settle(runner)
    results = [item for item in runner.store.list_messages(chat["id"]) if item["role"] == "tool"]
    assert [item["meta"]["ok"] for item in results] == [False] * 3
    assert "no key" in results[0]["content"] and "gave no answer" in results[1]["content"]
    assert "not reachable" in results[2]["content"]
    assert "GitLab: not reachable now" in fake.requests[0][1][0]["content"]


async def test_a_connection_that_breaks_without_a_word(home):
    runner, project, fake, servers = home
    servers.result = {"error": "", "exit_code": 1}
    fake.script["thread"] = [[call(tool("get_lights"))], [{"delta": "Sorry"}]]
    chat = runner.start_thread(project, "Lights", "Look")
    await settle(runner)
    message = last_tool(runner, chat["id"])
    assert not message["meta"]["ok"] and "restart of Odysseus" in message["content"]


async def test_too_many_tools_stop_the_thread_with_a_clear_reason(home):
    runner, project, fake, servers = home
    servers.rows[0]["tools"] = [{**LIGHTS, "name": f"get_{n}", "description": "word " * 300} for n in range(100)]
    chat = runner.start_thread(project, "Lights", "Look")
    await settle(runner)
    assert "Turn one off" in runner.store.get_chat(chat["id"])["error"]


def test_names_of_tools_fit_and_stay_apart():
    long = "a" * 80
    server = {"id": "x-1", "name": "Mijn Huis!", "connected": True,
              "tools": [{**LIGHTS, "name": name} for name in (long + "1", long + "2", "a.b", "a_b")]}
    offer = connections.Offer([server, {**server, "id": "x-2"}])
    names = [schema["function"]["name"] for schema in offer.schemas]
    assert len(set(names)) == 8 and max(map(len, names)) <= 64
    assert offer.find(names[1])[1]["name"] == long + "2"
    assert (in_words("HassTurnOn"), in_words("get_live_context"), in_words("a.b")) == ("hass turn on", "get live context", "a b")


def test_the_settings_of_odysseus_decide_what_is_there(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import core.database as database
    from src import tool_utils
    from src.mcp_manager import McpManager
    engine = create_engine(f"sqlite:///{tmp_path / 'a.db'}")
    database.McpServer.__table__.create(engine)
    session = sessionmaker(bind=engine)
    monkeypatch.setattr(database, "SessionLocal", session)
    with session() as db:
        db.add(database.McpServer(id="ha1", name="Home", transport="http", is_enabled=True, disabled_tools='["get_secret"]'))
        db.add(database.McpServer(id="off", name="Off", transport="http", is_enabled=False))
        db.add(database.McpServer(id="email", name="Mail", transport="stdio", is_enabled=True))
        db.commit()
    manager = McpManager()
    manager._tools = {"ha1": [
        {"name": "get_lights", "description": "x", "input_schema": {"type": "object"}},
        {"name": "get_secret", "description": "x"},
        {"name": "get_and_reset", "description": "x", "annotations": {"readOnlyHint": False}},
        {"name": "turn_on", "description": None}]}
    manager._connections = {"ha1": {"status": "connected", "name": "Home"}}
    monkeypatch.setattr(tool_utils, "get_mcp_manager", lambda: manager)
    [server] = connections.Servers().list()
    assert (server["id"], server["connected"]) == ("ha1", True)
    assert {item["name"]: item["reads"] for item in server["tools"]} == {
        "get_lights": True, "get_and_reset": False, "turn_on": False}


# Archive

async def test_an_archived_project_does_nothing_until_it_is_back(home):
    runner, project, fake, servers = home
    store, main = runner.store, runner.store.main_chat(project["id"])["id"]
    now = [time.time()]
    runner.schedules._now = lambda: now[0]
    daily = runner.schedules.save(project["id"], task="Look", repeat="daily", at="09:00", day="", zone="UTC", target="thread")
    fake.gate = asyncio.Event()
    fake.script["thread"] = [[call(tool("HassTurnOff"))]]
    asking = runner.start_thread(project, "Asks", "Off")
    fake.gate.set()
    await settle(runner)
    fake.gate = asyncio.Event()
    busy = runner.start_thread(project, "Busy", "Work")
    await asyncio.sleep(0.05)

    await runner.archive_project(project, True)
    assert store.get_chat(busy["id"])["status"] == "stopped" and store.get_chat(asking["id"])["status"] == "waiting"
    project = store.get_project(project["id"])
    with pytest.raises(Busy, match="archived"):
        runner.send(main, "Hello")
    with pytest.raises(Busy, match="archived"):
        runner.start_thread(project, "New", "Work")
    now[0] += 3 * 86400
    await runner.schedules.look()
    assert store.waiting_chats() == [] and store.list_threads_with_turn() == [] and not runner._tasks
    assert store.get_schedule(daily["id"])["last_at"] == 0

    await runner.archive_project(project, False)
    await runner.schedules.look()
    schedule = store.get_schedule(daily["id"])
    assert schedule["is_on"] and schedule["next_at"] > now[0] and not runner._tasks
    assert [chat["id"] for chat in store.waiting_chats()] == [asking["id"]]


async def test_a_single_moment_that_passed_in_the_archive_is_told(setup):
    runner, project, _ = setup
    now = [1_800_000_000.0]
    runner.schedules._now = lambda: now[0]
    item = runner.schedules.save(project["id"], task="Look", repeat="once", at="09:00", day="2027-01-20", zone="UTC", target="main")
    await runner.archive_project(project, True)
    now[0] += 30 * 86400
    await runner.archive_project(runner.store.get_project(project["id"]), False)
    item = runner.store.get_schedule(item["id"])
    assert not item["is_on"] and "archived" in item["note"]


def test_an_older_database_gets_the_new_columns(tmp_path):
    store = Store(str(tmp_path / "s"))
    project = store.create_project("me", "A", "/x", "main")
    with store._db() as db:
        for table, column in (("projects", "archived_at"), ("projects", "connections"), ("chats", "connections")):
            db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    store = Store(store.folder)
    assert store.get_project(project["id"])["archived_at"] == 0
    assert store.create_thread(project["id"], "T")["connections"] == "[]"


# API

@pytest.fixture
def client(home, monkeypatch):
    import routes.project_thread_routes as routes
    who = {"name": "me"}
    monkeypatch.setattr(routes, "require_user", lambda request: who["name"])
    monkeypatch.setattr(routes, "owner_is_admin_or_single_user", lambda owner: True)
    app = FastAPI()
    app.include_router(routes.setup_project_thread_routes(runner=home[0]))
    with TestClient(app, base_url="http://test/") as api:
        yield api, who


def until(ready):
    end = time.monotonic() + 20
    while not (value := ready()):
        assert time.monotonic() < end
        time.sleep(0.05)
    return value


def test_api_archive(client, home):
    api, who = client
    runner, project, _, _ = home
    base, address = "/api/project-threads", f"/api/project-threads/projects/{project['id']}"
    main = runner.store.main_chat(project["id"])["id"]
    who["name"] = "other"
    assert api.post(f"{address}/archive", json={"on": True}).status_code == 404
    who["name"] = "me"
    assert api.post(f"{address}/archive", json={"on": True}).json()["archived_at"] > 0
    assert [item["archived"] for item in api.get(f"{base}/projects").json()["projects"]] == [True]
    assert api.get(address).status_code == 200 and api.get(f"{base}/chats/{main}/messages").status_code == 200
    for method, path, body in (
            ("POST", f"{base}/chats/{main}/messages", {"text": "Hi"}), ("PATCH", address, {"instructions": "x"}),
            ("POST", f"{address}/threads", {"title": "a", "task": "b"}), ("POST", f"{address}/memory", {"text": "x"}),
            ("PUT", f"{base}/chats/{main}/connections", {"id": "ha1", "on": False})):
        assert api.request(method, path, json=body).status_code == 409, path
    assert api.patch(address, json={"name": "New name"}).json()["name"] == "New name"
    assert not api.post(f"{address}/archive", json={"on": False}).json()["archived_at"]
    assert api.patch(address, json={"instructions": "x"}).status_code == 200
    api.post(f"{address}/archive", json={"on": True})
    assert api.delete(address).status_code == 200


def test_api_connections_and_suggestions(client, home):
    api, who = client
    runner, project, fake, servers = home
    base, address = "/api/project-threads", f"/api/project-threads/projects/{project['id']}"
    main = runner.store.main_chat(project["id"])["id"]
    shown = api.get(f"{base}/chats/{main}/connections").json()["connections"]
    assert [(item["name"], item["on"], item["connected"], item["tools"]) for item in shown] == [
        ("Home Assistant", True, True, 2), ("GitLab", False, False, 1)]
    assert api.put(f"{base}/chats/{main}/connections", json={"id": "nope", "on": True}).status_code == 409
    assert not any(key.startswith("connections") for key in api.get(address).json()["project"])

    fake.script["main"] = [[call("suggest_threads", threads=[{"title": "Off", "why": "Dark", "task": "Turn it off"}])], [{"delta": "Ok"}]]
    fake.script["thread"] = [[call(tool("HassTurnOff"), name="kitchen")], [{"delta": "Done"}]]
    api.post(f"{base}/chats/{main}/messages", json={"text": "Ideas?"})
    messages = lambda: api.get(f"{base}/chats/{main}/messages").json()["messages"]  # noqa: E731
    message = until(lambda: next((item for item in messages() if item["meta"].get("suggested")), None))
    assert api.post(f"{address}/suggestions", json={"message_id": message["id"], "index": 4}).status_code == 400
    started = api.post(f"{address}/suggestions", json={"message_id": message["id"], "index": 0}).json()
    chat_id = started["meta"]["suggested"][0]["chat_id"]
    assert api.post(f"{address}/suggestions", json={"message_id": message["id"]}).status_code == 409

    state = lambda: next(chat for chat in api.get(address).json()["chats"] if chat["id"] == chat_id)  # noqa: E731
    question = until(lambda: state()["connection"])
    assert question["arguments"] == {"name": "kitchen"} and state()["asked"] is None and state()["memory"] is None
    path = f"{base}/chats/{chat_id}/connection"
    who["name"] = "other"
    assert api.post(path, json={"id": question["id"], "answer": "always"}).status_code == 404
    who["name"] = "me"
    assert api.post(path, json={"id": question["id"], "answer": "always"}).status_code == 200
    until(lambda: state()["status"] == "done")
    [rule] = api.get(f"{address}/connections").json()["always"]
    assert (rule["name"], rule["what"]) == ("Home Assistant", "hass turn off")
    gone = api.delete(f"{address}/connections", params={"server": rule["server"], "tool": rule["tool"]})
    assert gone.json() == {"always": []}
