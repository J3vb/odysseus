"""Notifications about threads and keeping the laptop awake: Odysseus, Odysseus Companion and the page."""

import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.middleware import INTERNAL_TOOL_HEADER
from routes.laptop_projects_routes import setup_laptop_projects_routes
from scripts import companion_projects
from src.project_threads.laptop import ANSWER_FILE, BEAT_SECONDS, ON_SCREEN_SECONDS, STATE_FILE, LaptopNews
from src.project_threads.store import Store

ROOT = Path(__file__).resolve().parents[1]


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def world(tmp_path):
    store, clock = Store(str(tmp_path / "projects")), Clock()
    project = store.create_project("me", "Webshop", "/code", "custom")
    news = LaptopNews(lambda: store, tmp_path, clock)
    news.look()
    return store, project, news, clock, tmp_path


def state(folder):
    return json.loads((folder / STATE_FILE).read_text())


def told(folder):
    return [(item["title"], item["why"]) for item in state(folder)["news"]]


def start(store, project, title="Dark mode"):
    chat = store.create_thread(project["id"], title)
    store.add_message(chat["id"], "user", "do it")
    store.update_chat(chat["id"], status="running", base_commit="a", head_commit="a")
    return chat["id"]


# What Odysseus tells

@pytest.mark.parametrize("fields, why", [
    ({"status": "done"}, "Finished, read its answer"),
    ({"status": "done", "head_commit": "b"}, "Ready to merge"),
    ({"status": "error", "error": "The model gave an empty answer"}, "Stopped with an error"),
    ({"status": "asking", "summary": "Which database?"}, "Asks you: Which database?"),
    ({"status": "stopped", "error": "Odysseus restarted. Send a message to continue."}, "Stopped, because Odysseus restarted"),
    ({"status": "done", "head_commit": "b", "pr_state": "green"}, "Tests are green, ready to merge"),
    ({"status": "done", "head_commit": "b", "pr_state": "conflict"}, "In conflict with newer code, you have to choose"),
])
def test_news_that_needs_the_user(world, fields, why):
    store, project, news, _, folder = world
    chat = start(store, project)
    news.look()
    assert state(folder)["working"] == 1
    store.update_chat(chat, **fields)
    news.look()
    news.look()
    assert told(folder) == [("Dark mode", why)]
    assert state(folder)["working"] == 0


@pytest.mark.parametrize("fields", [
    {"status": "stopped", "error": "Stopped. The work so far is kept."},
    {"status": "done", "head_commit": "b", "pr_state": "testing"},
    {"status": "done", "head_commit": "b", "pr_state": "landing"},
    {"status": "done", "head_commit": "b", "pr_state": "closed"},
    {"status": "done", "head_commit": "a", "pr_state": "merged", "merged_commit": "c"},
])
def test_no_news_when_the_user_did_it_or_nothing_is_needed(world, fields):
    store, project, news, _, folder = world
    chat = start(store, project)
    news.look()
    store.update_chat(chat, **fields)
    news.look()
    assert told(folder) == []


def test_a_second_answer_is_news_again_also_when_it_was_too_quick_to_see(world):
    store, project, news, _, folder = world
    chat = start(store, project)
    store.update_chat(chat, status="done")
    news.look()
    store.add_message(chat, "user", "and now this")
    store.update_chat(chat, status="done", summary="new")
    news.look()
    ids = [item["id"] for item in state(folder)["news"]]
    assert len(ids) == 2 and ids[0] < ids[1]


def test_each_command_that_waits_for_a_yes_is_news(world):
    store, project, news, _, folder = world
    chat = start(store, project)
    for number in ("1", "2"):
        store.update_chat(chat, status="waiting", summary=f"Wants to run a command: make {number}",
                          asked=json.dumps({"id": number}))
        news.look()
        news.look()
    assert [why for _, why in told(folder)] == ["Wants to run a command: make 1", "Wants to run a command: make 2"]
    assert state(folder)["working"] == 0


