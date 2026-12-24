"""Everything that goes wrong in one list: grouping, solving, telling, the checks, the page and Odysseus Companion."""

import importlib
import json
import logging
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.middleware import INTERNAL_TOOL_HEADER
from routes.problem_routes import PAGE_ERRORS_PER_MINUTE, setup_problem_routes
from scripts import companion_projects
from src.problem_watch import CHECK_SECONDS, CLOUD, LOCAL, OFF, ON, WRONG, ProblemWatch, kind_of
from src.problems import KEEP_DAYS, NEEDS, NOTED, SOLVED, TRYING, LogProblems, Problems
from src.project_threads.laptop import STATE_FILE, LaptopNews
from src.project_threads.store import Store

ROOT = Path(__file__).resolve().parents[1]


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class World:
    def __init__(self, folder):
        self.told, self.tasks, self.update = [], [], {}
        self.search, self.clock = ON, Clock()
        self.folder, self.store = folder, Store(str(folder / "projects"))
        self.project = self.store.create_project("me", "Webshop", "/code", "custom")
        self.problems = Problems(str(folder / "logs" / "problems.db"), self.told.append, lambda: ("my-very-own-key",))
        self.log = LogProblems()
        self.watch = ProblemWatch(self.problems, self.log, folder, lambda: self.store, lambda: self.update, lambda: self.tasks,
                                  lambda: self.search, lambda endpoint: CLOUD if endpoint == "claude" else LOCAL, lambda: True, self.clock)
        self.look()

    def look(self, minutes=0):
        for _ in range(minutes or 1):
            self.clock.now += CHECK_SECONDS * bool(minutes)
            self.watch.look()

    def write(self, name, **content):
        path = self.folder / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(content))

    def thread(self, title="Dark mode"):
        chat = self.store.create_thread(self.project["id"], title)["id"]
        self.store.update_chat(chat, status="running", model="Qwen4", endpoint_id="laptop")
        return chat

    def model(self, chat, error=""):
        self.store.log(self.project["id"], chat, "model", ok=not error, model="Qwen4", error=error)

    def titles(self, status):
        return [item["title"] for item in self.problems.list()[status]]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def report(problems, mark="1", **more):
    return problems.report("disk", mark, **{"source": "Laptop", "title": "Disk is full", **more})


# The list

def test_the_same_error_is_one_problem_and_tells_once(world):
    assert report(world.problems) and report(world.problems, "2") and not report(world.problems, "2")
    [item] = world.problems.list()[NEEDS]
    assert item["count"] == 2 and world.problems.count() == 1
    assert [told["title"] for told in world.told] == ["Disk is full"]


def test_solved_by_the_user_stays_solved_until_it_goes_wrong_again(world):
    report(world.problems)
    [item] = world.problems.list()[NEEDS]
    world.problems.mark_solved(item["id"])
    assert not report(world.problems) and world.titles(SOLVED) == ["Disk is full"]
    assert report(world.problems, "2")
    assert world.problems.list()[NEEDS][0]["count"] == 1 and len(world.told) == 2


def test_trying_tells_nothing_until_the_user_is_needed(world):
    report(world.problems, status=TRYING)
    assert not world.told and world.problems.count() == 0
    report(world.problems, status=NEEDS)
    report(world.problems, status=TRYING)
    assert len(world.told) == 1 and world.titles(NEEDS) == ["Disk is full"]


def test_muted_and_quiet_problems_give_no_notification(world):
    report(world.problems, quiet=True)
    [item] = world.problems.list()[NEEDS]
    world.problems.mute(item["id"], True)
    world.problems.solve("disk", "It works again")
    report(world.problems, "2")
    assert not world.told and world.problems.get(item["id"])["muted"]


def test_keys_never_reach_the_list(world):
    report(world.problems, why="used my-very-own-key", detail="Authorization: Bearer abcdefghijklmnop sk-aaaaaaaaaaaaaaaaaaaaaaaa")
    text = json.dumps(world.problems.get(1)) + world.problems.as_text()
    assert "my-very-own-key" not in text and "abcdefghijklmnop" not in text and "sk-aaaa" not in text


def test_old_problems_go_and_open_ones_stay(world):
    old = time.time() - (KEEP_DAYS + 1) * 86400
    report(world.problems, at=old)
    world.problems.report("log", "1", source="Log", title="Old", status=NOTED, at=old)
    world.problems.prune()
    assert world.titles(NEEDS) == ["Disk is full"] and world.titles(NOTED) == []


