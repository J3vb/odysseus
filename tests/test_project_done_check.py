"""Projects: the lock on "done". Proof per point, the checker, and mistakes that go back by themselves."""
import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.project_thread_routes import setup_project_thread_routes
from src.project_threads import done_check, models
from src.project_threads.commands import OFFLINE, Boxes
from src.project_threads.done_check import NoChecker, ACCEPT, AGAIN, OFF, clean_points, clean_review, is_only_looking, is_proven, read_json, show, state_of
from src.project_threads.git_ops import Git
from src.project_threads.runner import Runner
from src.project_threads.store import ASKING, Store
from tests.test_project_voice_js import run as run_js
from tests.test_project_commands import box, needs_box, places  # noqa: F401
from tests.test_project_threads import call, git, repo, settle  # noqa: F401

CLAUDE = ("cloud", "claude-opus")
POINTS = {"points": [{"text": "The page shows the hours of the chosen rounds", "how": "test"}, {"text": "What worked still works", "how": "kept"}]}
GOOD = {"points": [{"number": 1, "ok": True, "why": ""}, {"number": 2, "ok": True, "why": ""}], "others": []}
BAD = {"points": [{"number": 1, "ok": False, "why": "The test only looks at the calculation"}, {"number": 2, "ok": True, "why": ""}],
       "others": ["From 3 rounds on there is no number"]}


class LocalBoxes:
    """Runs commands without a box, in the same folders."""

    def __init__(self, folder):
        self.folder, self.ran = folder, []

    async def ready(self, box=OFFLINE):
        return True

    async def run(self, folder, command, box, seconds, on_text, keys=None):
        self.ran.append((folder, command))
        done = await asyncio.to_thread(subprocess.run, ["bash", "-o", "pipefail", "-c", command], cwd=f"{self.folder}/threads/{folder}/repo", capture_output=True, text=True)
        on_text(done.stdout + done.stderr)
        return done.returncode, ""


class Models:
    """The worker and the checker, each with its own list of answers."""

    def __init__(self):
        self.worker, self.checker, self.asked = [], [], []

    async def __call__(self, url, model, messages, **kwargs):
        self.asked.append((model, messages, {tool["function"]["name"] for tool in kwargs["tools"]}))
        step = (self.checker if model.startswith("claude") and not kwargs["tools"] else self.worker).pop(0)
        for event in [{"delta": json.dumps(step)}] if isinstance(step, dict) and "type" not in step and "error" not in step and "delta" not in step else step if isinstance(step, list) else [step]:
            yield (f"event: error\ndata: {json.dumps(event)}\n\n" if "error" in event else f"data: {json.dumps(event)}\n\n")
        yield "data: [DONE]\n\n"

    def of(self, name):
        return [messages for model, messages, _ in self.asked if model == name]


@pytest.fixture
def work(tmp_path, repo, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "known_secrets", lambda: ())
    monkeypatch.setattr(done_check, "_WAIT_S", (0,))
    return build(str(tmp_path / "data"), repo)


def build(folder, repo):  # noqa: F811
    store, fake = Store(folder), Models()
    runner = Runner(store, Git(store.folder), stream=fake, find_checker=lambda owner: CLAUDE, context_window=lambda target: 32_000,
                    resolve_model=lambda owner, endpoint, model: models.ModelTarget("http://local", model or "qwen", {}, not model.startswith("claude")))
    runner.commands.boxes = LocalBoxes(store.folder)
    project = store.create_project("me", "Test", str(repo), "custom", thread_model="qwen")
    store.update_project(project["id"], commands_ask=0)
    return runner, store.get_project(project["id"]), fake


def write(name, content):
    return call("write_file", path=name, content=content)


def prove(point, command, *files):
    return call("prove_point", point=point, command=command, test_files=list(files))


def run(runner, project, task="Show the hours"):
    async def go():
        chat = runner.start_thread(project, "Hours", task)
        await settle(runner)
        return runner.store.get_chat(chat["id"])
    return asyncio.run(go())


WORK = [write("app.py", "one\nhours\nthree\n"), write("check.sh", "grep -q hours app.py\n"),
        prove(1, "bash check.sh", "check.sh"), prove(2, "grep one app.py")]
KEPT_WORKS = prove(2, "python3 -c \"assert 'one' in open('app.py').read()\"")
ALONE_WORK = [*WORK[:3], KEPT_WORKS]