def test_no_news_for_a_thread_on_the_screen(world):
    store, project, news, clock, folder = world
    first, second = start(store, project, "one"), start(store, project, "two")
    news.look()
    news.looked_at(first)
    news.looked_at(second)
    store.update_chat(first, status="done")
    news.look()
    clock.now += ON_SCREEN_SECONDS + 1
    store.update_chat(second, status="done")
    news.look()
    assert [title for title, _ in told(folder)] == ["two"]


def test_old_threads_are_no_news_but_a_restart_in_between_is(world):
    store, project, _, clock, folder = world
    chat = start(store, project)
    (folder / STATE_FILE).unlink()
    store.update_chat(chat, status="done")
    LaptopNews(lambda: store, folder, clock).look()
    assert told(folder) == []
    store.add_message(chat, "user", "more")
    store.update_chat(chat, status="stopped", error="Odysseus restarted. Send a message to continue.")
    LaptopNews(lambda: store, folder, clock).look()
    assert told(folder) == [("Dark mode", "Stopped, because Odysseus restarted")]


def test_switched_off_says_nothing_afterwards_either(world):
    store, project, news, _, folder = world
    chat = start(store, project)
    news.change_settings(notify=False)
    store.update_chat(chat, status="done")
    news.look()
    news.change_settings(notify=True, keep_awake=False)
    news.look()
    assert told(folder) == []
    assert state(folder)["keep_awake"] is False


def test_the_file_keeps_changing_so_companion_sees_that_odysseus_runs(world):
    _, _, news, clock, folder = world
    before = state(folder)["beat"]
    news.look()
    assert state(folder)["beat"] == before
    clock.now += BEAT_SECONDS
    news.look()
    assert state(folder)["beat"] != before


def test_nobody_uses_projects(tmp_path):
    LaptopNews(lambda: None, tmp_path).look()
    assert not list(tmp_path.iterdir())


# Odysseus Companion

class Laptop:
    def __init__(self, folder):
        self.folder, self.clock, self.shown, self.awake, self.plugged_in = folder, Clock(), [], [], True
        self.beat = 5000.0
        self.companion = companion_projects.Projects(
            folder, "http://localhost:7011/", show=lambda item, url: self.shown.append(item["id"]),
            awake=self.awake.append, plugged_in=lambda: self.plugged_in, clock=self.clock)

    def look(self, news=(), working=0, keep_awake=True, beats=True):
        self.clock.now += 2
        if beats:
            self.beat += 2
            (self.folder / STATE_FILE).write_text(json.dumps({
                "beat": self.beat, "working": working, "keep_awake": keep_awake, "news": list(news)}))
        self.companion.look()


@pytest.fixture
def laptop(tmp_path):
    return Laptop(tmp_path)


def test_companion_shows_each_piece_of_news_once(laptop):
    old, fresh = {"id": 1, "at": 4000.0}, {"id": 2, "at": 4990.0}
    laptop.look([old, fresh])
    assert laptop.shown == []
    laptop.look([old, fresh])
    laptop.look([old, fresh])
    assert laptop.shown == [2]
    laptop.look([old, fresh, {"id": 3, "at": 5006.0}, {"id": 4, "at": 5006.0}])
    assert laptop.shown == [2, 3, 4]


def test_companion_goes_on_after_a_notification_that_fails(laptop):
    def fail(item, url):
        laptop.shown.append(item["id"])
        raise OSError("no powershell")
    laptop.companion._show = fail
    for _ in range(3):
        laptop.look([{"id": 1, "at": 5000.0}, {"id": 2, "at": 5000.0}])
    assert laptop.shown == [1, 2]