# The log

def test_errors_in_the_log_are_noted_without_a_notification(world):
    logger = logging.getLogger("test.problems")
    logger.addHandler(world.log)
    try:
        for number in range(3):
            logger.error("Could not send mail %s", number)
        logger.warning("Only a warning")
        try:
            raise KeyError("name")
        except KeyError:
            logger.exception("Exception in ASGI application")
    finally:
        logger.removeHandler(world.log)
    world.look()
    noted = {item["title"]: item for item in world.problems.list()[NOTED]}
    assert set(noted) == {"Could not send mail 2", "KeyError: 'name'"} and noted["Could not send mail 2"]["count"] == 3
    assert "Traceback" in world.problems.get(noted["KeyError: 'name'"]["id"])["detail"] and not world.told


# Chats

@pytest.mark.parametrize("error, kind", [
    ("The model started repeating tokens", "loop"), ("Read timed out", "slow"), ("Network error", "away"), ("HTTP 429", "limit"),
    ("failed to allocate buffer, out of memory", "memory"), ("llama.cpp did not start.", "start"), ("HTTP 401", "login"), ("strange", "chat"),
])
def test_what_went_wrong_with_a_model(error, kind):
    assert kind_of(error)[0] == kind


def test_a_model_that_works_the_next_time_is_solved_by_itself(world):
    chat = world.thread()
    world.model(chat, "The model started repeating tokens")
    world.look()
    assert world.titles(TRYING) == ["Qwen4 repeated itself"]
    world.model(chat)
    world.look()
    assert world.titles(SOLVED) == ["Qwen4 repeated itself"] and not world.told


def test_one_model_that_is_away_is_one_problem_for_all_its_threads(world):
    chats = [world.thread(title) for title in ("One", "Two")]
    for chat in chats:
        world.model(chat, "Network error")
        world.store.update_chat(chat, status="error", error="Network error")
    world.look()
    [item] = world.problems.list()[NEEDS]
    # The threads give their own notification, see laptop.py.
    assert (item["title"], item["count"], item["source"]) == ("Qwen4 does not answer", 2, LOCAL) and not world.told
    assert sorted(world.watch.stuck_chats(item["id"])) == sorted(chats)
    world.store.update_chat(chats[0], status="running")
    world.look()
    assert world.titles(NEEDS) == ["Qwen4 does not answer"]
    world.store.update_chat(chats[1], status="stopped")
    world.model(chats[0])
    world.look()
    assert world.titles(NEEDS) == [] and world.titles(SOLVED) == ["Qwen4 does not answer"]


def test_a_thread_that_stops_by_something_else(world):
    chat = world.thread()
    world.model(chat)
    world.store.update_chat(chat, status="error", error="git failed")
    world.look()
    [item] = world.problems.list()[NEEDS]
    assert (item["title"], item["why"]) == ("Dark mode stopped with an error", "git failed")
    world.store.mark_chat(chat, resolved_at=time.time())
    world.look()
    assert world.titles(NEEDS) == []


def test_a_main_chat_does_give_a_notification(world):
    main = world.store.main_chat(world.project["id"])["id"]
    world.store.update_project(world.project["id"], main_endpoint_id="claude", main_model="Opus")
    world.store.update_chat(main, status="error", error="HTTP 429")
    world.store.log(world.project["id"], main, "model", ok=False, model="Opus", error="HTTP 429")
    world.look()
    assert [(told["title"], told["source"]) for told in world.told] == [("Opus reached a limit", CLOUD)]


def test_a_user_who_stops_a_model_is_no_problem(world):
    world.model(world.thread(), "stopped")
    world.look()
    assert not any(world.problems.list().values())


def test_who_has_the_memory(world):
    gigabyte = 1024 ** 3
    world.write("laptop-meter.json", time=1, gpu={"total_mb": 63 * 1024, "used_mb": 41 * 1024})
    world.write("laptop-programs.json", time=1, groups=[
        {"id": "odysseus", "programs": [{"name": "Qwen4", "gpu_memory": 40 * gigabyte}]},
        {"id": "claude", "programs": [{"name": "Unreal Editor", "gpu_memory": 36 * gigabyte}]}])
    chat = world.thread()
    world.model(chat, "out of memory")
    world.look()
    assert world.problems.list()[TRYING][0]["why"].endswith("22 GB of GPU memory is free. Unreal Editor uses 36 GB.")