def test_the_answers_of_the_checker():
    assert read_json('Here it is:\n```json\n{"points": []}\n```') == {"points": []}
    assert read_json('I looked at {file} and {}:\n{"points": [{"number": 1}]}\nThat is all {ok}') == {"points": [{"number": 1}]}
    assert read_json('{"read": ["a"]} no, {"points": []}') == {"points": []}
    for bad in ("", "no", "[1]", "{x}", '{"a": 1}', '{"points": [{"number": 1}'):
        with pytest.raises(ValueError):
            read_json(bad)
    assert [point["how"] for point in clean_points({"points": [{"text": " a  b ", "how": "test"}, {"text": "c", "how": "x"}, {"text": ""}, 3]})] == ["test", "read"]
    with pytest.raises(ValueError):
        clean_points({"points": []})
    assert clean_review(GOOD, 2) == []
    assert clean_review(BAD, 2) == ["Point 1: The test only looks at the calculation", "From 3 rounds on there is no number"]
    for bad in ({"points": GOOD["points"][:1]}, {"points": "all good"}, {}):
        with pytest.raises(ValueError):
            clean_review(bad, 2)


def test_steps_after_the_check_are_no_points():
    later = {"text": "A pull request is open", "how": "later"}
    assert [point["text"] for point in clean_points({"points": [later, *POINTS["points"], later]})] == [point["text"] for point in POINTS["points"]]
    # They take no room from the real points, and work with nothing else to prove is still read.
    many = [{"text": str(number), "how": "test"} for number in range(done_check.MAX_POINTS)]
    assert len(clean_points({"points": [later, *many]})) == done_check.MAX_POINTS
    assert [(point["text"], point["how"]) for point in clean_points({"points": [later]})] == [(done_check.ANY_WORK, "read")]


def test_a_task_that_asks_for_a_pull_request_can_be_done(work):
    runner, project, fake = work
    fake.checker = [{"points": [*POINTS["points"], {"text": "A pull request is open", "how": "later"}]}, GOOD]
    fake.worker = [*WORK, {"delta": "Ready"}]
    chat = run(runner, project, "Show the hours and open a pull request")
    assert chat["status"] == "done" and show(chat)["proven"] == 2, chat["error"]
    assert "A pull request is open" not in fake.of("qwen")[0][0]["content"]
    assert "leave it to them" in fake.of("qwen")[0][0]["content"]
    rules = [messages[0]["content"] for messages in fake.of("claude-opus")]
    assert '"later"' in rules[0] and "never a mistake" in rules[1]


def test_the_thread_reads_every_remark_to_the_end(work):
    runner, project, fake = work
    why, other = "wrong " * 500 + "END OF WHY", "missing " * 500 + "END OF OTHER"
    long = {"points": [{"number": 1, "ok": False, "why": why}, GOOD["points"][1]], "others": [other]}
    fake.checker, fake.worker = [POINTS, long, long, long], [*WORK, {"delta": "Ready"}, {"delta": "Ready"}, {"delta": "Ready"}]
    chat = run(runner, project)
    told = [message["content"] for message in fake.of("qwen")[-1] if message["role"] == "user"][-1]
    assert why in told and other in told
    assert show(chat)["wrong"] == [f"Point 1: {why}", other]
    # The question on the card stays short, the whole remark stands above it.
    assert len(runner.question(chat["id"])["question"]) < 700
    assert any(why in message["content"] for message in runner.store.list_messages(chat["id"]) if message["role"] == "assistant")


def test_done_only_after_proof_and_check(work):
    runner, project, fake = work
    fake.checker, fake.worker = [POINTS, GOOD], [*WORK, {"delta": "Ready"}]
    chat = run(runner, project)
    state = state_of(chat)
    assert chat["status"] == "done", chat["error"]
    assert all(is_proven(point) for point in state["points"]) and state["checked"] == chat["head_commit"]
    assert "fails on the code from before" in state["points"][0]["proof"]["why"]
    assert "Show the hours" in fake.of("claude-opus")[0][1]["content"]
    review = fake.of("claude-opus")[1][1]["content"]
    assert "+hours" in review and "# File app.py" in review and "On the old code" in review
    assert "The page shows the hours" in fake.of("qwen")[0][0]["content"]
    assert not os.listdir(f"{runner.store.folder}/threads/proof")


def test_mistakes_go_back_without_the_user(work):
    runner, project, fake = work
    fake.checker = [POINTS, BAD, GOOD]
    fake.worker = [*WORK, {"delta": "Ready"}, write("app.py", "one\nhours for 3\nthree\n"), {"delta": "Now it is right"}]
    chat = run(runner, project)
    state = state_of(chat)
    assert chat["status"] == "done" and [len(turn["wrong"]) for turn in state["rounds"]] == [2, 0]
    told = [message for message in runner.store.list_messages(chat["id"]) if message["meta"].get("from") == "check"]
    assert len(told) == 1 and "From 3 rounds on there is no number" in told[0]["content"]
    # Odysseus runs the old proofs again on the new code by itself
    assert all(point["proof"]["commit"] == chat["head_commit"] for point in state["points"])
    reports = [message for message in runner.store.list_messages(runner.store.main_chat(project["id"])["id"]) if message["role"] == "report"]
    assert [report["meta"]["status"] for report in reports] == ["done"]


