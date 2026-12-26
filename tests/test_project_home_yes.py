"""Projects: the keys and the home network of the user. A command asks, unless the user marked the thread or the project, and
after the first one there is no way out."""
import json
import sys

import pytest

if sys.platform != "linux":
    pytest.skip("Commands of threads run on Linux only", allow_module_level=True)

from src.project_threads import commands, done_check, models
from src.project_threads.commands import MODE_NUMBERS, NO_INTERNET, RUN_COMMAND, with_home
from src.project_threads.git_ops import GitError
from src.project_threads.store import Store
from src.project_threads.tools import ToolError
from tests.test_project_commands import box, client, needs_box, places, results, thread, until  # noqa: F401
from tests.test_project_done_check import GOOD, POINTS, build
from tests.test_project_connections import home, tool  # noqa: F401
from tests.test_project_pulls import linked, work, world  # noqa: F401
from tests.test_project_threads import call, repo, settle, setup  # noqa: F401

KEY = "abcdef0123456789"
LISTED = "ls -a"  # on the list of commands that run without a question, and there on every computer


def at_home(runner, project, box, mode):  # noqa: F811
    """A project with the home network open and one key."""
    box("home")
    runner.commands.home.set_addresses([{"address": "192.168.0.215", "name": "tower"}])
    runner.commands.home.save_key(project["id"], "UNRAID_API_KEY", KEY)
    runner.store.update_project(project["id"], commands_home=1, commands_ask=MODE_NUMBERS[mode])


def watch(runner):
    """Which box each command ran in, and with which keys."""
    real, seen = runner.commands.boxes.run, []

    async def run(folder, command, box_name, seconds, on_text, keys=None):
        seen.append((command, box_name, sorted(keys or {})))
        return await real(folder, command, box_name, seconds, on_text, keys)
    runner.commands.boxes.run = run
    return seen


def offers(runner, fake):
    """What each request offered to the model: the choices of every tool."""
    seen = []

    def stream(url, model, messages, **kwargs):
        seen.append({tool["function"]["name"]: tool["function"]["parameters"].get("properties", {}) for tool in kwargs["tools"]})
        return fake(url, model, messages, **kwargs)
    runner._stream = stream
    return seen


def state_of(runner, chat):
    state = runner.store.get_chat(chat["id"])
    return state, runner.commands.asked(state)


@pytest.mark.parametrize("box_name,known,has_keys,home_always,asks", [
    ("offline", False, True, False, ["ask"]), ("offline", True, True, False, []),
    # Until the user marked the thread or the project, also for a command from the list.
    ("home", True, True, False, ["ask", "approve"]), ("home", False, False, False, ["ask", "approve"]),
    # In a thread or a project that the user marked: as a command without a network.
    ("home", True, True, True, []), ("home", False, True, True, ["ask"]), ("home", False, False, True, ["ask"]),
    ("online", True, False, False, ["ask", "approve"]), ("online", True, True, False, ["ask", "approve", "full"]),
    ("online", True, True, True, ["ask", "approve", "full"])])
def test_what_each_mode_asks_at_home(box_name, known, has_keys, home_always, asks):
    assert [mode for mode in commands.MODES if commands.needs_yes(mode, box_name, known, has_keys, home_always)] == asks


def test_the_choice_for_home_is_only_offered_where_the_user_opened_it():
    assert with_home(RUN_COMMAND, False) is RUN_COMMAND
    offered = with_home(RUN_COMMAND, True)["function"]["parameters"]["properties"]
    assert "home" in offered and "home" not in RUN_COMMAND["function"]["parameters"]["properties"]


