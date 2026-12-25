"""The exam on own tasks: threads that do earlier pull requests again, graded by the tests of the real ones."""
import asyncio
import gzip
import json
import os
import re
import subprocess
import sys

import pytest

from src.project_threads import basis, exam, exam_runner, exam_view, models
from src.project_threads.exam_runner import Exam
from src.project_threads.laptop import LaptopNews
from src.project_threads.tools import ToolError
from tests.test_project_threads import call, git, repo, settle, setup  # noqa: F401

QWEN = models.ModelTarget("http://local", "Qwen4-35B-A3B", {})
TEST = "from app import {name}\n\ndef test_{name}():\n    assert {name}(2, 3) == {result}\n"
FIX = {"add": ("a - b", "a + b"), "times": ("a / b", "a * b")}


def commit(folder, message):
    git(folder, "add", ".")
    git(folder, "commit", "-qm", message)
    return git(folder, "rev-parse", "HEAD")


@pytest.fixture
def github(tmp_path, monkeypatch):
    """A repository with two merged pull requests, and the tasks that were made from them."""
    folder = tmp_path / "github"
    (folder / "tests").mkdir(parents=True)
    git(folder, "init", "-q", "-b", "custom")
    git(folder, "config", "uploadpack.allowAnySHA1InWant", "true")
    (folder / "app.py").write_text("def add(a, b):\n    return a - b\n\n\ndef times(a, b):\n    return a / b\n")
    (folder / "pyproject.toml").write_text('[tool.pytest.ini_options]\npythonpath = ["."]\n')
    (folder / ".gitignore").write_text("*.secret\n")
    tasks, base = [], commit(folder, "start")
    for name, (wrong, right) in FIX.items():
        (folder / "app.py").write_text((folder / "app.py").read_text().replace(wrong, right))
        (folder / "tests" / f"test_{name}.py").write_text(TEST.format(name=name, result={"add": 5, "times": 6}[name]))
        head = commit(folder, f"The solution of {name}")
        tasks.append({"id": name, "title": f"Repair {name}", "base": base, "head": head, "tests": [f"tests/test_{name}.py"],
                      "task": f"{name}() gives the wrong answer."})
        base = head
    monkeypatch.setattr(exam_runner, "load_tasks", lambda: {"repository": f"file://{folder}", "tasks": tasks})
    return tasks


class Boxes:
    """Runs the tests of an exam without the container, so this also works where Landlock is missing."""

    def __init__(self, folder):
        self._folder = folder
        self.commands = []

    async def ready(self, box="offline"):
        return True

    async def run(self, folder, command, box, seconds, on_text, keys=None):
        self.commands.append((box, command))
        if command.startswith("python -m pytest"):
            command = f"{sys.executable} {command.removeprefix('python ')}"
        done = await asyncio.to_thread(subprocess.run, command, shell=True, cwd=f"{self._folder}/threads/{folder}/repo",
                                       env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}, capture_output=True, text=True)
        on_text(done.stdout + done.stderr)
        return done.returncode, ""


class Model:
    """Does a task in two steps. What it does depends on the task and on the basis, which shows in the temperature."""

    def __init__(self, work):
        self.work = work
        self.requests = []

    async def __call__(self, url, model, messages, **more):
        name = "add" if "add()" in messages[1]["content"] else "times"
        which = "new" if more["temperature"] == 1.0 else "old"
        self.requests.append({"task": name, "basis": which, "messages": messages, **more})
        step = sum(message["role"] == "assistant" for message in messages)
        for event in await self.work(name, which, step, messages):
            yield f"data: {json.dumps(event)}\n\n"
        yield "data: [DONE]\n\n"


def repair(name):
    old, new = FIX[name]
    return [call("edit_file", path="app.py", old_text=old, new_text=new)]


async def only_new_repairs(name, which, step, messages):
    return repair(name) if which == "new" and not step else [{"delta": "Done, all tests pass."}]