# Everything else

def test_schedules_and_github(world):
    schedule = world.store.save_schedule(world.project["id"], 0, {
        "task": "Make a back-up", "repeat": "day", "at": "03:00", "day": "", "zone": "UTC", "target": "main", "next_at": 5.0})
    world.store.update_schedule(schedule["id"], note="Did not start: the thread waits for your answer")
    world.store.update_project(world.project["id"], github_note="GitHub refused the login")
    world.look(1)
    assert sorted(world.titles(NEEDS)) == ["Make a back-up did not run", "Webshop has a problem with GitHub"]
    world.store.update_schedule(schedule["id"], note="")
    world.store.update_project(world.project["id"], github_note="")
    world.look(1)
    assert world.titles(NEEDS) == [] and len(world.titles(SOLVED)) == 2


def test_tasks_and_updates(world):
    task = {"id": "t", "run": "r1", "name": "Mail", "ok": False, "error": "no mailbox", "at": time.time()}
    world.tasks, world.update = [task], {"run": {"status": "failed", "started_at": 1, "message": "restored"}}
    world.look(2)
    assert sorted(world.titles(NEEDS)) == ["The task Mail went wrong", "The update of Odysseus did not work"] and len(world.told) == 2
    world.tasks, world.update = [{**task, "run": "r2", "ok": True}], {"run": {"status": "done", "started_at": 2}}
    world.look(1)
    assert world.titles(NEEDS) == []


def test_one_missed_check_is_no_problem(world):
    world.search = WRONG
    world.look(1)
    assert not any(world.problems.list().values())
    world.look(1)
    assert world.titles(TRYING) == ["Web search does not answer"] and not world.told
    world.look(1)
    assert world.titles(NEEDS) == ["Web search does not answer"] and len(world.told) == 1
    world.problems.mark_solved(world.problems.list()[NEEDS][0]["id"])
    world.look(3)
    assert world.titles(NEEDS) == []
    world.search = ON
    world.look(1)
    world.search = WRONG
    world.look(3)
    assert world.titles(NEEDS) == ["Web search does not answer"]


def test_companion_and_the_local_models(world):
    parts = lambda: {part["name"]: part["state"] for part in world.watch.state()["parts"]}  # noqa: E731
    assert parts()["Odysseus Companion"] == OFF and parts()[LOCAL] == OFF
    for tick in range(3):
        world.write("laptop-meter.json", time=tick)
        world.write("laptop-models/state.json", time=tick, server="stopped", error="llama.cpp did not start. Its log says: no device",
                    models=[{"id": "Qwen4", "status": "ready", "error": ""}])
        world.look(1)
    assert parts()["Odysseus Companion"] == ON and parts()[LOCAL] == WRONG
    assert world.titles(NEEDS) == ["The local models do not start"]
    world.write("laptop-models/state.json", time=9, server="running", error="This model is already on the laptop.", models=[])
    world.write("laptop-meter.json", time=9)
    world.look(1)
    assert world.titles(NEEDS) == [] and parts()[LOCAL] == ON
    world.look(3)
    assert world.titles(NEEDS) == ["Odysseus Companion is not running"]


def test_one_part_that_fails_does_not_hide_the_others(world):
    world.watch._tasks = lambda: 1 / 0
    world.search = WRONG
    world.look(3)
    assert world.titles(NEEDS) == ["Web search does not answer"]


# The routes

class Runner:
    def __init__(self, store):
        self.store, self.said = store, []
        self.dashboard = self

    def open(self, owner):
        return self.store.list_projects("me")[0]

    def tell(self, chat_id, text, meta):
        self.said.append((text, meta))