def test_a_test_that_also_passes_on_the_old_code_proves_nothing(work):
    runner, project, fake = work
    fake.checker = [POINTS, GOOD]
    fake.worker = [WORK[0], write("check.sh", "grep -q one app.py\n"), prove(1, "bash check.sh", "check.sh"), {"delta": "All tests pass"},
                   *WORK[1:], {"delta": "Ready"}]
    chat = run(runner, project)
    messages = runner.store.list_messages(chat["id"])
    refused = next(message for message in messages if message["meta"].get("name") == "prove_point")
    assert not refused["meta"]["ok"] and "proves nothing" in refused["content"]
    told = next(message["content"] for message in messages if message["meta"].get("from") == "check")
    assert "Point 1" in told and "there is no proof yet" in told and chat["status"] == "done"


def test_a_missing_program_on_the_old_code_is_no_proof(work):
    runner, project, fake = work
    fake.checker = [POINTS, GOOD]
    fake.worker = [write("app.py", "one\nhours\n"), write("tool.sh", "true\n"), prove(1, "test -e tool.sh || exit 127"), *WORK[1:], {"delta": "Ready"}]
    chat = run(runner, project)
    first = next(message for message in runner.store.list_messages(chat["id"]) if message["meta"].get("name") == "prove_point")
    assert "could not run" in first["content"] and not first["meta"]["ok"] and chat["status"] == "done"


@pytest.mark.parametrize("answer,ends", [(ACCEPT, "done"), (AGAIN, "done"), ("Let Claude finish it", "done")])
def test_the_user_hears_it_once_when_it_does_not_work_out(work, answer, ends):
    runner, project, fake = work
    fake.checker = [POINTS, BAD, BAD, BAD]
    fake.worker = [*WORK, {"delta": "Ready"}, {"delta": "Ready"}, {"delta": "Ready"}]
    chat = run(runner, project)
    question, seen = runner.question(chat["id"]), show(chat)
    assert seen["proven"] == 1 and "The test only looks" in question["question"] and seen["points"][0]["refused"] and seen["stuck"] and len(seen["rounds"]) == 3
    assert chat["status"] == ASKING and [option["label"] for option in question["options"]] == ["Let Claude finish it", AGAIN, ACCEPT]
    fake.checker = [GOOD] if answer == AGAIN else []
    fake.worker = [] if answer == ACCEPT else [{"delta": "Finished"}]

    async def choose():
        runner.answer(chat["id"], question["message_id"], [option["label"] for option in question["options"]].index(answer))
        await settle(runner)
    asyncio.run(choose())
    chat = runner.store.get_chat(chat["id"])
    assert chat["status"] == ends, chat["error"]
    assert not fake.checker and not fake.worker
    assert (chat["model"] == "claude-opus") == (answer == "Let Claude finish it")


def test_waits_for_a_checker_that_is_away(work):
    runner, project, fake = work
    fake.checker = [{"error": "busy", "status": 503}, POINTS, {"error": "limit reached", "status": 429}, GOOD]
    fake.worker = [*WORK, {"delta": "Ready"}]
    assert run(runner, project)["status"] == "done"


@needs_box
def test_in_the_real_box(places, box, repo, work):  # noqa: F811
    runner, project, fake = build(places, repo)
    runner.commands.boxes = Boxes(places)
    fake.checker, fake.worker = [POINTS, GOOD], [call("run_command", command="echo x > ~/installed"), *WORK[:2],
                                                 prove(1, "test -e ~/installed && bash check.sh", "check.sh"), WORK[3], {"delta": "Ready"}]
    chat = run(runner, project)
    proof = state_of(chat)["points"][0]["proof"]
    assert chat["status"] == "done", chat["error"]
    assert proof["ok"] and "exit code 1" in proof["before"] and not os.listdir(f"{places}/threads/proof")


def test_never_done_when_nobody_can_check(work, monkeypatch):
    runner, project, fake = work
    monkeypatch.setattr(done_check, "_PATIENCE_S", -1)
    fake.checker, fake.worker = [POINTS, {"error": "limit reached", "status": 429}], [*WORK, {"delta": "Ready"}]
    chat = run(runner, project)
    assert chat["status"] == "error" and "nobody checked" in chat["error"]


def test_a_new_instruction_changes_the_list_and_a_question_costs_no_check(work):
    runner, project, fake = work
    fake.checker, fake.worker = [POINTS, GOOD], [*WORK, {"delta": "Ready"}]
    chat = run(runner, project)
    fake.checker, fake.worker = [{**POINTS, "question": True}], [{"delta": "Because of the task"}]

    async def ask():
        runner.send(chat["id"], "Why did you do it like this?")
        await settle(runner)
    asyncio.run(ask())
    assert runner.store.get_chat(chat["id"])["status"] == "done"
    assert not fake.checker and "Why did you do it like this?" in fake.of("claude-opus")[-1][1]["content"]
    assert state_of(runner.store.get_chat(chat["id"]))["points"][0]["proof"]["ok"]


