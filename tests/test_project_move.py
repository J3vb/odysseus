"""A normal chat goes on as a thread of a project, with its messages, files and pictures."""
import base64
import io
import json
from datetime import datetime

import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import core.database as database
from src import agent_runs, generated_images
from src.project_threads import context, normal_chat
from tests.test_project_pulls import client, world  # noqa: F401
from tests.test_project_threads import settle

BASE = "/api/project-threads"


def picture(kind="PNG", size=(4, 4)):
    result = io.BytesIO()
    Image.new("RGB", size, "red").save(result, kind)
    return result.getvalue()


class Uploads:
    def __init__(self, folder):
        self.folder, self.asked = folder, []

    def add(self, upload_id, content):
        (self.folder / upload_id).write_bytes(content)

    def resolve_upload(self, upload_id, owner=None):
        self.asked.append((upload_id, owner))
        path = self.folder / upload_id
        return {"path": str(path)} if path.exists() and owner in (None, "me") else None


@pytest.fixture
def chats(tmp_path, monkeypatch):
    """The database of the normal chats, with a function that adds a chat."""
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    database.Base.metadata.create_all(engine)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine))

    def add(chat_id, *messages, owner="me", name="High score list"):
        with database.SessionLocal() as db:
            db.add(database.Session(id=chat_id, name=name, endpoint_url="http://x", model="m", owner=owner))
            db.flush()
            for number, (role, content, *meta) in enumerate(messages):
                db.add(database.ChatMessage(id=f"{chat_id}-{number}", session_id=chat_id, role=role, content=content,
                                            meta_data=json.dumps(meta[0]) if meta else None, timestamp=datetime(2026, 1, 2, 3, number)))
            db.commit()
    return add


def moved(api, project, chat_id, **body):
    return api.post(f"{BASE}/projects/{project['id']}/moved", json={"session_id": chat_id, **body})


async def test_a_chat_goes_on_as_a_thread_and_waits_for_the_user(client, world, chats):
    runner, project, fake, *_ = world
    chats("one", ("user", "How do I keep scores?"), ("assistant", "<think>hm</think>Use a small server."))
    answer = moved(client[0], project, "one")
    assert answer.status_code == 200, answer.text
    thread = answer.json()
    assert (thread["title"], thread["status"], thread["kind"]) == ("High score list", "idle", "thread")
    first, second = runner.store.list_messages(thread["id"])
    assert (first["content"], second["content"]) == ("How do I keep scores?", "Use a small server.")
    assert first["meta"]["moved"] and datetime.utcfromtimestamp(first["created_at"]) == datetime(2026, 1, 2, 3, 0)
    assert not runner.is_working(thread["id"]) and not fake.requests

    fake.script["thread"] = [[{"delta": "Built"}]]
    runner.send(thread["id"], "Good. Build that.")
    await settle(runner)
    seen = [(message["role"], message["content"]) for message in fake.requests[0][1][1:]]
    assert "began as a normal chat" in seen[0][1]
    assert seen[1:4] == [("user", "How do I keep scores?"), ("assistant", "Use a small server."), ("user", "Good. Build that.")]