@pytest.fixture
def web(world, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    app, runner = FastAPI(), Runner(world.store)
    app.include_router(setup_problem_routes(world.watch, lambda: runner))
    client = TestClient(app)
    client.runner = runner
    return client


def test_the_page_gets_and_changes_a_problem(world, web):
    report(world.problems, detail="No space left")
    assert web.get("/api/problems/count").json() == {"count": 1}
    assert web.get("/api/problems").json()["groups"][NEEDS][0]["stuck"] == []
    shown = web.get("/api/problems/1").json()
    assert shown["detail"] == "No space left" and [item["kind"] for item in shown["times"]] == ["wrong", "told"]
    assert web.post("/api/problems/1", json={"do": "mute"}).json()["muted"]
    assert web.post("/api/problems/1", json={"do": "solved"}).json()["status"] == SOLVED
    assert web.get("/api/problems/9").status_code == 404


def test_odysseus_looks_into_it_with_words_that_are_not_of_the_user(world, web):
    report(world.problems, detail="{braces} stay")
    assert web.post("/api/problems/1/ask", json={}).status_code == 200
    [(text, meta)] = web.runner.said
    assert "Disk is full" in text and "{braces} stay" in text and meta == {"from": "problem"}


def test_errors_of_the_page_are_noted_and_limited(world, web):
    answers = [web.post("/api/problems/page", json={"text": "x is not a function", "place": "/a.js:1"}).json()["kept"]
               for _ in range(PAGE_ERRORS_PER_MINUTE + 1)]
    assert answers == [True] * PAGE_ERRORS_PER_MINUTE + [False]
    assert world.problems.list()[NOTED][0]["count"] == PAGE_ERRORS_PER_MINUTE


def test_a_model_cannot_use_the_routes(web):
    assert web.get("/api/problems", headers={INTERNAL_TOOL_HEADER: "x"}).status_code == 403


# Odysseus Companion

def test_a_problem_becomes_a_notification_with_a_link(world, tmp_path):
    news = LaptopNews(lambda: world.store, tmp_path)
    news.tell_problem({"id": 7, "title": "Disk is full", "why": "Clean up"})
    [item] = json.loads((tmp_path / STATE_FILE).read_text())["news"]
    xml = companion_projects.toast_xml(item, "http://localhost:7000")
    assert "/?problem=7" in xml and "See the problem" in xml
    news.change_settings(notify=False)
    news.tell_problem({"id": 8, "title": "Other", "why": ""})
    assert len(json.loads((tmp_path / STATE_FILE).read_text())["news"]) == 1


def companion(folder):
    shown = []
    projects = companion_projects.Projects(folder, "http://localhost", show=lambda item, url: shown.append(item["title"]),
                                           awake=lambda on: None, plugged_in=lambda: True, clock=Clock())
    return projects, shown


def test_companion_tells_once_that_odysseus_is_down(tmp_path):
    projects, shown = companion(tmp_path)
    for _ in range(companion_projects.DOWN_LOOKS - 1):
        projects.look()
    assert shown == []
    for _ in range(companion_projects.DOWN_LOOKS):
        projects.look()
    assert shown == ["Odysseus does not answer"]


@pytest.mark.parametrize("name, content", [
    (companion_projects.UPDATE_FILE, {"run": {"status": "running"}}), (companion_projects.SETTINGS_FILE, {"notify": False})])
def test_companion_is_silent_during_an_update_or_when_switched_off(tmp_path, name, content):
    (tmp_path / name).write_text(json.dumps(content))
    projects, shown = companion(tmp_path)
    for _ in range(companion_projects.DOWN_LOOKS + 1):
        projects.look()
    assert shown == []


def test_the_reason_of_llama_cpp(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    companion_models = importlib.import_module("companion_models")
    log = tmp_path / "server.log"
    assert companion_models.last_error(log) == ""
    log.write_text("loading\nerror: failed to allocate buffer\nbye\n")
    assert companion_models.last_error(log) == "Its log says: error: failed to allocate buffer"


# The page

@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_words_on_the_page():
    source = (ROOT / "static/js/problems.js").read_text(encoding="utf-8")
    texts = source[source.index("const time ="):source.index("// ── What the user can do ──")].replace("export ", "")
    script = texts + """
    const now = new Date(2026, 11, 24, 20, 30);
    const at = (day, hour, minute) => new Date(2026, 11, day, hour, minute).getTime() / 1000;
    const base = { source: 'Local model', status: 'needs', opened_at: at(24, 20, 14), last_at: at(24, 20, 21) };
    console.log(JSON.stringify([
      lineOf({ ...base, count: 3 }, now), lineOf({ ...base, count: 1, last_at: at(23, 3, 0) }, now),
      lineOf({ ...base, status: 'solved', solved_how: 'It works again', solved_at: at(20, 9, 5) }, now),
    ]));
    """
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == ["Local model, 3 times since 20:14", "Local model, yesterday 03:00", "It works again, 20 Dec 09:05"]