def alone(work):
    runner, project, fake = work
    runner.store.update_project(project["id"], checker_model=OFF)
    return runner, runner.store.get_project(project["id"]), fake


def test_without_a_checker_the_tests_decide(work):
    runner, project, fake = alone(work)
    fake.worker = [{"delta": json.dumps(POINTS)}, {"delta": "All done"}, *ALONE_WORK, {"delta": "Ready"}]
    chat = run(runner, project)
    state, seen = state_of(chat), show(chat)
    assert chat["status"] == "done", chat["error"]
    assert not fake.of("claude-opus") and not fake.worker
    assert all(is_proven(point) for point in state["points"]) and state["checked"] == chat["head_commit"]
    assert (seen["alone"], seen["by"], seen["proven"], seen["rounds"]) == (True, "qwen", 2, [])
    assert "Nobody else looks" in fake.of("qwen")[1][0]["content"]
    told = [message["content"] for message in runner.store.list_messages(chat["id"]) if message["meta"].get("from") == "check"]
    assert len(told) == 1 and "there is no proof yet" in told[0]
    assert not runner.done_check.is_waiting(project, chat)


@pytest.mark.parametrize("command,looks", [
    ("grep -q hours app.py", True), ("ls app.py && cat app.py | head -1", True), ("test -f app.py", True), ("cd web && npm test", False),
    ("bash check.sh", False), ("pytest tests/test_a.py | tail -3", False), ("python -c 'import app'", False)])
def test_what_only_looks_at_files(command, looks):
    assert is_only_looking(command) == looks


def test_looking_for_a_word_proves_nothing_when_nobody_checks(work):
    runner, project, fake = alone(work)
    fake.worker = [{"delta": json.dumps(POINTS)}, *WORK[:2], prove(1, "grep -q hours app.py", "check.sh"), prove(1, "bash check.sh"),
                   prove(1, "bash check.sh", "check.sh"), prove(2, "ls app.py"), KEPT_WORKS, {"delta": "Ready"}]
    chat = run(runner, project)
    proofs = [message for message in runner.store.list_messages(chat["id"]) if message["meta"].get("name") == "prove_point"]
    assert [proof["meta"]["ok"] for proof in proofs] == [False, False, True, False, True] and chat["status"] == "done"
    assert "runs nothing" in proofs[0]["content"] and "names no test file" in proofs[1]["content"] and "runs nothing" in proofs[3]["content"]


def test_a_weak_proof_falls_when_the_checker_is_switched_off(work, monkeypatch):
    runner, project, fake = work
    fake.checker = [POINTS]
    fake.worker = [*WORK, {"delta": "Ready"}, KEPT_WORKS, {"delta": "Ready"}]

    async def switched_off(*_):
        runner.store.update_project(project["id"], checker_model="off")
        raise NoChecker
    monkeypatch.setattr(runner.done_check, "_review", switched_off)
    chat = run(runner, project)
    assert chat["status"] == "done" and not fake.worker, chat["error"]


def test_the_checker_knows_what_came_from_github(work):
    runner, project, fake = work
    fake.checker = [POINTS, GOOD, GOOD, BAD, GOOD]
    fake.worker = [*WORK, {"delta": "Ready"}, write("app.py", "one\nhours\nthree\nblue\n"), {"delta": "Now it is blue"},
                   {"delta": "Solved"}, write("app.py", "one\nhours\nthree\nred\n"), {"delta": "Now it is solved"}]

    async def go():
        chat = runner.start_thread(project, "Hours", "Show the hours")
        await settle(runner)
        assert "came from GitHub" not in fake.of("claude-opus")[-1][1]["content"]
        for text, title in (("Make it blue", "Comment on GitHub by me"), ("1 failed", "Tests on GitHub are red: ci")):
            runner.send(chat["id"], text, {"from": "github", "title": title})
            await settle(runner)
        return runner.store.get_chat(chat["id"])
    chat = asyncio.run(go())
    reviews = [messages[1]["content"] for messages in fake.of("claude-opus")[1:]]
    # "Solved" without a change is checked too, because the tests on GitHub were red.
    assert len(reviews) == 4 and "Make it blue" in reviews[1] and "1 failed" not in reviews[1] and "1 failed" in reviews[2]
    assert chat["status"] == "done" and not fake.worker and not runner.done_check.is_waiting(project, chat)


def test_the_same_without_a_subscription(work):
    runner, project, fake = work
    runner.find_checker = lambda owner: ("", "")
    fake.worker = [{"delta": json.dumps(POINTS)}, *ALONE_WORK, {"delta": "Ready"}]
    chat = run(runner, project)
    assert chat["status"] == "done" and show(chat)["alone"] and show(chat)["proven"] == 2


