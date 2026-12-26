"""Projects: a goal that starts the main chat, thinking on or off, and messages between projects."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.project_threads import models
from src.project_threads.git_ops import GitError
from src.project_threads.store import Store
from src.project_threads.tools import ToolError
from tests.test_project_threads import call, git, repo, settle, setup  # noqa: F401


class Pair:
    """Two projects of one user. The stand-in model answers per project."""

    def __init__(self, runner, game):
        self.runner, self.store = runner, runner.store
        self.game = self.store.create_project("me", "Space game", game["repo_path"], "custom")
        self.home = self.store.create_project("me", "Home server", game["repo_path"], "custom")
        self.store.update_project(game["id"], archived_at=1)
        self.script = {"Space game": [], "Home server": [], "thread": []}
        self.seen = []
        runner._stream = self.model

    async def model(self, url, model, messages, **kwargs):
        names = {tool["function"]["name"] for tool in kwargs["tools"]}
        who = "thread" if "start_thread" not in names else next(
            name for name in ("Space game", "Home server") if f'main chat of the project "{name}"' in messages[0]["content"])
        self.seen.append((who, messages, names))
        for event in self.script[who].pop(0):
            yield f"data: {json.dumps(event)}\n\n"

    def main(self, project):
        return self.store.main_chat(project["id"])

    def messages(self, project):
        return self.store.list_messages(self.main(project)["id"])

    def asked(self, project):
        return self.runner.messages.question(self.main(project))

    async def say(self, project, text):
        self.runner.send(self.main(project)["id"], text)
        await settle(self.runner)

    async def decide(self, project, answer):
        self.runner.messages.answer(project, self.main(project)["id"], self.asked(project)["id"], answer)
        await settle(self.runner)


SEND = {"project": "home server", "message": "The score server needs a place."}


@pytest.fixture
def pair(setup):
    runner, project, _ = setup
    return Pair(runner, project)


# Goal

async def test_a_goal_starts_the_main_chat_that_only_proposes(setup):
    runner, project, fake = setup
    runner.store.update_project(project["id"], goal="A small space game")
    main = runner.store.main_chat(project["id"])["id"]
    fake.script["main"] = [[call("start_thread", title="Build", task="Build it")],
                           [call("suggest_threads", threads=[{"title": "First version", "why": "To play", "task": "Build it"}])],
                           [{"delta": "Shall I begin?"}], [call("start_thread", title="Build", task="Build it")], [{"delta": "Started"}]]
    fake.script["thread"] = [[{"delta": "Done"}]]
    runner.begin(project)
    await settle(runner)
    messages = runner.store.list_messages(main)
    assert messages[0]["meta"] == {"from": "start"}
    assert "not agreed" in messages[2]["content"] and messages[4]["meta"]["suggested"]
    assert len(runner.store.list_chats(project["id"])) == 1
    assert "A small space game" in fake.requests[0][1][0]["content"]
    assert not runner.store.search("me", "Odysseus, not from the user")

    runner.send(main, "yes")
    await settle(runner)
    assert len(runner.store.list_chats(project["id"])) == 2


# Thinking

async def test_thinking_goes_to_the_model_as_chosen(setup, monkeypatch):
    runner, project, fake = setup
    modes = []

    async def model(*args, **kwargs):
        modes.append(kwargs["thinking_mode"])
        async for chunk in fake(*args, **kwargs):
            yield chunk

    runner._stream = model
    fake.script["main"], fake.script["thread"] = [[{"delta": "Hi"}]] * 2, [[{"delta": "Done"}]] * 3
    main = runner.store.main_chat(project["id"])["id"]
    runner.send(main, "hello")
    first = runner.start_thread(project, "One", "Do it")
    await settle(runner)
    runner.store.update_project(project["id"], main_thinking="off", thread_thinking="off")
    runner.send(main, "hello")
    second = runner.start_thread(project, "Two", "Do it")
    await settle(runner)
    assert sorted(modes) == ["off", "off", "on", "on"]
    assert [runner.store.get_chat(chat["id"])["thinking"] for chat in (first, second)] == ["", ""]
    runner.store.mark_chat(second["id"], thinking="on")
    runner.send(second["id"], "again")
    await settle(runner)
    assert modes[-1] == "on"


# Messages between projects

async def test_a_message_asks_first_and_the_answer_comes_back(pair):
    pair.script["Space game"] = [[call("message_project", **SEND)], [{"delta": "Sent."}], [{"delta": "It has room."}]]
    pair.script["Home server"] = [[{"delta": "Port 8080 is free."}]]
    await pair.say(pair.game, "Tell Home server")
    assert pair.main(pair.game)["status"] == "waiting" and not pair.messages(pair.home)
    asked = pair.asked(pair.game)
    assert (asked["project"], asked["text"]) == ("Home server", SEND["message"])

    await pair.decide(pair.game, "once")
    got = pair.messages(pair.home)
    assert got[0]["content"] == SEND["message"]
    assert got[0]["meta"] == {"from": "project", "project": {"id": pair.game["id"], "name": "Space game"}, "answer": False}
    back = pair.messages(pair.game)
    assert [item["content"] for item in back if item["meta"].get("answer")] == ["Port 8080 is free."]
    assert back[-1]["content"] == "It has room."
    assert next(item for item in back if item["role"] == "tool")["meta"]["sent_to"] == "Home server"
    assert "another project of the user" in str(next(item for item in pair.seen if item[0] == "Home server")[1])
    assert pair.main(pair.home)["answer_for"] == "[]" and len(pair.messages(pair.home)) == 2


async def test_no_sends_nothing(pair):
    pair.script["Space game"] = [[call("message_project", **SEND)], [{"delta": "Fine."}]]
    await pair.say(pair.game, "Tell Home server")
    await pair.decide(pair.game, "no")
    assert not pair.messages(pair.home) and pair.messages(pair.game)[-1]["content"] == "Fine."
    with pytest.raises(GitError):
        pair.runner.messages.answer(pair.game, pair.main(pair.game)["id"], "x", "once")


async def test_always_does_not_ask_the_user_but_a_reaction_does(pair):
    pair.store.update_project(pair.game["id"], messages_always=json.dumps([pair.home["id"]]))
    pair.script["Space game"] = [[call("message_project", **SEND)], [{"delta": "Sent."}], [call("message_project", **SEND)]]
    pair.script["Home server"] = [[{"delta": "Tell me more."}]]
    await pair.say(pair.game, "Tell Home server")
    assert len(pair.messages(pair.home)) == 2
    assert pair.main(pair.game)["status"] == "waiting" and pair.asked(pair.game)


async def test_the_result_of_a_thread_goes_back_and_not_the_chat_before_it(pair):
    pair.store.update_project(pair.game["id"], messages_always=json.dumps([pair.home["id"]]))
    pair.script["Space game"] = [[call("message_project", **SEND)], [{"delta": "Sent."}], [{"delta": "Ready."}]]
    pair.script["Home server"] = [[call("start_thread", title="Container", task="Make it")], [{"delta": "I started a thread."}]]
    pair.script["thread"] = [[call("write_file", path="box.txt", content="x")], [{"delta": "It runs on 8080."}]]
    await pair.say(pair.game, "Tell Home server")
    answers = [item["content"] for item in pair.messages(pair.game) if item["meta"].get("answer")]
    assert answers == ['The thread "Container" is done.\n\nIt runs on 8080.\n\nIts changes are not merged yet.']


async def test_a_suggested_thread_also_answers(pair):
    pair.store.update_project(pair.game["id"], messages_always=json.dumps([pair.home["id"]]))
    pair.script["Space game"] = [[call("message_project", **SEND)], [{"delta": "Sent."}], [{"delta": "ok"}], [{"delta": "ok"}]]
    pair.script["Home server"] = [[call("suggest_threads", threads=[{"title": "Container", "why": "", "task": "Make it"}])],
                                  [{"delta": "The user has to choose."}]]
    pair.script["thread"] = [[{"delta": "Made."}]]
    await pair.say(pair.game, "Tell Home server")
    message = next(item for item in pair.messages(pair.home) if item["meta"].get("suggested"))
    pair.runner.start_suggested(pair.home, message["id"])
    await settle(pair.runner)
    answers = [item["content"] for item in pair.messages(pair.game) if item["meta"].get("answer")]
    assert answers == ["The user has to choose.", 'The thread "Container" is done.\n\nMade.']


async def test_a_question_to_the_user_is_not_pushed_aside(pair):
    pair.store.update_project(pair.game["id"], messages_always=json.dumps([pair.home["id"]]))
    pair.script["Home server"] = [[call("ask_user", question="Which disk?", options=["A", "B"])], [{"delta": "Disk A."}], [{"delta": "Yes."}]]
    pair.script["Space game"] = [[call("message_project", **SEND)], [{"delta": "Sent."}], [{"delta": "ok"}]]
    await pair.say(pair.home, "Choose a disk")
    await pair.say(pair.game, "Tell Home server")
    home = pair.main(pair.home)
    question = pair.runner.question(home["id"])
    assert question and len(json.loads(home["inbox"])) == 1
    pair.runner.answer(home["id"], question["message_id"], 0)
    await settle(pair.runner)
    assert [item["content"] for item in pair.messages(pair.home) if item["role"] == "assistant"][1:] == ["Disk A.", "Yes."]
    assert [item["content"] for item in pair.messages(pair.game) if item["meta"].get("answer")] == ["Yes."]


async def test_who_can_get_a_message(pair):
    messages = pair.runner.messages
    pair.store.create_project("someone else", "Secret", pair.game["repo_path"], "custom")
    assert [other["name"] for other in messages.others(pair.game)] == ["Home server"]
    chat = pair.main(pair.game)
    for name in ("Secret", "Test", "Space game", ""):
        with pytest.raises(ToolError, match="You can write to: Home server"):
            messages.call(pair.game, chat, {"id": "c"}, {"project": name, "message": "x"})
    twin = pair.store.create_project("me", "Home Server", pair.game["repo_path"], "custom")
    with pytest.raises(ToolError, match="more than one"):
        messages.call(pair.game, chat, {"id": "c"}, SEND)
    pair.store.update_project(twin["id"], messages_on=0)
    pair.store.update_project(pair.game["id"], messages_always=json.dumps([pair.home["id"]]))
    messages.switch(pair.store.get_project(pair.game["id"]), False)
    project = pair.store.get_project(pair.game["id"])
    assert messages.others(project) == [] and messages.others(pair.home) == [] and messages.shown(project) == {"on": False, "always": []}
    pair.script["Space game"] = [[{"delta": "Hi"}]]
    await pair.say(pair.game, "hello")
    assert "message_project" not in pair.seen[-1][2]


async def test_a_stopped_chat_and_a_restart_tell_the_other_project(pair):
    messages, main = pair.runner.messages, pair.main(pair.home)
    messages.received(main["id"], {"from": "project", "project": {"id": pair.game["id"], "name": "Space game"}, "answer": False})
    pair.script["Home server"], pair.script["Space game"] = [[]] * 3, [[{"delta": "Too bad."}], [{"delta": "Too bad."}]]
    await pair.say(pair.home, "go on")
    assert pair.messages(pair.game)[0]["content"].startswith("No answer, the chat stopped: The model gave an empty answer")

    messages.received(main["id"], {"from": "project", "project": {"id": pair.game["id"], "name": "Space game"}, "answer": False})
    pair.store.update_chat(main["id"], status="running")
    pair.runner.recover()
    assert len(json.loads(pair.main(pair.game)["inbox"])) == 1
    messages.look()
    await settle(pair.runner)
    assert "restarted" in pair.messages(pair.game)[-2]["content"]


async def test_two_equal_messages_both_arrive(pair):
    pair.store.update_project(pair.home["id"], archived_at=0)
    for _ in range(2):
        pair.runner.messages._deliver(pair.home["id"], "Same", pair.game, is_answer=True, start=False)
    pair.script["Home server"] = [[{"delta": "1"}], [{"delta": "2"}]]
    pair.runner.messages.look()
    await settle(pair.runner)
    assert [item["content"] for item in pair.messages(pair.home)] == ["Same", "1", "Same", "2"]


# Routes

@pytest.fixture
def client(tmp_path, monkeypatch):
    from routes import project_thread_routes as routes
    monkeypatch.setattr(routes, "require_user", lambda request: "me")
    monkeypatch.setattr(routes, "owner_is_admin_or_single_user", lambda owner: True)
    monkeypatch.setattr(models, "list_models", lambda owner: [{"endpoint_id": "e", "endpoint": "Here", "model": "m", "effort": None}])
    app = FastAPI()
    router = routes.setup_project_thread_routes(str(tmp_path / "data"))
    app.include_router(router)
    return TestClient(app), router.runner(), monkeypatch


def test_routes(client):
    web, runner, monkeypatch = client
    begun = []
    monkeypatch.setattr(runner, "begin", lambda project: begun.append(project["id"]))
    api = "/api/project-threads"
    first = web.post(f"{api}/projects", json={"name": "A", "goal": " Make https://example.org/x better ", "endpoint_id": "e", "model": "m"}).json()
    second = web.post(f"{api}/projects", json={"name": "B", "goal": "No model yet"}).json()
    third = web.post(f"{api}/projects", json={"name": "C", "endpoint_id": "e", "model": "m"}).json()
    assert begun == [first["id"]] and first["goal"] == "Make https://example.org/x better"
    assert not [key for key in third if key.startswith("messages_")]
    assert (first["main_thinking"], first["thread_thinking"]) == ("on", "on")
    assert web.patch(f"{api}/projects/{first['id']}", json={"goal": "New", "thread_thinking": "off"}).json()["thread_thinking"] == "off"
    assert web.patch(f"{api}/projects/{first['id']}", json={"main_thinking": "maybe"}).status_code == 422
    thread = runner.store.create_thread(first["id"], "T")
    assert web.patch(f"{api}/chats/{thread['id']}", json={"thinking": "on"}).json()["thinking"] == "on"
    assert web.patch(f"{api}/chats/{thread['id']}", json={"thinking": ""}).json()["thinking"] == ""
    assert web.patch(f"{api}/projects/{first['id']}", json={"main_thinking": "xhigh", "checker_thinking": "low"}).json()["checker_thinking"] == "low"

    path = f"{api}/projects/{first['id']}/messages"
    runner.store.update_project(first["id"], messages_always=json.dumps([second["id"], third["id"], "gone"]))
    assert web.get(path).json() == {"on": True, "always": [{"id": second["id"], "name": "B"}, {"id": third["id"], "name": "C"}]}
    assert len(web.delete(f"{path}/{second['id']}").json()["always"]) == 1
    assert web.put(path, json={"on": False}).json() == {"on": False, "always": []}
    main = runner.store.main_chat(first["id"])
    assert web.post(f"{api}/chats/{main['id']}/outgoing", json={"id": "x", "answer": "once"}).status_code == 409
    assert web.get(f"{api}/projects/{first['id']}").json()["chats"][0]["outgoing"] is None


def test_an_older_database_gets_the_new_columns(tmp_path):
    store = Store(str(tmp_path))
    project = store.create_project("me", "Old", str(tmp_path), "main")
    with store._db() as db:
        for table, column in (("projects", "goal"), ("projects", "messages_on"), ("chats", "thinking"), ("chats", "answer_for")):
            db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    store = Store(str(tmp_path))
    assert store.get_project(project["id"])["messages_on"] == 1
    assert store.main_chat(project["id"])["thinking"] == "on"