def test_awake_only_while_working_and_plugged_in(laptop):
    laptop.look(working=2)
    laptop.look(working=2)
    laptop.look(working=2)
    assert laptop.awake == [True]
    assert laptop.companion.note == "Staying awake, 2 threads are working"
    assert json.loads((laptop.folder / ANSWER_FILE).read_text()) == {"awake": True, "plugged_in": True}
    laptop.plugged_in = False
    laptop.look(working=2)
    assert laptop.awake == [True, False]
    assert laptop.companion.note == ""
    assert json.loads((laptop.folder / ANSWER_FILE).read_text()) == {"awake": False, "plugged_in": False}
    laptop.plugged_in = True
    laptop.look(working=1)
    laptop.look(working=0)
    laptop.look(working=1, keep_awake=False)
    assert laptop.awake == [True, False, True, False]


def test_the_laptop_may_sleep_when_odysseus_is_gone(laptop):
    laptop.look(working=1)
    laptop.look(working=1)
    for _ in range(companion_projects.STALE_SECONDS // 2 + 1):
        laptop.look(beats=False)
    assert laptop.awake == [True, False]


def test_a_notification_holds_the_text_and_opens_the_thread():
    item = {"id": 1, "title": 'Fix <b> & "quotes" $(calc)\x07', "why": "Ready to merge", "project": "A & B",
            "project_id": "p1", "chat_id": "c1"}
    toast = ET.fromstring(companion_projects.toast_xml(item, "http://localhost:7011"))
    assert [text.text for text in toast.iter("text")] == ['Fix <b> & "quotes" $(calc)', "Ready to merge", "Project: A & B"]
    link = urlsplit(toast.get("launch"))
    assert toast.get("activationType") == "protocol" and link.netloc == "localhost:7011"
    assert parse_qs(link.query) == {"project": ["p1"], "thread": ["c1"]}
    assert toast.find("actions/action").get("arguments") == toast.get("launch")


def test_the_text_never_becomes_part_of_the_command(monkeypatch):
    calls = []
    monkeypatch.setattr(companion_projects.subprocess, "run", lambda command, **more: calls.append((command, more)))
    companion_projects.show_toast({"title": "'; calc #", "why": "x"}, "http://localhost:7011")
    command, more = calls[0]
    assert command[-1] == companion_projects.SHOW_TOAST
    assert any("calc" in value for value in more["env"].values())


# The settings

@pytest.fixture
def client(world, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    _, _, news, _, folder = world
    app = FastAPI()
    app.include_router(setup_laptop_projects_routes(news, folder / "laptop-meter.json"))
    return TestClient(app), folder


def test_settings_can_be_changed_and_a_test_sent(client):
    page, folder = client
    assert page.get("/api/laptop-projects").json() == {
        "notify": True, "keep_awake": True, "companion": False, "working": 0, "awake": False, "plugged_in": True}
    assert page.post("/api/laptop-projects/test").status_code == 409
    assert page.put("/api/laptop-projects", json={"keep_awake": False}).json()["keep_awake"] is False
    assert page.get("/api/laptop-projects").json()["notify"] is True
    (folder / "laptop-meter.json").write_text('{"time": 1}')
    assert page.post("/api/laptop-projects/test").status_code == 200
    assert told(folder) == [("Test notification", "Notifications from Odysseus work")]


def test_a_model_cannot_change_them(client):
    page, _ = client
    assert page.put("/api/laptop-projects", json={"notify": False},
                    headers={INTERNAL_TOOL_HEADER: "x"}).status_code == 403


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_card_says_what_the_laptop_does():
    script = f"""
    const {{ describeNow }} = await import({json.dumps((ROOT / "static/js/laptopProjects.js").as_uri())});
    const base = {{ companion: true, working: 1, awake: false, plugged_in: true, keep_awake: true }};
    console.log(JSON.stringify([{{ awake: true }}, {{ working: 2, plugged_in: false }}, {{ keep_awake: false }},
      {{ working: 0 }}, {{ companion: false }}].map((change) => describeNow({{ ...base, ...change }}))));
    """
    result = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == [
        "Staying awake, 1 thread is working",
        "On battery, so the laptop can go to sleep. 2 threads are working.",
        "The laptop can go to sleep, 1 thread is working",
        "No thread is working, so the laptop can go to sleep",
        "Odysseus Companion is not running on the laptop.",
    ]