def test_a_point_that_nobody_read_does_not_count_as_proven(work):
    runner, project, fake = alone(work)
    points = {"points": [*POINTS["points"], {"text": "The words are friendly", "how": "read"}]}
    fake.worker = [{"delta": json.dumps(points)}, *ALONE_WORK, {"delta": "Ready"}]
    chat = run(runner, project)
    assert chat["status"] == "done" and [point["ok"] for point in show(chat)["points"]] == [True, True, False]


def test_changed_code_needs_a_test_when_nobody_reads_it(work):
    runner, project, fake = alone(work)
    points = {"points": [{"text": "The page shows the hours", "how": "read"}]}
    fake.worker = [{"delta": json.dumps(points)}, WORK[0], {"delta": "All done"}, WORK[1], prove(2, "bash check.sh", "check.sh"), {"delta": "Ready"}]
    chat = run(runner, project)
    seen = show(chat)
    assert chat["status"] == "done" and not fake.worker, chat["error"]
    assert [(point["how"], point["ok"]) for point in seen["points"]] == [("read", False), ("test", True)]


def test_an_answer_without_changes_needs_no_test(work):
    runner, project, fake = alone(work)
    fake.worker = [{"delta": json.dumps({"points": [{"text": "It names the file", "how": "read"}]})}, {"delta": "It is app.py"}]
    chat = run(runner, project)
    assert chat["status"] == "done" and len(show(chat)["points"]) == 1


ANALYSIS = {"points": [{"text": "It names what is missing", "how": "test"}, {"text": "No file is written", "how": "kept"}], "changes": False}


def from_check(runner, chat):
    return [message["content"] for message in runner.store.list_messages(chat["id"]) if message["meta"].get("from") == "check"]


def test_a_task_that_only_asks_for_an_answer_needs_no_test(work):
    runner, project, fake = work
    fake.checker, fake.worker = [ANALYSIS, BAD, GOOD], [{"delta": "Nothing is missing"}, {"delta": "The hours are missing"}]
    chat = run(runner, project, "What is missing? Only an analysis, write no files")
    seen, asked = show(chat), fake.of("claude-opus")
    assert chat["status"] == "done" and not fake.worker and not fake.checker, chat["error"]
    assert seen["answer"] and seen["proven"] == 2 and chat["head_commit"] == chat["base_commit"]
    assert '"changes": true' in asked[0][0]["content"] and "No file changed." in asked[1][1]["content"]
    prompt = fake.of("qwen")[0][0]["content"]
    assert "do not make tests" in prompt and "Make a real test" not in prompt
    told = from_check(runner, chat)
    assert len(told) == 1 and "Do not write files or tests" in told[0] and "prove" not in told[0]


def test_a_first_question_needs_no_test(work):
    runner, project, fake = work
    fake.checker, fake.worker = [{**POINTS, "question": True}, GOOD], [{"delta": "In app.py"}]
    chat = run(runner, project, "Where are the hours?")
    assert chat["status"] == "done" and show(chat)["proven"] == 2 and not from_check(runner, chat)


def test_work_after_an_answer_needs_tests_again(work):
    runner, project, fake = work
    fake.checker, fake.worker = [ANALYSIS, GOOD], [{"delta": "The hours are missing"}]
    chat = run(runner, project, "What is missing?")
    fake.checker, fake.worker = [{**POINTS, "changes": True}, GOOD], [{"delta": "Done"}, *WORK, {"delta": "Ready"}]

    async def build_it():
        runner.send(chat["id"], "Build it")
        await settle(runner)
    asyncio.run(build_it())
    chat = runner.store.get_chat(chat["id"])
    assert chat["status"] == "done" and not show(chat)["answer"] and not fake.worker, chat["error"]
    assert "there is no proof yet" in from_check(runner, chat)[0]


def test_an_answer_that_nobody_checks_needs_no_test_until_files_change(work):
    runner, project, fake = alone(work)
    fake.worker = [{"delta": json.dumps(ANALYSIS)}, write("app.py", "one\nhours\nthree\n"), {"delta": "The hours are missing"},
                   write("app.py", "one\ntwo\nthree\n"), {"delta": "The hours are missing"}]
    chat = run(runner, project, "What is missing?")
    told = from_check(runner, chat)
    assert chat["status"] == "done" and not fake.worker, chat["error"]
    assert len(told) == 1 and "Put every file back" in told[0] and done_check.ANY_TEST in told[0]
    assert [point["how"] for point in show(chat)["points"]] == ["read", "read"]