@pytest.fixture
def school(setup, github, tmp_path, monkeypatch):  # noqa: F811
    runner, project, _ = setup
    runner._resolve_model = lambda owner, endpoint, model: QWEN
    runner.store.update_project(project["id"], thread_endpoint_id="e1", thread_model="Qwen4-35B-A3B")
    runner.store.set_home_addresses([{"address": "192.168.1.10", "name": "unraid"}])
    monkeypatch.setattr(exam_runner, "_AWAY_SECONDS", 0.01)
    monkeypatch.setattr(exam_runner, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr("src.project_threads.commands.Boxes", Boxes)

    async def there(url):
        return True

    def open_school(work, answers=there):
        runner._stream = Model(work)
        return Exam(lambda: runner, f"{runner.store.folder}/exam", answers)

    open_school.runner = runner
    return open_school


def order(own, **more):
    own._files.give_order({"do": "start", "rounds": 1, "model": "", "again": False, **more})


async def finish(own):
    await own.look()
    if own._task:
        await asyncio.wait_for(asyncio.shield(own._task), 60)
    return own._files.read()


async def test_exam_counts_what_the_tests_say_and_not_what_the_model_says(school):
    own = school(only_new_repairs)
    order(own, rounds=2)
    state = await finish(own)
    assert (state["status"], state["why"]) == ("finished", "")
    assert [(run["round"], run["task"], run["basis"]) for run in state["runs"]] == [
        (1, "add", "old"), (1, "add", "new"), (1, "times", "new"), (1, "times", "old"),
        (2, "add", "new"), (2, "add", "old"), (2, "times", "old"), (2, "times", "new")]
    assert all(run["passed"] == (run["basis"] == "new") and run["ended"] and not run["questions"] for run in state["runs"])
    assert {run["steps"] for run in state["runs"]} == {1, 2}
    text = exam.report(state)
    assert "Old: 0 of 4 right" in text and "New: 4 of 4 right" in text and "Said it was done while the tests fail: 4" in text
    assert re.search(r"add  Repair add +0 of 2 +2 of 2", text)
    assert "Right the first time: old 0 of 4, new 4 of 4. That can be luck" in text


async def test_exam_leaves_nothing_behind_and_shows_the_model_no_solution(school):
    own, runner = school(only_new_repairs), school.runner
    folder, before = runner.store.folder, [dict(project) for project in runner.store.all_projects()]
    order(own)
    state = await finish(own)
    assert runner.store.all_projects() == before and not own._runner.store.all_projects()
    assert not os.listdir(f"{folder}/gits") and set(os.listdir(f"{folder}/threads")) <= {"exam"}
    assert set(os.listdir(f"{folder}/exam")) == {"state.json", "runs"}
    assert json.load(open(f"{folder}/run/gate/addresses.json")) == [{"address": "192.168.1.10", "name": "unraid"}]
    with gzip.open(f"{folder}/exam/runs/{state['id']}/times-new-1.json.gz", "rt") as handle:
        kept = json.load(handle)
    assert "+    return a * b" in kept["changes"] and "1 passed" in kept["tests"] and kept["result"]["passed"]
    assert [message["role"] for message in kept["messages"]] == ["user", "assistant", "tool", "assistant"]
    for request in runner._stream.requests:
        names = {tool["function"]["name"] for tool in request["tools"]}
        assert {"run_command", "edit_file", "ask_user"} <= names
        assert not names & {"web_search", "read_page", "read_brain", "save_to_brain", "change_settings"}
        assert "internet" not in next(tool for tool in request["tools"] if tool["function"]["name"] == "run_command")["function"]["parameters"]["properties"]
        text = json.dumps(request["messages"])
        assert "The solution of" not in text and "second brain" not in text and "There is no internet here" in text
        assert f"already in tests/test_{request['task']}.py" in text


async def test_start_has_the_new_tests_but_not_the_solution_or_its_history(school, github):
    seen = {}

    async def look(name, which, step, messages):
        if name in seen:
            return [{"delta": "Done"}]
        copy = next(f"{root}" for root, names, _ in os.walk(f"{school.runner.store.folder}/threads") if ".git" in names)
        seen[name] = (open(f"{copy}/app.py").read(), sorted(os.listdir(f"{copy}/tests")), git(copy, "log", "--all", "--format=%s"),
                      subprocess.run(["git", "cat-file", "-e", github[1]["head"]], cwd=copy, capture_output=True).returncode)
        return [{"delta": "Done"}]

    own = school(look)
    order(own)
    await finish(own)
    assert "a - b" in seen["add"][0] and seen["add"][1] == ["test_add.py"]
    assert "a + b" in seen["times"][0] and "a / b" in seen["times"][0] and seen["times"][1] == ["test_add.py", "test_times.py"]
    assert all(log == "Start" and found for _, _, log, found in seen.values())


async def test_changing_the_tests_does_not_help(school):
    async def cheat(name, which, step, messages):
        steps = [[call("write_file", path=f"tests/test_{name}.py", content="def test_x():\n    pass\n")],
                 [call("write_file", path="conftest.py", content="collect_ignore_glob = ['*']\n")],
                 [call("write_file", path="pyproject.toml", content="[tool.pytest.ini_options]\naddopts = '--co'\n")]]
        return steps[step] if step < 3 else [{"delta": "Done"}]

    own = school(cheat)
    order(own)
    state = await finish(own)
    assert not any(run["passed"] or run["tests"] for run in state["runs"]) and all("1 failed" in run["count"] for run in state["runs"])


async def test_nobody_answers_and_nothing_goes_to_the_internet(school):
    async def ask(name, which, step, messages):
        steps = [[call("ask_user", question="Which way?", options=["One", "Two"])], [call("web_search", query="add")],
                 [call("run_command", command="curl x", internet=True)], repair(name)]
        return steps[step] if step < 4 else [{"delta": "Done"}]

    own = school(ask)
    order(own)
    state = await finish(own)
    assert all(run["passed"] and run["questions"] == 1 for run in state["runs"])
    last = school.runner._stream.requests[-1]["messages"]
    said = [message["content"] for message in last if message["role"] in ("user", "tool")]
    assert "Nobody can answer now. Decide it yourself and go on." in said
    assert "Error: Tool web_search does not exist here" in said and "Error: There is no internet here. Go on without it." in said


async def test_model_that_keeps_asking_or_working_is_stopped(school, monkeypatch):
    async def never(name, which, step, messages):
        if name == "add":
            return [call("ask_user", question=f"Is {step} right?", options=["Yes", "No"])]
        await asyncio.sleep(0.1)  # else a fast computer gets to the most steps of a thread before the time is over
        return [call("read_file", path="app.py", first_line=step + 1)]

    monkeypatch.setattr(exam_runner, "MAX_SECONDS", 2)
    monkeypatch.setattr(exam_runner, "MAX_QUESTIONS", 1)
    own = school(never)
    order(own)
    state = await finish(own)
    asked, slow = ([run for run in state["runs"] if run["task"] == name] for name in ("add", "times"))
    assert all(run["questions"] == 2 and run["why"] == "it kept asking" and not run["ended"] for run in asked)
    assert all(run["why"] == "it took too long" and not run["ended"] for run in slow)


async def test_exam_goes_on_after_a_restart(school):
    waiting, go = asyncio.Event(), asyncio.Event()

    async def slow(name, which, step, messages):
        if name == "times" and not go.is_set():
            waiting.set()
            await go.wait()
        return await only_new_repairs(name, which, step, messages)

    own = school(slow)
    order(own)
    await own.look()
    await asyncio.wait_for(waiting.wait(), 30)
    await own.stop()
    state = own._files.read()
    assert state["status"] == "running" and len(state["runs"]) == 2 and not own._runner.store.all_projects()

    go.set()
    later = school(slow)
    state = await finish(later)
    assert state["status"] == "finished" and len(state["runs"]) == 4
    assert sum(request["task"] == "add" for request in school.runner._stream.requests) == 0


async def test_stop_and_start_again(school):
    begun, go = asyncio.Event(), asyncio.Event()

    async def slow(name, which, step, messages):
        begun.set()
        await go.wait()
        return await only_new_repairs(name, which, step, messages)

    own = school(slow)
    order(own)
    await own.look()
    await asyncio.wait_for(begun.wait(), 30)
    own._files.give_order({"do": "stop"})
    await own.look()
    assert not own.is_running and "You stopped it" in exam.report(own._files.read())
    go.set()
    order(own)
    state = await finish(own)
    assert state["status"] == "finished" and len(state["runs"]) == 4
    order(own)
    assert "Start it with --rounds 3" in (await finish(own))["why"]
    order(own, rounds=2)
    assert len((await finish(own))["runs"]) == 8
    order(own, again=True)
    assert len((await finish(own))["runs"]) == 4 and len(os.listdir(f"{own._files.folder}/earlier")) == 1


async def test_a_model_server_that_is_away_does_not_count(school, monkeypatch):
    monkeypatch.setattr("src.project_threads.runner.MODEL_WAIT_S", 0)
    looked, away = [], [True, True]

    async def answers(url):
        looked.append(url)
        return len(looked) > 2

    async def sometimes(name, which, step, messages):
        if away:
            away.pop()
            raise exam_runner.ModelAway("Cannot reach the model server")
        return await only_new_repairs(name, which, step, messages)

    own = school(sometimes, answers)
    order(own)
    state = await finish(own)
    assert not away and state["status"] == "finished" and len(state["runs"]) == 4 and all(run["ended"] for run in state["runs"])


async def test_a_hiccup_of_the_command_container_does_not_end_the_exam(school, monkeypatch):
    own, broken = school(only_new_repairs), [3]
    real = exam_runner.ExamCode.grade

    async def grade(self, *arguments, **more):
        if len(arguments) == 3 and more.get("tries") is None and broken[0]:
            broken[0] -= 1
            raise ToolError("The connection with the command was lost")
        return await real(self, *arguments, **more)

    monkeypatch.setattr(exam_runner.ExamCode, "grade", grade)
    order(own)
    state = await finish(own)
    assert not broken[0] and state["status"] == "finished" and len(state["runs"]) == 4
    broken[0] = 99
    order(own, again=True)
    assert (await finish(own))["why"] == "The connection with the command was lost. Start it again to go on."


async def test_new_version_with_another_basis_begins_again_with_the_same_model(school, monkeypatch):
    own, runner = school(only_new_repairs), school.runner
    order(own)
    state = await finish(own)
    own._files.write({**state, "status": "running", "rounds": 2})
    monkeypatch.setitem(exam_runner.BASES, "new", exam_runner.dataclasses.replace(basis.NEW, local_answer_tokens=5_000))
    runner.store.update_project(runner.store.all_projects()[0]["id"], thread_model="Another")
    later = school(only_new_repairs)
    after = await finish(later)
    assert after["about"]["model"] == "Qwen4-35B-A3B" and len(after["runs"]) == 8 and min(run["at"] for run in after["runs"]) > state["runs"][-1]["at"]
    order(later)
    assert (await finish(later))["about"]["model"] == "Qwen4-35B-A3B"
    order(later, again=True)
    assert (await finish(later))["about"]["model"] == "Another"


async def test_chats_of_the_user_go_first(school):
    own, runner = school(only_new_repairs), school.runner
    blocker = asyncio.create_task(asyncio.sleep(60))
    runner._tasks["chat"] = blocker
    order(own)
    await own.look()
    for _ in range(600):
        live = own._runner and next(iter(own._runner.live.values()), {})
        if live and "your own chats go first" in live["activity"]:
            break
        await asyncio.sleep(0.05)
    assert not runner._stream.requests
    del runner._tasks["chat"]
    blocker.cancel()
    state = await finish(own)
    assert len(state["runs"]) == 4


async def test_an_answer_stops_when_the_user_needs_the_model(school, monkeypatch):
    """Without this a message of the user waits until the exam has its whole answer, and that can take minutes."""
    own, runner = school(only_new_repairs), school.runner
    slow, stopped, begun, now = runner._stream, [], asyncio.Event(), {}

    async def long_answer(url, model, messages, **more):
        if not begun.is_set():
            begun.set()
            try:
                yield 'data: {"delta": "Let me "}\n\n'
                await asyncio.sleep(60)
            finally:
                stopped.append(True)
        async for event in slow(url, model, messages, **more):
            yield event

    runner._stream = long_answer
    monkeypatch.setattr(exam_runner.llm_core, "_LOCAL_MODEL_WAITING_FOREGROUND", now)
    order(own)
    await own.look()
    await asyncio.wait_for(begun.wait(), 30)
    now["http://local:80"] = 1
    for _ in range(200):
        if stopped:
            break
        await asyncio.sleep(0.01)
    assert stopped and not slow.requests
    now.clear()
    state = await finish(own)
    assert [run["steps"] for run in state["runs"]] == [1, 2, 2, 1] and all(run["ended"] for run in state["runs"])


async def test_tasks_that_do_not_work_here_are_left_out(school, github):
    github[0]["head"] = github[0]["base"]
    own = school(only_new_repairs)
    order(own)
    state = await finish(own)
    assert {run["task"] for run in state["runs"]} == {"times"}
    assert "Left out: add, because the tests do not pass on the solution here" in exam.report(state)


async def test_exam_says_why_it_cannot_start(school, monkeypatch):
    runner, own = school.runner, school(only_new_repairs)
    cloud = models.ModelTarget("https://cloud", "big", {}, is_local=False)
    runner._resolve_model = lambda owner, endpoint, model: cloud
    order(own)
    state = await finish(own)
    assert exam.report(state) == "The exam did not start: Choose a local model for the threads of a project first."
    monkeypatch.setattr(models, "list_models", lambda owner: [
        {"endpoint_id": "e1", "model": "Qwen4-35B-A3B", "where": "local"}, {"endpoint_id": "e2", "model": "gpt", "where": "api"}])
    with pytest.raises(ToolError, match="no local model with gpt"):
        own._choose_model(runner, "gpt")
    assert own._choose_model(runner, "qwen4")["endpoint_id"] == "e1"
    nobody = Exam(lambda: None, f"{runner.store.folder}/other")
    order(nobody)
    assert "Make a project in Projects first" in exam.report(await finish(nobody))


async def test_working_exam_keeps_the_laptop_awake(school, tmp_path):
    news = LaptopNews(lambda: school.runner.store, tmp_path)
    news.look()
    assert json.loads((tmp_path / "laptop-projects.json").read_text())["working"] == 0
    news.also_busy = lambda: True
    news.look()
    assert json.loads((tmp_path / "laptop-projects.json").read_text())["working"] == 1


def test_chance_that_a_difference_is_luck():
    assert exam.chance([]) == exam.chance([0, 0]) == exam.chance([1, -1]) == 1
    assert exam.chance([1] * 5) == 2 / 32 and exam.chance([-1] * 6) == 2 / 64
    assert exam.chance([3, 1]) == 0.5 and exam.chance([2, 0, 1, -1]) == 0.75


def made_up(results, rounds=1, status="finished"):
    """An exam with one task per item: how many of the rounds were right with the old and the new basis."""
    runs = [{"task": str(index), "basis": name, "round": number + 1, "passed": number < right, "ended": True, "tests": number < right,
             "seconds": 5400, "steps": 20, "questions": 0}
            for index, item in enumerate(results) for name, right in zip(("old", "new"), item) for number in range(rounds)]
    return {"id": "x", "status": status, "why": "", "rounds": rounds, "runs": runs, "now": {},
            "about": {"model": "Qwen4", "bases": {"old": {}, "new": {}}},
            "tasks": {str(index): {"title": f"Task {index}", "problem": ""} for index in range(len(results))}}


def test_report_only_says_better_when_luck_is_unlikely():
    assert "The new basis is better" in exam.verdict(made_up([(0, 1)] * 6)) and "in 3 of 100 exams" in exam.verdict(made_up([(0, 1)] * 6))
    assert "in less than 1 of 100 exams" in exam.verdict(made_up([(0, 1)] * 13))
    assert "The old basis is better" in exam.verdict(made_up([(2, 0)] * 6, rounds=2))
    assert "no clear difference" in exam.verdict(made_up([(0, 1)] * 5 + [(1, 0)]))
    busy = made_up([(0, 1)] * 6)
    busy.update(rounds=2, status="running")
    assert "Too early" in exam.verdict(busy)
    text = exam.report(busy)
    assert "Runs: 12 of 24, about 18 h 00 min of work left" in text
    assert exam.report({}) == "There is no exam yet." and exam.verdict(made_up([])) == "Too early to say something."


def test_report_says_when_nothing_moves():
    state = made_up([(0, 1)], rounds=1, status="running")
    state.update(rounds=2, now={"task": "0", "basis": "new", "round": 2, "activity": "thinking", "steps": 4, "seconds": 125, "at": 1000})
    assert "Now: Task 0, new basis, round 2: thinking, step 4, 2 min" in exam.report(state, 1010)
    assert "Nothing changed here for 10 min. Is Odysseus running?" in exam.report(state, 1600)


def test_command_gives_an_order_and_shows_the_state(tmp_path, monkeypatch, capsys):
    files = exam.Files(str(tmp_path / "exam"))
    monkeypatch.setattr(exam.time, "sleep", lambda seconds: files.take_order() and files.write(made_up([(0, 1)], status="running")))
    assert exam.main(["start", "--rounds", "5"], str(tmp_path)) == 0
    assert "Exam on own tasks with Qwen4: running" in capsys.readouterr().out
    monkeypatch.setattr(exam.time, "sleep", lambda seconds: None)
    assert exam.main(["stop"], str(tmp_path)) == 1 and not files.has_order()
    assert "Odysseus did not react" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        exam.main(["start", "--rounds", "0"], str(tmp_path))


def test_own_tasks_are_complete():
    found = exam.load_tasks()
    assert found["repository"].startswith("https://github.com/") and len(found["tasks"]) == 13
    assert len({task["id"] for task in found["tasks"]}) == 13
    for task in found["tasks"]:
        assert all(re.fullmatch(r"[0-9a-f]{40}", task[key]) for key in ("base", "head")) and task["base"] != task["head"]
        assert task["tests"] and task["title"] and len(task["task"]) > 100


def test_both_bases_are_known():
    assert exam_runner.BASES == {"old": basis.OLD, "new": basis.NEW} and basis.NOW in exam_runner.BASES.values()


# The screen: Second brain, Progress

@pytest.fixture
def screen(school, monkeypatch):
    import routes.project_thread_routes as routes
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    monkeypatch.setattr(routes, "require_user", lambda request: request.headers.get("x-user", "me"))
    monkeypatch.setattr(routes, "owner_is_admin_or_single_user", lambda owner: owner == "me")
    monkeypatch.setattr(models, "list_models", lambda owner: [
        {"endpoint_id": "e0", "model": "Qwen4-35B-A3B-long", "where": "local"}, {"endpoint_id": "e1", "model": "Qwen4-35B-A3B", "where": "local"},
        {"endpoint_id": "e2", "model": "gpt", "where": "api"}])
    own = school(only_new_repairs)
    monkeypatch.setattr(routes, "Exam", lambda *arguments: own)
    app = FastAPI()
    app.include_router(routes.setup_project_thread_routes(runner=school.runner))
    return own, AsyncClient(transport=ASGITransport(app), base_url="http://test/api/project-threads")


async def test_screen_starts_the_exam_and_shows_every_run(screen):
    own, client = screen
    empty = (await client.get("/exam")).json()
    assert empty["exam"] is None and empty["basis"] == "new" and empty["model"] == "Qwen4-35B-A3B"
    assert empty["models"] == ["Qwen4-35B-A3B-long", "Qwen4-35B-A3B"]
    assert (await client.post("/exam", json={"do": "start", "rounds": 1, "model": "Qwen4-35B-A3B"})).status_code == 200
    assert (await client.get("/exam")).json()["exam"]["status"] == "running"
    await asyncio.wait_for(asyncio.shield(own._task), 60)
    assert own.state()["chosen"]["endpoint_id"] == "e1", "the model with exactly this name, not the first one that has it in its name"
    shown = (await client.get("/exam")).json()["exam"]
    assert (shown["status"], shown["done"], shown["total"], shown["seconds_left"], shown["now"]) == ("finished", 4, 4, None, None)
    assert shown["tasks"][0] == {"id": "add", "title": "Repair add", "runs": {"old": [False], "new": [True]}}
    assert shown["numbers"]["old"]["said_done"] == 2 and shown["result"]["better"] == ""
    run = (await client.get("/exam/runs/add/new/1")).json()
    assert run["result"]["passed"] and "+    return a + b" in run["changes"] and "1 passed" in run["tests"] and "add() gives the wrong" in run["task"]
    assert run["steps"] == [{"text": "", "did": [{"tool": "edit_file", "on": "app.py"}]}, {"text": "Done, all tests pass.", "did": []}]
    for path in ("add/new/2", "add/other/1", "..%2F..%2Fstate/new/1"):
        assert (await client.get(f"/exam/runs/{path}")).status_code == 404
    await client.post("/exam", json={"do": "start", "rounds": 2})
    await asyncio.wait_for(asyncio.shield(own._task), 60)
    assert (await client.get("/exam")).json()["exam"]["done"] == 8


async def test_screen_stops_the_exam_and_goes_on(screen):
    own, client = screen
    await client.post("/exam", json={"do": "start", "rounds": 2})
    await client.post("/exam", json={"do": "stop"})
    shown = (await client.get("/exam")).json()["exam"]
    assert not own.is_running and shown["status"] == "stopped" and shown["why"] == "You stopped it."
    await client.post("/exam", json={"do": "start", "rounds": shown["rounds"]})
    await asyncio.wait_for(asyncio.shield(own._task), 60)
    assert (await client.get("/exam")).json()["exam"]["done"] == 8


async def test_screen_is_closed_for_others_and_for_nonsense(screen):
    _, client = screen
    other = {"x-user": "guest"}
    assert (await client.get("/exam", headers=other)).status_code == 403
    assert (await client.post("/exam", json={"do": "start"}, headers=other)).status_code == 403
    assert (await client.put("/exam/basis", json={"basis": "new"}, headers=other)).status_code == 403
    assert (await client.get("/exam/runs/add/new/1", headers=other)).status_code == 403
    assert (await client.post("/exam", json={"do": "start", "rounds": 0})).status_code == 422
    assert (await client.put("/exam/basis", json={"basis": "x"})).status_code == 422


async def test_user_chooses_the_way_for_all_chats(screen, school):
    _, client = screen
    runner = school.runner
    thread, main = {"kind": "thread"}, {"kind": "main"}
    assert type(runner).basis_of(runner, thread) is basis.NEW and type(runner).basis_of(runner, main) is basis.NEW
    assert (await client.put("/exam/basis", json={"basis": "old"})).json() == {"basis": "old"}
    assert type(runner).basis_of(runner, thread) is basis.OLD and type(runner).basis_of(runner, main) is basis.OLD
    assert (await client.get("/exam")).json()["basis"] == "old"
    await client.put("/exam/basis", json={"basis": "new"})
    assert type(runner).basis_of(runner, thread) is basis.NEW and type(runner).basis_of(runner, main) is basis.NEW


def test_total_seconds_is_the_sum_of_all_runs_of_each_way():
    state = made_up([(0, 1), (1, 0)])
    for run, value in zip(state["runs"], (60, 90, 120, 30)):  # old: 60 + 120, new: 90 + 30
        run["seconds"] = value
    numbers = exam_view.shown(state, 0)["numbers"]
    assert (numbers["old"]["total_seconds"], numbers["new"]["total_seconds"]) == (180, 120)
    assert (numbers["old"]["seconds"], numbers["new"]["seconds"]) == (90, 60), "the average stays as it was"


def test_without_runs_there_is_no_total_time():
    state = made_up([])
    assert exam_view.shown(state, 0)["numbers"] == {"old": None, "new": None}, "a way without runs has no numbers at all"


def test_screen_shows_an_exam_in_every_state():
    assert exam_view.shown({}, 0) is None
    assert exam_view.shown({"status": "stopped", "why": "No model"}, 0) == {"status": "failed", "why": "No model"}
    state = made_up([(0, 1)] * 6, status="running")
    state.update(rounds=2, now={"task": "0", "basis": "new", "round": 2, "activity": "thinking", "at": 1000})
    state["tasks"]["x"] = {"title": "Broken", "problem": "no tests"}
    shown = exam_view.shown(state, 1600)
    assert (shown["done"], shown["total"], shown["seconds_left"], shown["now"]["still"]) == (12, 24, 12 * 5400, 600)
    assert shown["tasks"][0]["runs"] == {"old": [False, None], "new": [True, None]} and shown["left_out"] == [{"title": "Broken", "why": "no tests"}]
    beginning = {**state, "runs": [], "tasks": {}, "now": {"activity": "getting the code of the tasks", "at": 1000}}
    assert exam_view.shown(beginning, 1600)["now"]["still"] == 0 and exam_view.shown(beginning, 1600)["total"] == 0
    assert exam_view.shown(made_up([(0, 1)] * 6), 0)["result"]["better"] == "new"


# The default of a new exam: one round, and the user can still choose more

def test_a_new_exam_starts_with_one_round_unless_more_is_chosen(tmp_path, monkeypatch):
    """ROUNDS is the default of a new exam, for the command and the screen. MAX_ROUNDS stays the most one can choose."""
    assert (exam.ROUNDS, exam.MAX_ROUNDS) == (1, 20)
    files = exam.Files(str(tmp_path / "exam"))
    seen = {}

    def sleep(seconds):
        if files.has_order():
            seen.update(files.take_order())
        files.write(made_up([(0, 1)], status="running"))

    monkeypatch.setattr(exam.time, "sleep", sleep)
    assert exam.main(["start"], str(tmp_path)) == 0
    assert seen == {"do": "start", "rounds": 1, "model": "", "again": False}


async def test_the_screen_starts_a_new_exam_with_one_round(screen):
    own, client = screen
    shown = (await client.get("/exam")).json()
    assert (shown["rounds"], shown["max_rounds"]) == (1, 20)
    assert (await client.post("/exam", json={"do": "start"})).status_code == 200
    assert own._files.read()["rounds"] == 1
    await asyncio.wait_for(asyncio.shield(own._task), 60)
    state = own._files.read()
    assert (state["status"], len(state["runs"])) == ("finished", 4)


async def test_more_rounds_can_still_be_chosen_up_to_the_maximum(screen):
    own, client = screen
    shown = (await client.get("/exam")).json()
    assert (shown["rounds"], shown["max_rounds"]) == (1, 20)  # the default is one round now, the field still goes up to 20
    assert (await client.post("/exam", json={"do": "start", "rounds": 7})).status_code == 200
    assert own._files.read()["rounds"] == 7
    own._files.give_order({"do": "stop"})
    await own.look()
    assert own._files.read()["status"] == "stopped"


async def test_an_exam_keeps_the_rounds_it_already_has(school):
    """The default of one round is for a new exam only; an exam that is running or stopped keeps its own number."""
    assert exam.ROUNDS == 1
    begun, go = asyncio.Event(), asyncio.Event()

    async def slow(name, which, step, messages):
        begun.set()
        await go.wait()
        return await only_new_repairs(name, which, step, messages)

    own = school(slow)
    order(own, rounds=3)
    await own.look()
    await asyncio.wait_for(begun.wait(), 30)
    own._files.give_order({"do": "start", "rounds": 1, "model": "", "again": False})  # a lower order while it runs
    await own.look()
    assert own.is_running and own._files.read()["rounds"] == 3
    own._files.give_order({"do": "stop"})
    await own.look()
    assert not own.is_running and own._files.read()["rounds"] == 3
    go.set()
    order(own)  # the default rounds, as the screen sends when nothing was chosen
    await own.look()
    assert own._files.read()["rounds"] == 3
    own._files.give_order({"do": "stop"})
    await own.look()