@needs_box
@pytest.mark.parametrize("mode", ["ask", "approve", "full"])
async def test_a_command_without_home_gets_no_key(thread, box, mode):  # noqa: F811
    runner, project, fake = thread
    at_home(runner, project, box, mode)
    seen, offered = watch(runner), offers(runner, fake)
    fake.script["thread"] = [[call("run_command", command=LISTED)], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Plain", "do it")
    await settle(runner)
    state, _ = state_of(runner, chat)
    assert state["status"] == "done" and not state["home_since"]
    assert seen == [(LISTED, "offline", [])]
    # The model reads how it works, but not the key.
    prompt = fake.requests[0][1][0]["content"]
    assert "home=true" in prompt and "UNRAID_API_KEY" in prompt and KEY not in prompt
    assert "home" in offered[0]["run_command"]


@needs_box
@pytest.mark.parametrize("mode", ["ask", "approve"])
async def test_a_home_command_asks_until_the_user_marks_the_thread(thread, box, mode):  # noqa: F811
    runner, project, fake = thread
    at_home(runner, project, box, mode)
    seen = watch(runner)
    fake.script["thread"] = [[call("run_command", command=LISTED, home=True)], [call("run_command", command=LISTED, home=True)],
                             [call("run_command", command=LISTED, home=True)],
                             [call("run_command", command="touch a.txt", home=True)], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Home", "do it")
    await settle(runner)
    state, asked = state_of(runner, chat)
    assert state["status"] == "waiting" and not state["home_since"] and not seen
    assert asked["access"] and asked["once"] and asked["keys"] == ["UNRAID_API_KEY"] and asked["home"] == ["192.168.0.215 (tower)"]
    # A yes about the home network makes no rule for this one command.
    assert asked["always"] == [] and not asked["internet"]
    with pytest.raises(GitError, match="only be allowed once"):
        runner.commands.answer(project, chat["id"], asked["id"], "always")

    # Once is once: the same command asks again, also from the list. The way out is closed from the first one on.
    runner.commands.answer(project, chat["id"], asked["id"], "once")
    await settle(runner)
    state, asked = state_of(runner, chat)
    assert seen == [(LISTED, "home", ["UNRAID_API_KEY"])] and state["home_since"] and not state["home_always"]
    assert state["status"] == "waiting" and asked["access"] and asked["command"] == LISTED

    # Always for this thread: the home network and the keys are no reason to ask any more.
    runner.commands.answer(project, chat["id"], asked["id"], "thread")
    await settle(runner)
    state, asked = state_of(runner, chat)
    assert state["home_always"] and not runner.store.get_project(project["id"])["commands_home_always"]
    assert seen[:3] == [(LISTED, "home", ["UNRAID_API_KEY"])] * 3
    if mode == "approve":
        assert state["status"] == "done" and seen[3:] == [("touch a.txt", "home", ["UNRAID_API_KEY"])]
        return
    # With "Ask for approval" a command that is not on the list asks, as it does without a network. That is about one command.
    assert len(seen) == 3 and state["status"] == "waiting" and asked["command"] == "touch a.txt" and not asked["access"]
    assert asked["always"] == ["touch a.txt"] and asked["keys"] == ["UNRAID_API_KEY"]
    # The answers about the home network do not belong to such a question.
    for answer in ("thread", "project"):
        with pytest.raises(GitError, match="about one command"):
            runner.commands.answer(project, chat["id"], asked["id"], answer)
    assert not runner.store.get_project(project["id"])["commands_home_always"]


@needs_box
async def test_always_for_the_project_counts_for_its_other_threads(thread, box):  # noqa: F811
    runner, project, fake = thread
    at_home(runner, project, box, "approve")
    seen = watch(runner)
    fake.script["thread"] = [[call("run_command", command=LISTED, home=True)], [call("run_command", command=LISTED, home=True)],
                             [{"delta": "Done"}], [{"delta": "Done"}],
                             [call("run_command", command=LISTED, home=True)], [{"delta": "Done"}]]
    first = runner.start_thread(project, "First", "do it")
    await settle(runner)
    second = runner.start_thread(project, "Second", "do it")
    await settle(runner)
    assert [state_of(runner, chat)[0]["status"] for chat in (first, second)] == ["waiting", "waiting"] and not seen
    _, asked = state_of(runner, first)
    runner.commands.answer(project, first["id"], asked["id"], "project")
    await settle(runner)
    # The other thread that waited with such a question goes on by itself.
    for chat in (first, second):
        state, _ = state_of(runner, chat)
        assert state["status"] == "done" and state["home_since"] and not state["home_always"]
    assert runner.store.get_project(project["id"])["commands_home_always"]

    third = runner.start_thread(runner.store.get_project(project["id"]), "Third", "do it")
    await settle(runner)
    state, _ = state_of(runner, third)
    # A later thread is not asked, and the way out closes for it as well.
    assert state["status"] == "done" and state["home_since"] and seen == [(LISTED, "home", ["UNRAID_API_KEY"])] * 3


@needs_box
async def test_a_thread_that_waits_goes_on_when_the_user_marks_it(thread, box):  # noqa: F811
    runner, project, fake = thread
    at_home(runner, project, box, "approve")
    seen = watch(runner)
    fake.script["thread"] = [[call("run_command", command=LISTED, home=True)], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Wait", "do it")
    await settle(runner)
    assert state_of(runner, chat)[0]["status"] == "waiting" and not seen
    runner.commands.set_home_always(chat["id"], True)
    await settle(runner)
    state, _ = state_of(runner, chat)
    assert state["status"] == "done" and state["home_always"] and seen == [(LISTED, "home", ["UNRAID_API_KEY"])]
    # The user can take it back.
    runner.commands.set_home_always(chat["id"], False)
    assert not runner.store.get_chat(chat["id"])["home_always"]


@needs_box
async def test_always_is_only_for_an_open_home_network(thread, box):  # noqa: F811
    runner, project, fake = thread
    at_home(runner, project, box, "approve")
    seen = watch(runner)
    fake.script["thread"] = [[call("run_command", command=LISTED, home=True)], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Closed", "do it")
    await settle(runner)
    _, asked = state_of(runner, chat)
    # The user closes the home network while the question is still there.
    runner.store.update_project(project["id"], commands_home=0)
    for answer in ("thread", "project"):
        with pytest.raises(GitError, match="closed for this project"):
            runner.commands.answer(project, chat["id"], asked["id"], answer)
    with pytest.raises(GitError, match="closed for this project"):
        runner.commands.set_home_always(chat["id"], True)
    state, _ = state_of(runner, chat)
    assert not state["home_always"] and not runner.store.get_project(project["id"])["commands_home_always"]
    # A yes for this one time does not open it again either.
    runner.commands.answer(project, chat["id"], asked["id"], "once")
    await settle(runner)
    state, _ = state_of(runner, chat)
    assert state["status"] == "done" and not seen and not state["home_since"]
    assert "did not open the home network" in results(runner, chat)[-1]


async def test_a_proof_at_home_needs_access_that_lasts(tmp_path, repo, monkeypatch):  # noqa: F811
    """Odysseus runs a proof again by itself, on other code and later. Nobody is asked then, so a yes for one time is not enough."""
    monkeypatch.setattr(models, "known_secrets", lambda: ())
    monkeypatch.setattr(done_check, "_WAIT_S", (0,))
    runner, project, fake = build(str(tmp_path / "data"), repo)
    runner.commands.home.set_addresses([{"address": "192.168.0.215", "name": "tower"}])
    runner.commands.home.save_key(project["id"], "UNRAID_API_KEY", KEY)
    runner.store.update_project(project["id"], commands_home=1)
    seen = watch(runner)
    fake.checker = [POINTS, GOOD]
    fake.worker = [call("write_file", path="app.py", content="one\nhours\nthree\n"),
                   call("write_file", path="check.sh", content="grep -q hours app.py\n"),
                   call("prove_point", point=1, command="bash check.sh", test_files=["check.sh"], home=True),
                   call("write_file", path="more.txt", content="x\n"), call("prove_point", point=2, command="grep one app.py"),
                   {"delta": "Ready"}]
    chat = runner.start_thread(runner.store.get_project(project["id"]), "Hours", "Show the hours")
    await settle(runner)
    state, asked = state_of(runner, chat)
    # Nothing ran at home yet. What did run is the check of Odysseus on a file that the thread wrote, without a network.
    assert state["status"] == "waiting" and asked["access"] and not asked["once"] and all(item[1] == "offline" for item in seen)
    with pytest.raises(GitError, match="whole thread"):
        runner.commands.answer(project, chat["id"], asked["id"], "once")
    # The user marks the thread. The question is not needed any more, so the proof goes on.
    runner.commands.set_home_always(chat["id"], True)
    await settle(runner)
    state, _ = state_of(runner, chat)
    assert state["status"] == "done", state["error"]
    proofs = [item for item in seen if item[0] == "bash check.sh"]
    # On the new code, on the old code, and once more after the later change: each with the home network, and nobody was asked again.
    assert len(proofs) >= 3 and all(item[1:] == ("home", ["UNRAID_API_KEY"]) for item in proofs)
    assert all(box_name == "offline" for command, box_name, _ in seen if command != "bash check.sh")


@needs_box
async def test_a_no_keeps_the_thread_away_from_home(thread, box):  # noqa: F811
    runner, project, fake = thread
    at_home(runner, project, box, "approve")
    seen = watch(runner)
    fake.script["thread"] = [[call("run_command", command=LISTED, home=True)],
                             [call("run_command", command="touch net.txt", internet=True)], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "No", "do it")
    await settle(runner)
    _, asked = state_of(runner, chat)
    runner.commands.answer(project, chat["id"], asked["id"], "no")
    await settle(runner)
    state, asked = state_of(runner, chat)
    # It never was at home, so it may still ask for internet.
    assert not state["home_since"] and not seen and asked["internet"] and not asked["access"]


@needs_box
async def test_after_home_a_thread_has_no_internet(thread, box):  # noqa: F811
    runner, project, fake = thread
    at_home(runner, project, box, "full")
    seen = watch(runner)
    fake.script["thread"] = [[call("run_command", command="touch a.txt", home=True)],
                             [call("run_command", command="touch net.txt", internet=True)],
                             [call("web_search", query="how")], [call("read_page", url="https://example.com/")], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Closed", "do it")
    await settle(runner)
    state, _ = state_of(runner, chat)
    # Full access asks nothing, and still the way out closes.
    assert state["status"] == "done" and state["home_since"]
    assert seen == [("touch a.txt", "home", ["UNRAID_API_KEY"])]
    answers = results(runner, chat)
    assert answers[0].startswith("[passed") and all(NO_INTERNET in answer for answer in answers[1:4])
    first, later = fake.requests[0][2], fake.requests[1][2]
    assert {"web_search", "read_page"} <= first and not {"web_search", "read_page"} & later
    assert NO_INTERNET in str(fake.requests[1][1])


@needs_box
async def test_home_and_internet_never_go_together(thread, box):  # noqa: F811
    runner, project, fake = thread
    at_home(runner, project, box, "full")
    seen = watch(runner)
    fake.script["thread"] = [[call("run_command", command="touch a.txt", home=True, internet=True)],
                             [call("run_command", command="touch a.txt", home="yes")], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Both", "do it")
    await settle(runner)
    answers = results(runner, chat)
    assert "not both" in answers[0] and "true or false" in answers[1] and not seen
    assert not runner.store.get_chat(chat["id"])["home_since"]


@needs_box
async def test_home_is_refused_where_the_user_did_not_open_it(thread, box):  # noqa: F811
    runner, project, fake = thread
    box("home")
    runner.commands.home.set_addresses([{"address": "192.168.0.215"}])
    runner.commands.home.save_key(project["id"], "UNRAID_API_KEY", KEY)
    runner.store.update_project(project["id"], commands_ask=MODE_NUMBERS["full"])
    seen, offered = watch(runner), offers(runner, fake)
    fake.script["thread"] = [[call("run_command", command="touch a.txt", home=True)], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Off", "do it")
    await settle(runner)
    assert "did not open the home network" in results(runner, chat)[0] and not seen
    assert "home" not in offered[0]["run_command"] and not runner.store.get_chat(chat["id"])["home_since"]


@needs_box
async def test_a_yes_counts_for_the_box_that_the_user_saw(thread, box):  # noqa: F811
    """The same words with home=true are another command than without."""
    runner, project, fake = thread
    at_home(runner, project, box, "ask")
    seen = watch(runner)
    plain = {"type": "tool_calls", "calls": [{"id": "same", "name": "run_command", "arguments": json.dumps({"command": "touch a.txt"})}]}
    home = {"type": "tool_calls", "calls": [{"id": "same", "name": "run_command",
                                             "arguments": json.dumps({"command": "touch a.txt", "home": True})}]}
    fake.script["thread"] = [[plain], [home], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Box", "do it")
    await settle(runner)
    _, asked = state_of(runner, chat)
    assert asked["box"] == "offline"
    runner.commands.answer(project, chat["id"], asked["id"], "once")
    await settle(runner)
    state, asked = state_of(runner, chat)
    assert seen == [("touch a.txt", "offline", [])]
    assert state["status"] == "waiting" and asked["box"] == "home" and asked["access"] and not state["home_since"]


@needs_box
async def test_running_again_never_opens_more(thread, box):  # noqa: F811
    """What Odysseus runs again by itself asks nothing, so it gets no more than the thread had."""
    runner, project, fake = thread
    at_home(runner, project, box, "approve")
    seen = watch(runner)
    fake.script["thread"] = [[call("run_command", command=LISTED)], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Again", "do it")
    await settle(runner)
    runner.live[chat["id"]] = {}
    # A proof from before this rule has no choice in it: it runs without the home network.
    _, passed = await runner.commands.run_at(project, chat, {"command": LISTED, "minutes": 1})
    assert passed and seen[-1] == (LISTED, "offline", [])
    for more in ({"home": True}, {"internet": True}):
        with pytest.raises(ToolError, match="cannot run again by itself"):
            await runner.commands.run_at(project, chat, {"command": LISTED, "minutes": 1, **more})
    assert len(seen) == 2 and not runner.store.get_chat(chat["id"])["home_since"]

    # A thread that was at home with a yes for one time: nobody would be asked now, so it does not run.
    runner.store.update_chat(chat["id"], home_since=1.0)
    with pytest.raises(ToolError, match="cannot run again by itself"):
        await runner.commands.run_at(project, chat, {"command": LISTED, "minutes": 1, "home": True})
    assert len(seen) == 2
    # It does when the user marked the thread, or the project, or chose full access.
    marks = ({"chat": {"home_always": 1}}, {"chat": {"home_always": 0}, "project": {"commands_home_always": 1}},
             {"project": {"commands_home_always": 0, "commands_ask": MODE_NUMBERS["full"]}})
    for number, mark in enumerate(marks, 3):
        runner.store.update_chat(chat["id"], **mark.get("chat", {}))
        runner.store.update_project(project["id"], **mark.get("project", {}))
        _, passed = await runner.commands.run_at(project, chat, {"command": LISTED, "minutes": 1, "home": True})
        assert passed and len(seen) == number and seen[-1] == (LISTED, "home", ["UNRAID_API_KEY"])
    # And not any more once the user closed the home network, or in a thread that never was there.
    runner.store.update_chat(chat["id"], home_since=0)
    with pytest.raises(ToolError, match="cannot run again by itself"):
        await runner.commands.run_at(project, chat, {"command": LISTED, "minutes": 1, "home": True})
    runner.store.update_chat(chat["id"], home_since=1.0)
    runner.store.update_project(project["id"], commands_home=0)
    with pytest.raises(ToolError, match="cannot run again by itself"):
        await runner.commands.run_at(project, chat, {"command": LISTED, "minutes": 1, "home": True})
    assert len(seen) == 5


# The other ways out

async def test_after_home_a_connection_asks_every_time(home):  # noqa: F811
    runner, project, fake, servers = home
    fake.script["thread"] = [[call(tool("get_lights"))], [{"delta": "Two"}], [call(tool("get_lights"))], [{"delta": "Two"}],
                             [call(tool("get_lights"))], [{"delta": "Two"}]]
    chat = runner.start_thread(project, "Lights", "Which lights are on?")
    await settle(runner)
    # Reading asks nothing in a thread that knows no key.
    assert runner.store.get_chat(chat["id"])["status"] == "done" and len(servers.calls) == 1

    runner.store.update_chat(chat["id"], home_since=1.0)
    for _ in range(2):
        runner.send(chat["id"], "Again")
        await settle(runner)
        state = runner.store.get_chat(chat["id"])
        assert state["status"] == "waiting" and len(servers.calls) == 1
        # Also "always" is a yes for this one time only, and makes no rule.
        runner.connections.answer(project, chat["id"], runner.connections.question(state)["id"], "always")
        await settle(runner)
        servers.calls.pop()
        assert runner.connections.always(runner.store.get_project(project["id"])) == []


async def test_after_home_the_user_sends_the_work_to_github(world):  # noqa: F811
    runner, _, fake, github, _ = world
    project = await linked(world)
    chat = await work(world, project, "Home", call("write_file", path="a.txt", content="1\n"))
    sent = github.head(chat["branch"])
    assert chat["pr_state"] == "testing" and sent

    runner.store.update_chat(chat["id"], home_since=1.0)
    fake.script["thread"] += [[call("write_file", path="a.txt", content="2\n")], [{"delta": "Ok"}]]
    runner.send(chat["id"], "change it")
    await settle(runner)
    chat = runner.store.get_chat(chat["id"])
    assert (chat["status"], chat["pr_state"], chat["pr_problem"]) == ("done", "blocked", "home")
    assert "home network" in chat["pr_note"] and github.head(chat["branch"]) == sent

    # Only the version that the user looked at goes out.
    for looked_at, says in (("", "Look at the changes first"), (sent, "changed after you looked")):
        with pytest.raises(GitError, match=says):
            await runner.pulls.retry(project, chat["id"], looked_at)
    assert github.head(chat["branch"]) == sent and runner.store.get_chat(chat["id"])["pr_problem"] == "home"
    await runner.pulls.retry(project, chat["id"], chat["head_commit"])
    chat = runner.store.get_chat(chat["id"])
    assert chat["pr_state"] == "testing" and github.head(chat["branch"]) not in ("", sent)

    # A closed pull request is not a way around it, and the work goes in a new one.
    old = chat["pr_number"]
    await runner.pulls.close(project, chat["id"])
    await runner.pulls.retry(project, chat["id"])
    chat = runner.store.get_chat(chat["id"])
    assert (chat["pr_state"], chat["pr_problem"]) == ("blocked", "home")
    await runner.pulls.retry(project, chat["id"], chat["head_commit"])
    chat = runner.store.get_chat(chat["id"])
    assert chat["pr_state"] == "testing" and chat["pr_number"] not in (0, old)


def test_a_thread_from_before_the_update_that_had_the_keys_is_known(tmp_path):
    store = Store(str(tmp_path / "data"))
    marks = {}
    for name, fields, key, ran in (("on", {"commands_home": 1}, False, True), ("off with a key", {}, True, True),
                                   ("never", {}, False, True), ("no command", {"commands_home": 1}, True, False)):
        project = store.create_project("me", name, str(tmp_path), "main")
        store.update_project(project["id"], **fields)
        if key:
            store.save_project_key(project["id"], "UNRAID_API_KEY", KEY)
        chat = store.create_thread(project["id"], name)
        if ran:
            store.add_message(chat["id"], "assistant", "", {"tool_calls": [call("run_command", command="ls")]})
        marks[name] = chat["id"]
    with store._db() as db:
        db.execute("ALTER TABLE chats DROP COLUMN home_since")
    store = Store(str(tmp_path / "data"))
    assert {name for name, chat in marks.items() if store.get_chat(chat)["home_since"]} == {"on", "off with a key"}
    first = store.get_chat(marks["on"])["home_since"]
    assert Store(str(tmp_path / "data")).get_chat(marks["on"])["home_since"] == first


@needs_box
async def test_a_yes_does_not_open_what_the_user_closed_since(thread, box):  # noqa: F811
    runner, project, fake = thread
    at_home(runner, project, box, "approve")
    seen = watch(runner)
    fake.script["thread"] = [[call("run_command", command=LISTED, home=True)], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Closed", "do it")
    await settle(runner)
    _, asked = state_of(runner, chat)
    runner.store.update_project(project["id"], commands_home=0)
    runner.commands.answer(project, chat["id"], asked["id"], "once")
    await settle(runner)
    state, _ = state_of(runner, chat)
    assert "did not open the home network" in results(runner, chat)[-1] and not seen
    # The yes is used up, and the thread never was at home.
    assert state["status"] == "done" and not state["asked"] and not state["home_since"]


@needs_box
def test_api_always_for_a_thread_and_for_the_project(client, thread, box):  # noqa: F811
    api, _, project = client
    at_home(thread[0], thread[1], box, "approve")
    thread[2].script["thread"] = [[call("run_command", command=LISTED, home=True)], [{"delta": "Done"}]]
    chat_id = api.post(f"{project}/threads", json={"title": "Ask", "task": "do it"}).json()["id"]
    state = lambda: next(chat for chat in api.get(project).json()["chats"] if chat["id"] == chat_id)  # noqa: E731
    asked = until(lambda: state()["asked"])
    assert asked["access"] and asked["once"] and asked["keys"] == ["UNRAID_API_KEY"] and not state()["home_always"]
    chat = f"/api/project-threads/chats/{chat_id}"
    assert api.post(f"{chat}/command", json={"id": asked["id"], "answer": "thread"}).status_code == 200
    until(lambda: state()["status"] == "done")
    assert state()["home_always"] and state()["after_home"]
    # These answers are for commands only: a connection knows once, always and no.
    assert api.post(f"{chat}/connection", json={"id": "x", "answer": "thread"}).status_code == 422

    # The user can take it back for the thread, and mark the project.
    assert api.patch(chat, json={"home_always": False}).json()["home_always"] is False
    assert api.patch(f"{project}/commands", json={"home_always": True}).json()["commands"]["home_always"] is True
    assert api.patch(chat, json={"home_always": True}).json()["home_always"] is True
    main = next(item["id"] for item in api.get(project).json()["chats"] if item["kind"] == "main")
    assert api.patch(f"/api/project-threads/chats/{main}", json={"home_always": True}).status_code == 400
    # Closing the home network takes back every always in the project, and while it is closed nothing can be marked.
    closed = api.patch(f"{project}/commands", json={"home": False}).json()["commands"]
    assert (closed["home"], closed["home_always"], state()["home_always"]) == (False, False, False)
    assert api.patch(f"{project}/commands", json={"home_always": True}).status_code == 400
    assert api.patch(f"{project}/commands", json={"home": False, "home_always": True}).status_code == 400
    assert api.patch(chat, json={"home_always": True}).status_code == 400
    # Opening it again starts with asking.
    assert api.patch(f"{project}/commands", json={"home": True}).json()["commands"]["home_always"] is False
    assert state()["home_always"] is False
    # Both at once is one choice of the user.
    both = api.patch(f"{project}/commands", json={"home": True, "home_always": True}).json()["commands"]
    assert (both["home"], both["home_always"]) == (True, True)
    # The way out stays closed for a thread that was there.
    assert state()["after_home"]