def test_changed_code_needs_a_test_when_the_checker_is_switched_off_halfway(work, monkeypatch):
    runner, project, fake = work
    fake.checker = [{"points": [{"text": "The page shows the hours", "how": "read"}]}]
    fake.worker = [WORK[0], {"delta": "All done"}, WORK[1], prove(2, "bash check.sh", "check.sh"), {"delta": "Ready"}]

    async def switched_off(*_):
        runner.store.update_project(project["id"], checker_model="off")
        raise NoChecker
    monkeypatch.setattr(runner.done_check, "_review", switched_off)
    chat = run(runner, project)
    assert chat["status"] == "done" and not fake.worker, chat["error"]
    assert [point["how"] for point in show(chat)["points"]] == ["read", "test"]


def test_not_done_when_commands_do_not_work(work):
    runner, project, fake = alone(work)
    fake.worker = [{"delta": json.dumps(POINTS)}, WORK[0], {"delta": "Ready"}]

    async def available(project):
        return False
    runner.commands.available = available
    chat = run(runner, project)
    assert chat["status"] == ASKING and "nothing is proven" in runner.question(chat["id"])["question"]


@pytest.mark.parametrize("command", ["test -e hours.py", "test -s hours.py", "ls hours.py", "python3 -c 'import hours'"])
def test_a_test_that_only_looks_if_a_file_exists_proves_nothing(work, command):
    runner, project, fake = work
    fake.checker = [POINTS, GOOD]
    fake.worker = [write("hours.py", "def hours():\n    return 9\n"), prove(1, command),
                   prove(1, "python3 -c 'import hours; assert hours.hours() == 9'"), WORK[3], {"delta": "Ready"}]
    chat = run(runner, project)
    proofs = [message for message in runner.store.list_messages(chat["id"]) if message["meta"].get("name") == "prove_point"]
    assert [proof["meta"]["ok"] for proof in proofs] == [False, True, True], [proof["content"] for proof in proofs]
    assert "only looks if they exist" in proofs[0]["content"] and chat["status"] == "done"


def test_a_command_that_needs_no_code_does_not_prove_what_worked(work):
    runner, project, fake = work
    fake.checker, fake.worker = [POINTS, GOOD], [*WORK[:3], prove(2, "true"), WORK[3], {"delta": "Ready"}]
    chat = run(runner, project)
    proofs = [message for message in runner.store.list_messages(chat["id"]) if message["meta"].get("name") == "prove_point"]
    assert [proof["meta"]["ok"] for proof in proofs] == [True, False, True] and "without any code" in proofs[1]["content"]


def test_without_a_checker_the_user_hears_what_is_not_proven(work):
    runner, project, fake = alone(work)
    fake.worker = [{"delta": json.dumps(POINTS)}, *[{"delta": f"Ready {number}"} for number in range(done_check.MAX_REPAIRS + 1)]]
    chat = run(runner, project)
    assert chat["status"] == ASKING
    assert [(option["label"], option["recommended"]) for option in runner.question(chat["id"])["options"]] == [(AGAIN, True), (ACCEPT, False)]


def test_without_commands_or_a_checker_there_is_no_list(work):
    runner, project, fake = alone(work)
    runner.store.update_project(project["id"], commands_on=0)
    fake.worker = [{"delta": "Ready"}]
    chat = run(runner, runner.store.get_project(project["id"]))
    assert chat["status"] == "done" and not chat["done_check"] and not runner.done_check.is_waiting(project, chat)


@pytest.mark.parametrize("answers", [[], [POINTS]])
def test_switching_the_checker_off_while_it_is_away_goes_on(work, monkeypatch, answers):
    runner, project, fake = work
    fake.checker = [*answers, {"error": "limit reached", "status": 429}]
    fake.worker = [*([] if answers else [{"delta": json.dumps(POINTS)}]), *ALONE_WORK, {"delta": "Ready"}]
    sleep = asyncio.sleep

    async def switch_off(seconds):
        if not fake.checker:
            runner.store.update_project(project["id"], checker_model=OFF)
        await sleep(0)
    monkeypatch.setattr(done_check.asyncio, "sleep", switch_off)
    chat = run(runner, project)
    assert chat["status"] == "done", chat["error"]
    assert show(chat)["alone"] and show(chat)["proven"] == 2 and not fake.worker


def test_the_old_code_never_touches_what_a_link_points_to(work, tmp_path):
    runner, project, fake = work
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "app.py").write_text("keep me")
    code = project["repo_path"]
    (tmp_path / "code" / "sub").mkdir()
    (tmp_path / "code" / "sub" / "app.py").write_text("old")
    git(code, "add", ".")
    git(code, "commit", "-qm", "sub")
    fake.checker = [POINTS, GOOD]
    fake.worker = [call("run_command", command=f"rm -r sub && ln -s {outside} sub"), *WORK, {"delta": "Ready"}]
    chat = run(runner, project)
    assert chat["status"] == "done", chat["error"]
    assert (outside / "app.py").read_text() == "keep me"


