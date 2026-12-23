"""What the main chat sees without starting a thread: git, how far the threads are, and whether they can run commands."""
import asyncio
import json

import pytest

from src.project_threads import context, own_settings
from src.project_threads.git_ops import Git
from src.project_threads.git_view import GitView
from src.project_threads.tools import ToolError
from tests.test_project_folders import two  # noqa: F401
from tests.test_project_pulls import client, world  # noqa: F401
from tests.test_project_threads import call, git, repo, settle, setup  # noqa: F401

STEPS = [{"text": "Look", "status": "done"}, {"text": "Build the page", "status": "doing"}, {"text": "Test", "status": "todo"}]


@pytest.fixture
def look(repo, tmp_path):  # noqa: F811
    view = GitView(Git(str(tmp_path / "g")), str(repo), known=("key-from-the-settings",))
    return lambda what, **arguments: view.read({"what": what, **arguments})


def commit(folder, message, **files):
    for name, text in files.items():
        (folder / name.replace("_dot_", ".")).write_text(text)
    git(folder, "add", "-Af", ".")
    git(folder, "commit", "-qm", message)


# Git

def test_log_shows_the_latest_commits_and_stays_short(look, repo):  # noqa: F811
    for number in range(40):
        commit(repo, f"change {number}", app_dot_py=f"{number}\n")
    lines = look("log").splitlines()
    assert len(lines) == 11 and "t: change 39" in lines[0] and lines[-1] == "[there are older commits]"
    assert len(look("log", count=500).splitlines()) == 31
    assert look("log", commit="HEAD~3..HEAD").count("change") == 3
    assert look("log", path="app.py", count="2").count("change") == 2


def test_status_and_diff_show_what_is_not_committed(look, repo):  # noqa: F811
    assert "Branch: custom" in look("status") and "Everything is committed." in look("status")
    assert look("diff") == "[no changes]"
    (repo / "app.py").write_text("one\n2\nthree\n")
    (repo / "new.txt").write_text("x")
    status, diff = look("status"), look("diff")
    assert " M app.py" in status and "?? new.txt" in status and "start" in status
    assert "app.py +1 -1" in diff and "-two\n+2" in diff


def test_a_commit_and_a_merge_show_their_changes(look, repo):  # noqa: F811
    commit(repo, "second", app_dot_py="one\n", b_dot_py="b\n")
    shown = look("commit", commit="HEAD")
    assert "second" in shown and "Changed files: 2" in shown and "app.py +0 -2" in shown and "+b" in shown
    assert "b.py" not in look("commit", path="app.py")
    git(repo, "checkout", "-qb", "side")
    commit(repo, "on the side", side_dot_py="side\n")
    git(repo, "checkout", "-q", "custom")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    assert "side.py +1 -0" in look("commit") and "merge side" in look("show")
    assert "side.py +1 -0" in look("diff", commit="HEAD~1..side")


def test_a_large_change_is_cut_off(look, repo):  # noqa: F811
    commit(repo, "large", **{f"f{number}_dot_py": "line of text\n" * 300 for number in range(50)}, wide_dot_js="x" * 100_000)
    shown = look("commit")
    assert len(shown) < 8_000 and "Changed files: 51" in shown and "[21 more files]" in shown and "Give the path of one file" in shown
    assert len(look("commit", path="wide.js")) < 1_000


def test_protected_files_and_keys_stay_out(look, repo):  # noqa: F811
    commit(repo, "keys", _dot_env="KEY=findme\n", app_dot_py="key-from-the-settings\ntoken = get_token()\n")
    shown = look("commit")
    assert "findme" not in shown and ".env" not in shown and "[1 protected files left out]" in shown
    assert "key-from-the-settings" not in shown and "token = get_token()" in shown
    (repo / ".env").write_text("KEY=other\n")
    assert ".env" not in look("status") and "other" not in look("diff")
    for path in (".env", "sub/../.env", "../x", "/etc/passwd", ".git/config"):
        with pytest.raises(ToolError):
            look("diff", path=path)