def test_files_and_pictures_come_along(client, world, chats, tmp_path, monkeypatch):
    runner, project, *_ = world
    uploads = Uploads(tmp_path)
    client[0].app.state.upload_handler = uploads
    uploads.add("a", picture())
    uploads.add("b", picture("WEBP", (3000, 10)))
    monkeypatch.setattr(generated_images, "GENERATED_IMAGE_DIR", tmp_path)
    generated_images.register_generated_image("aaaaaaaa.png", "me")
    for name in ("aaaaaaaa.png", "bbbbbbbb.png"):
        (tmp_path / name).write_bytes(picture())
    files = [{"id": "a", "name": "shot.png", "mime": "image/png"}, {"id": "b", "name": "wide.webp", "mime": "image/webp"},
             {"id": "gone", "name": "old.png", "mime": "image/png"}, {"id": "t", "name": "notes.txt", "mime": "text/plain"}]
    chats("one",
          ("user", "Look at this\n\n[Image attached: shot.png]\n\n[Image: wide.webp]\nA red line\n\n=== File: notes.txt ===\n[Type: txt]\n\n```\nhello\n```", {"attachments": files}),
          ("assistant", "Here it is\n![x](/api/generated-image/aaaaaaaa.png)", {"tool_events": [
              {"image_url": "/api/generated-image/aaaaaaaa.png"}, {"image_url": "/api/generated-image/bbbbbbbb.png"}]}))
    thread = moved(client[0], project, "one").json()
    asked, made = runner.store.list_messages(thread["id"])
    assert asked["content"] == "Look at this" and asked["meta"]["files"] == ["notes.txt", "old.png"]
    assert [item["name"] for item in asked["meta"]["pictures"]] == ["shot.png", "wide.jpg"]
    assert "hello" in asked["meta"]["attached"] and "A red line" in asked["meta"]["attached"] and "old.png" in asked["meta"]["attached"]
    assert "[Image attached" not in asked["meta"]["attached"] and {owner for _, owner in uploads.asked} == {"me"}
    # The second made picture is not known to be of this user.
    assert made["content"] == "Here it is" and len(made["meta"]["pictures"]) == 1
    kinds = {item["name"]: item["kind"] for item in runner.store.list_shown_files(project["id"])}
    assert kinds == {"shot.png": "sent", "wide.jpg": "sent", "picture.png": "image"}
    note, first, answer, shown = context.to_model_messages([asked, made], lambda picture_id: "data:x")
    assert "hello" in first["content"][0]["text"] and len(first["content"]) == 3
    assert answer == {"role": "assistant", "content": "Here it is"} and shown["role"] == "user" and shown["content"][1]["type"] == "image_url"


def test_older_ways_to_keep_messages(chats):
    data = "data:image/png;base64," + base64.b64encode(picture()).decode()
    blocks = json.dumps([{"type": "text", "text": "See"}, {"type": "image_url", "image_url": {"url": data}}])
    chats("one", ("system", "Summary of before", {"hidden": True}), ("user", blocks), ("user", "[1, 2] is a list"),
          ("tool", "x"), ("assistant", ""), ("user", "What does [Image: a]\nmean?"))
    summary, see, plain, question = normal_chat.read("one", "me")
    assert summary["content"] == "" and summary["meta"] == {"attached": "Summary of before"}
    assert see["content"] == "See" and see["pictures"] == [("picture.png", picture())]
    assert plain["content"] == "[1, 2] is a list" and question["content"] == "What does [Image: a]\nmean?"


def test_only_own_chats_in_own_projects(client, world, chats, monkeypatch):
    runner, project, *_ = world
    api, who = client[0], client[1]
    chats("theirs", ("user", "secret"), owner="other")
    chats("nobody", ("user", "secret"), owner=None)
    chats("mine", ("user", "x"))
    chats("empty")
    for chat_id in ("theirs", "nobody", "unknown"):
        assert moved(api, project, chat_id).status_code == 404
    assert moved(api, project, "empty").status_code == 400
    assert moved(api, project, "mine", folder="unknown").status_code == 400
    monkeypatch.setattr(agent_runs, "is_active", lambda chat_id: chat_id == "mine")
    assert moved(api, project, "mine").status_code == 409
    who["name"] = "other"
    assert moved(api, project, "theirs").status_code == 404
    assert [chat["kind"] for chat in runner.store.list_chats(project["id"])] == ["main"]


def test_a_failed_move_leaves_nothing(world, tmp_path):
    runner, project, *_ = world

    def broken():
        yield {"role": "user", "content": "x", "meta": {}, "created_at": 1.0, "pictures": [("a.png", picture())]}
        raise OSError("disk")

    with pytest.raises(OSError):
        runner.move_here(project, "T", broken())
    assert len(runner.store.list_chats(project["id"])) == 1 and not runner.store.list_shown_files(project["id"])


def test_the_old_chat_makes_room_for_the_task():
    old = [{"role": "user", "content": f"old {number} " + "x" * 4000} for number in range(6)]
    own = [{"role": "user", "content": "the task"}] + [{"role": "assistant", "content": f"step {number} " + "y" * 400} for number in range(4)]
    kept = context.fit([*old, *own], context.estimate_tokens(own) + 2500, len(old))
    assert kept[-5:] == own and kept[-6] == old[-1] and "removed" in kept[0]["content"]
    kept = context.fit([*old, *own], context.estimate_tokens(own) - 150, len(old))
    assert kept[0] == own[0] and kept[-1] == own[-1] and not any("old" in message["content"] for message in kept)