def test_doubt_of_the_user_is_checked_again(work):
    runner, project, fake = work
    fake.checker, fake.worker = [POINTS, GOOD], [*WORK, {"delta": "Ready"}]
    chat = run(runner, project)
    fake.checker, fake.worker = [POINTS, BAD, GOOD], [{"delta": "It is right"}, write("app.py", "one\nhours for 3\nthree\n"), {"delta": "Ready"}]

    async def doubt():
        runner.send(chat["id"], "It does not work with 3 rounds")
        await settle(runner)
    asyncio.run(doubt())
    seen = show(runner.store.get_chat(chat["id"]))
    assert not fake.checker and seen["checked"] and seen["proven"] == 2 and len(seen["rounds"]) == 2


def test_a_thread_waits_when_its_checker_is_gone(work, monkeypatch):
    runner, project, fake = work
    monkeypatch.setattr(done_check, "_PATIENCE_S", -1)
    known = runner._resolve_model

    def resolve(owner, endpoint, model):
        if not model:
            raise models.ModelUnavailable("gone")
        return known(owner, endpoint, model)
    runner._resolve_model = resolve
    runner.find_checker = lambda owner: CLAUDE if fake.checker else ("", "")
    fake.checker, fake.worker = [POINTS], [*WORK, {"delta": "Ready"}]
    chat = run(runner, project)
    assert chat["status"] == "error" and "nobody checked" in chat["error"]


def test_claude_does_not_check_itself(work):
    runner, project, fake = work
    runner.store.update_project(project["id"], thread_model="claude-sonnet")
    fake.worker = [{"delta": "Ready"}]
    chat = run(runner, runner.store.get_project(project["id"]))
    assert chat["status"] == "done" and not chat["done_check"]


def test_routes(work, monkeypatch):
    monkeypatch.setattr(models, "list_models", lambda owner: [{"endpoint_id": "cloud", "model": "claude-opus"}])
    runner, project, fake = work
    app = FastAPI()
    app.include_router(setup_project_thread_routes(runner=runner))
    monkeypatch.setattr("routes.project_thread_routes.require_user", lambda request: "me")
    monkeypatch.setattr("routes.project_thread_routes.owner_is_admin_or_single_user", lambda owner: True)
    web, api = TestClient(app), "/api/project-threads"
    assert web.get(f"{api}/models").json()["checker"] == "Claude"
    path = f"{api}/projects/{project['id']}"
    assert web.patch(path, json={"checker_endpoint_id": "cloud", "checker_model": "claude-opus"}).json()["checker_model"] == "claude-opus"
    assert web.patch(path, json={"checker_endpoint_id": "x", "checker_model": "y"}).status_code == 400
    off = web.patch(path, json={"checker_model": OFF}).json()
    assert (off["checker_endpoint_id"], off["checker_model"]) == ("", OFF)
    assert web.patch(path, json={"checker_endpoint_id": "", "checker_model": ""}).json()["checker_model"] == ""

    fake.checker, fake.worker = [POINTS, GOOD], [*WORK, {"delta": "Ready"}]
    chat = run(runner, runner.store.get_project(project["id"]))
    shown = next(item for item in web.get(path).json()["chats"] if item["id"] == chat["id"])["done_check"]
    assert (shown["by"], shown["proven"], shown["checked"]) == ("Claude", 2, True) and "output" not in shown["points"][0]
    proof = web.get(f"{api}/chats/{chat['id']}/proof/1").json()
    assert proof["ok"] and "failed" in proof["before"]
    assert web.get(f"{api}/chats/{chat['id']}/proof/0").status_code == web.get(f"{api}/chats/{chat['id']}/proof/3").status_code == 404


def words(expression):
    source = Path(__file__).resolve().parents[1].joinpath("static", "js", "projectDone.js").read_text(encoding="utf-8").replace("export ", "")
    return run_js(f"{source}\nconsole.log(JSON.stringify({expression}));")


def test_the_words_on_the_screen():
    rounds = "[{began: 0, at: 10, wrong: ['a']}, {began: 250, at: 260, wrong: %s}]"
    lines = words(f"roundLines({{rounds: {rounds % '[]'}, by: 'Claude', points: []}}, 'Qwen4')")
    assert [line["text"] for line in lines] == ["Round 1: sent back to Qwen4", "Round 2: everything is right"]
    assert lines[1]["small"] == "Repaired by Qwen4 in 4 min, without you."
    stuck = words(f"roundLines({{rounds: {rounds % repr(['b'])}, by: 'Claude', stuck: true, wrong: ['b'], points: []}}, 'Qwen4')")
    assert [line["text"] for line in stuck] == ["Rounds 1 to 2: sent back to Qwen4", "Still not right after 2 rounds"]
    assert words("roundLines({rounds: [], by: 'Claude', stuck: true, wrong: ['b'], points: [{how: 'test'}]}, 'Qwen4')")[0]["text"] == "Still not proven"
    why = "it also passes on the code from before your work, so it proves nothing. Test more"
    assert words(f"pointText({{how: 'test', why: '{why}'}}, {{by: 'Claude'}}, 'Qwen4', true)") == \
        "Not proven: it also passes on the code from before the work, so it proves nothing. Qwen4 goes on by itself."