@pytest.mark.parametrize("name", ["--output=/tmp/x", "-p", "HEAD:.env", "nowhere", "a b", "HEAD..--all", "$(id)", "HEAD\n"])
def test_only_real_commits_reach_git(look, name):
    for what in ("log", "diff", "commit"):
        if name.strip() == "HEAD":
            look(what, commit=name)
            continue
        with pytest.raises(ToolError):
            look(what, commit=name)


def test_wrong_input_gives_a_clear_error(look):
    for arguments in ({"what": "push"}, {"what": ["log"]}, {"what": "log", "count": "many"}, {"what": "diff", "path": 3}):
        with pytest.raises(ToolError):
            look(**arguments)


async def test_the_main_chat_sees_the_work_of_a_thread(setup):  # noqa: F811
    runner, project, fake = setup
    fake.script["thread"] = [[call("write_file", path="page.html", content="<p>hi</p>\n")], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Page", "Make a page")
    await settle(runner)
    fake.script["main"] = [[call("read_git", what="diff", thread_id=chat["id"])], [call("read_git", what="log", thread_id=chat["id"])],
                           [call("read_git", what="log")], [call("read_git", what="diff", thread_id="nothing")], [{"delta": "Fine"}]]
    main = runner.store.main_chat(project["id"])["id"]
    runner.send(main, "What did it change?")
    await settle(runner)
    diff, log, own, wrong = [m["content"] for m in runner.store.list_messages(main) if m["role"] == "tool"]
    assert "page.html +1 -0" in diff and "+<p>hi</p>" in diff and "start" not in log and "start" in own and wrong.startswith("Error")
    chat = runner.store.get_chat(chat["id"])
    await runner.merge(project, chat["id"], chat["head_commit"])
    with pytest.raises(ToolError, match="merged as commit"):
        await runner._main_tool(project, "read_git", {"what": "diff", "thread_id": chat["id"]})
    merged = runner.store.get_chat(chat["id"])["merged_commit"][:12]
    assert "page.html" in await runner._main_tool(project, "read_git", {"what": "commit", "commit": merged})


async def test_git_asks_for_a_folder_when_there_are_more(two):  # noqa: F811
    runner, project, fake, *_ = two
    assert "port" not in await runner._main_tool(project, "read_git", {"what": "log", "folder": "score"})
    with pytest.raises(ToolError, match="one of: code, score"):
        await runner._main_tool(project, "read_git", {"what": "log"})
    fake.script["main"] = [[{"delta": "Hi"}]]
    offered = {}
    first = runner._stream

    def stream(url, model, messages, **kwargs):
        offered.update({tool["function"]["name"]: tool["function"]["parameters"] for tool in kwargs["tools"]})
        return first(url, model, messages, **kwargs)
    runner._stream = stream
    runner.send(runner.store.main_chat(project["id"])["id"], "Hi")
    await settle(runner)
    assert offered["read_git"]["properties"]["folder"]["enum"] == ["code", "score"] and offered["read_git"]["required"] == ["what"]


def test_what_these_tools_show_is_not_the_wish_of_the_user():
    assert {"read_git", "list_threads"} <= own_settings._OUTSIDE


# The threads

async def test_the_list_tells_how_far_a_thread_is_and_what_it_waits_for(setup):  # noqa: F811
    runner, project, fake = setup
    options = [{"label": "Red"}, {"label": "Blue"}]
    fake.script["thread"] = [[{"delta": "The report is ready"}]]
    runner.start_thread(project, "Report", "x")
    await settle(runner)
    fake.script["thread"] = [[call("update_steps", steps=STEPS)], [call("ask_user", question="Which color?", options=options)]]
    runner.start_thread(project, "Color", "x")
    await settle(runner)
    fake.gate = asyncio.Event()
    fake.script["thread"] = [[{"delta": "ok"}]] * 3
    working = [runner.start_thread(project, f"Work {number}", "x") for number in range(3)]
    runner.store.add_message(working[0]["id"], "tool", "ok", {"steps": STEPS})
    await asyncio.sleep(0.05)
    shown = await runner._main_tool(project, "list_threads", {})
    now, finished = shown.split("\n\n")
    assert "Color" in now and "waits for the answer (Which color?) | step 2 of 3: Build the page" in now
    assert "Work 0" in now and "| working | step 2 of 3: Build the page | now " in now and "waits for a free place" in now
    assert finished.startswith("Finished") and "Report" in finished and "finished | The report is ready" in finished
    assert "Report" in await runner._main_tool(project, "list_threads", {"text": "REPORT is"})
    assert "Color" not in await runner._main_tool(project, "list_threads", {"text": "ready"})
    assert "none of the 5 threads" in await runner._main_tool(project, "list_threads", {"text": "zebra"})
    fake.gate.set()
    await settle(runner)


async def test_a_long_list_shows_the_latest_and_counts_the_rest(setup):  # noqa: F811
    runner, project, _ = setup
    assert await runner._main_tool(project, "list_threads", {}) == "[no threads yet]"
    for number in range(25):
        chat = runner.store.create_thread(project["id"], f"Old {number}")
        runner.store.update_chat(chat["id"], status="done", summary="x" * 240)
    shown = await runner._main_tool(project, "list_threads", {})
    assert "Old 24 " in shown and "Old 9 " not in shown and "[10 older threads" in shown and len(shown) < 5_000
    assert "Old 3 " in await runner._main_tool(project, "list_threads", {"text": "old 3"})


async def test_a_message_carries_the_threads_of_that_moment(setup):  # noqa: F811
    runner, project, fake = setup
    main = runner.store.main_chat(project["id"])["id"]
    fake.script["main"] = [[{"delta": "Hi"}], [{"delta": "Busy"}], [{"delta": "Still"}], [{"delta": "Done"}]]
    runner.send(main, "First")
    await settle(runner)
    chat = runner.store.create_thread(project["id"], "Page")
    runner.store.update_chat(chat["id"], status="running")
    runner.store.add_message(chat["id"], "tool", "ok", {"steps": STEPS})
    runner.send(main, "How far is it?")
    await settle(runner)
    first, second = (messages for _, messages, _ in fake.requests)
    assert "not finished" not in first[-1]["content"]
    assert second[-1]["content"].startswith("How far is it?") and '- "Page": working, step 2 of 3' in second[-1]["content"]
    assert "Build the page" not in second[-1]["content"]
    assert runner.store.list_messages(main)[2]["content"] == "How far is it?"
    # What the model read before stays the same, so a local model does not read it again.
    runner.store.update_chat(chat["id"], status="done")
    runner.send(main, "And now?")
    await settle(runner)
    third = fake.requests[2][1]
    assert third[:len(second)] == second and "not finished" not in third[-1]["content"]


async def test_a_thread_knows_what_earlier_threads_did(setup):  # noqa: F811
    runner, project, fake = setup
    fake.script["thread"] = [[{"delta": "Made the **login** page"}], [{"delta": "ok"}]]
    runner.start_thread(project, "Login", "x")
    await settle(runner)
    runner.start_thread(project, "Logout", "x")
    await settle(runner)
    first, second = (messages[0]["content"] for _, messages, _ in fake.requests)
    assert "Earlier threads" not in first
    assert "- Login (not merged): Made the login page" in second and "no task" in second


# Commands

def test_the_main_chat_always_knows_whether_threads_can_run_commands(setup):  # noqa: F811
    _, project, _ = setup
    on = context.system_prompt({**project, "commands_on": 1}, "main", can_run=True)
    off = context.system_prompt({**project, "commands_on": 0}, "main")
    away = context.system_prompt({**project, "commands_on": 1}, "main")
    assert "a thread can: tests" in on and "Threads cannot run" not in on
    assert "switched commands off" in off and "not ready on this computer" in away


async def test_the_tool_that_starts_a_thread_says_that_it_can_test(setup, monkeypatch):  # noqa: F811
    runner, project, fake = setup
    told = []
    first = runner._stream

    def stream(url, model, messages, **kwargs):
        told.append(json.dumps([tool for tool in kwargs["tools"] if tool["function"]["name"] == "start_thread"]))
        return first(url, model, messages, **kwargs)
    runner._stream = stream
    fake.script["main"] = [[{"delta": "a"}], [{"delta": "b"}]]
    for can_run in (False, True):
        async def available(_, answer=can_run):
            return answer
        monkeypatch.setattr(runner.commands, "available", available)
        runner.send(runner.store.main_chat(project["id"])["id"], "Hi")
        await settle(runner)
    assert ["can run commands and tests" in text for text in told] == [False, True]
