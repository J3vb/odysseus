"""Moving projects and chats from another server on the laptop to our own."""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.database import Base, ModelEndpoint
from core.database import Session as ChatSession
from src import laptop_switch
from src.project_threads.store import Store

OURS = "http://host.docker.internal:18460/v1"
HERMES = "http://host.docker.internal:18434/v1"
MODEL = "Qwen4-35B-A3B-UD-IQ4_XS"


@pytest.fixture
def world(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/app.db")
    Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine)
    monkeypatch.setattr(laptop_switch, "SessionLocal", make)
    with make() as db:
        for name, url in (("ours", OURS), ("hermes", HERMES), ("server", "http://192.168.1.5:8080/v1")):
            db.add(
                ModelEndpoint(id=name, name=name, base_url=url, cached_models=json.dumps([MODEL, "Other"]), api_key="k")
            )
        for name, server, url, model in (
            ("bound", "hermes", HERMES, MODEL),
            ("old", None, HERMES, MODEL),
            ("other-model", "hermes", HERMES, "Other"),
            ("other-place", "server", "http://192.168.1.5:8080/v1", MODEL),
        ):
            db.add(ChatSession(id=name, name=name, endpoint_id=server, endpoint_url=f"{url}/chat/completions", model=model))
        db.commit()
    store = Store(str(tmp_path / "projects"))
    project = store.create_project(
        "me", "P", "/x", "main", main_endpoint_id="hermes", main_model=MODEL, thread_endpoint_id="server", thread_model=MODEL
    )
    thread = store.create_thread(project["id"], "T", "hermes", MODEL)
    return make, store, project["id"], thread["id"], str(tmp_path / "projects" / "projects.db")


def test_everything_with_the_same_model_on_the_laptop_moves(world):
    make, store, project, thread, path = world
    found = laptop_switch.count_elsewhere(OURS, [MODEL], path)
    assert found == {"server": "Hermes", "models": [MODEL], "projects": 1, "chats": 2}
    with make() as db:
        before = db.get(ChatSession, "bound").updated_at

    laptop_switch.move_here(OURS, [MODEL], path)

    assert laptop_switch.count_elsewhere(OURS, [MODEL], path) is None
    with make() as db:
        for name in ("bound", "old"):
            chat = db.get(ChatSession, name)
            assert (chat.endpoint_id, chat.endpoint_url) == ("ours", f"{OURS}/chat/completions")
            assert chat.headers["Authorization"] == "Bearer k"
        assert db.get(ChatSession, "bound").updated_at == before
        assert db.get(ChatSession, "other-model").endpoint_id == "hermes"
        assert db.get(ChatSession, "other-place").endpoint_id == "server"
    moved = store.get_project(project)
    assert (moved["main_endpoint_id"], moved["thread_endpoint_id"]) == ("ours", "server")
    assert store.get_chat(thread)["endpoint_id"] == "ours"


def test_nothing_to_move(world):
    path = world[-1]
    assert laptop_switch.count_elsewhere(OURS, [], path) is None
    assert laptop_switch.count_elsewhere("http://host.docker.internal:1/v1", [MODEL], path) is None
    assert laptop_switch.count_elsewhere(OURS, [MODEL], path + "x")["projects"] == 0