def test_the_words_when_nobody_checks():
    assert words("pointText({how: 'read'}, {by: 'Qwen4', alone: true, checked: 'x'}, 'Qwen4')") == "Not read by anyone else."
    assert words("pointText({how: 'test', ok: true}, {by: 'Qwen4', alone: true}, 'Qwen4')") == "Test fails on the old code, passes now."
    assert words("pointText({how: 'read', ok: true}, {by: 'Claude', answer: true}, 'Qwen4')") == "Read by Claude in the answer."
    assert words("countText({alone: true, answer: true, proven: 0, points: [1]})") == ""


@pytest.mark.parametrize("output,missing", [
    ("E       ImportError: cannot import name 'hours' from 'app'", True),
    ("E   AttributeError: module 'app' has no attribute 'hours'\nFAILED test_a.py::test_a - AttributeError: module", True),
    ("Traceback (most recent call last):\n  File \"a.py\", line 1\nModuleNotFoundError: No module named 'hours'", True),
    ("TypeError: page.hours is not a function\n    at a.js:3", True),
    ("SyntaxError: The requested module './a.js' does not provide an export named 'hours'", True),
    ("E       assert 1 == 2\nE        +  where 1 = hours()", False),
    ("E   AttributeError: 'NoneType' object has no attribute 'text'", False),
    ("E   ImportError: cannot import name 'x'\nE   assert 1 == 2", False),
    ("AssertionError [ERR_ASSERTION]: 1 == 2", False), ("E   KeyError: 'hours'", False), ("3 failed", False)])
def test_failing_only_because_it_is_new(output, missing):
    assert bool(done_check.only_missing(output)) is missing


def test_the_thread_and_the_checker_hear_that_a_test_only_shows_that_something_is_new(work):
    runner, project, fake = work
    fake.checker = [POINTS, GOOD]
    fake.worker = [write("hours.py", "def hours():\n    return 3\n"), write("check_new.py", "from hours import hours\nassert hours()\n"),
                   prove(1, "python3 check_new.py", "check_new.py"), KEPT_WORKS, {"delta": "Done"}]
    chat = run(runner, project)
    assert chat["status"] == "done"
    told = next(message["content"] for message in runner.store.list_messages(chat["id"]) if message["meta"].get("name") == "prove_point")
    assert told.startswith("Proven: it passes on your code, but it fails on the old code only because something does not exist there yet")
    assert "only because something does not exist there yet" in fake.of(CLAUDE[1])[-1][1]["content"]
    assert "Odysseus: it fails on the old code only" in done_check.proof_of(chat, 1)["before"]


PICTURE = b"\x89PNG\r\n\x1a\nscreen"


def showing(runner, project, fake):
    chat = runner.store.create_thread(project["id"], "Hours", "", "")
    runner.store.update_chat(chat["id"], branch="odysseus/hours")
    runner.store.show_file(project["id"], chat["id"], "screen.png", "image", PICTURE)
    runner.store.show_file(project["id"], chat["id"], "sketch.svg", "image", b"<svg>the sketch</svg>")
    runner.store.show_file(project["id"], runner.store.main_chat(project["id"])["id"], "other.png", "image", PICTURE)

    async def go():
        runner.send(chat["id"], "Show the hours")
        await settle(runner)
        return runner.store.get_chat(chat["id"])
    return asyncio.run(go())


def test_the_checker_sees_what_the_thread_showed(work):
    runner, project, fake = work
    fake.checker, fake.worker = [POINTS, GOOD], [*WORK, {"delta": "Done, see screen.png"}]
    assert showing(runner, project, fake)["status"] == "done"
    text, *pictures = fake.of(CLAUDE[1])[-1][1]["content"]
    assert "- screen.png: picture 1 below this text" in text["text"] and "<svg>the sketch</svg>" in text["text"]
    assert "other.png" not in text["text"]
    assert [picture["image_url"]["url"].startswith("data:image/png;base64,") for picture in pictures] == [True]


def test_a_checker_that_cannot_see_judges_the_rest(work):
    runner, project, fake = work
    fake.checker, fake.worker = [POINTS, {"error": "image input is not supported"}, GOOD], [*WORK, {"delta": "Done"}]
    assert showing(runner, project, fake)["status"] == "done"
    last = fake.of(CLAUDE[1])[-1][1]["content"]
    assert isinstance(last, str) and "You cannot see the pictures" in last and "- screen.png" in last


def test_a_picture_that_models_refuse_is_only_named():
    assert done_check.picture_address(b"BM") == "" and done_check.picture_address(PICTURE + b"x" * 4_000_000) == ""
