"""Projects: commands of threads. The closed off box, the rules, and waiting for the user."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

if sys.platform != "linux":
    pytest.skip("Commands of threads run on Linux only", allow_module_level=True)

from src.project_threads import box_server, commands, models
from src.project_threads.commands import Boxes, Output, clean_rules, is_known, is_refused, suggest
from src.project_threads.git_ops import Git, GitError, remove_folder
from src.project_threads.pulls import Busy
from src.project_threads.runner import Runner
from src.project_threads.store import ALWAYS, NEVER, Store
from src.project_threads.tools import FileTools, ToolError
from tests import short_folder
from tests.test_project_threads import FakeModel, call, git, repo, settle  # noqa: F401

needs_box = pytest.mark.skipif(box_server.landlock_version() < 3, reason="needs Landlock in the kernel")


# Rules

@pytest.mark.parametrize("command", [
    "npm test", "npm test -- meter", "pytest tests/test_a.py -q", "cd web && npm test", "npm test 2>&1 | tail -20",
    "python -m pytest -k 'a and b'", "ls -la", "git status; git diff"])
def test_commands_that_run_without_a_question(command):
    assert is_known(command, list(ALWAYS))


@pytest.mark.parametrize("command", [
    "npm run lint", "npm tests", "npm test && rm -rf x", "npm test; curl x", "npm test $(curl x)", "npm test `id`",
    "npm test\nid", "npm test & id", "npm test > out.txt", "npm test || python x.py", "FOO=1 npm test", "npm test <(id)",
    "(npm test)", "npm test |& id", "npm test 'x", "", "npm", "bash -c 'npm test'", "npm test &&"])
def test_everything_else_asks(command):
    assert not is_known(command, list(ALWAYS))


@pytest.mark.parametrize("command,rule", [
    ("git push", "git push"), ("git  push origin x", "git push"), ("ls && sudo id", "sudo"), ("bash -c 'git push'", "git push"),
    ("echo $(sudo id)", "sudo"), ("git status", ""), ("cat pseudo.txt", ""), ("git pushy", "")])
def test_refused_commands(command, rule):
    assert is_refused(command, list(NEVER)) == rule


@pytest.mark.parametrize("command,rules", [
    ("npm run lint -- --fix", ["npm run lint"]), ("npm test && npm run build", ["npm run build"]),
    ("python -m ruff check .", ["python -m ruff"]), ("python tools/check.py a", ["python tools/check.py a"]),
    ("make all", ["make all"]), ("echo $HOME", []), ("python -c 'print(1)'", ["python -c print(1)"]),
    ("python -c 'print( 1)'", [])])
def test_always_allow_proposes_a_rule(command, rules):
    assert suggest(command, list(ALWAYS)) == rules


@pytest.mark.parametrize("box,known,has_keys,asks", [
    ("offline", False, False, ["ask"]), ("offline", True, False, []), ("offline", False, True, ["ask"]),
    # Until the user marks the thread or the project. What changes then: tests/test_project_home_yes.py
    ("home", False, False, ["ask", "approve"]), ("home", True, True, ["ask", "approve"]), ("home", False, True, ["ask", "approve"]),
    ("online", False, False, ["ask", "approve"]), ("online", True, False, ["ask", "approve"]),
    ("online", True, True, ["ask", "approve", "full"])])
def test_what_each_mode_asks(box, known, has_keys, asks):
    assert [mode for mode in commands.MODES if commands.needs_yes(mode, box, known, has_keys)] == asks


def test_wider_changes_are_for_the_user():
    project = {"commands_on": 1, "commands_ask": 0, "commands_home": 0, "commands_home_always": 0,
               "commands_always": '["npm test", "pytest"]', "commands_never": '["sudo"]'}
    assert commands.mode_of(project) == "approve" and commands.mode_of({"commands_ask": 7}) == "ask"
    for change in ({"mode": "full"}, {"home": True}, {"home_always": True}, {"always": ["npm test", "make"]}, {"never": []},
                   {"mode": "ask", "never": ["git push"]}):
        assert commands.is_wider(project, change), change
    for change in ({}, {"on": True}, {"on": False}, {"mode": "ask"}, {"mode": "approve"}, {"home": False}, {"home_always": False},
                   {"always": ["npm  test"]}, {"never": ["sudo", "git push"]}):
        assert not commands.is_wider(project, change), change
    assert commands.is_wider({**project, "commands_on": 0}, {"on": True})


def test_rules_are_checked():
    assert clean_rules(["  npm   test ", "", "npm test"]) == ["npm test"]
    for bad in ("npm test && id", "echo 'a b'", "echo $HOME", "x" * 201):
        with pytest.raises(ValueError):
            clean_rules([bad])


def test_output_keeps_start_and_end():
    output = Output()
    output.add("first line\n10%\r50%\r100%\r\n\x1b[31mred\x1b[0m\n")
    for number in range(20_000):
        output.add(f"line {number}\n")
    text = output.text()
    assert text.startswith("first line\n100%\nred\nline 0") and text.endswith("line 19999")
    assert "characters left out" in text and len(text) < 15_000


# The box

@pytest.fixture
def places():
    """A short path, because the address of a socket has room for about 100 characters."""
    folder = short_folder.make()
    yield folder
    remove_folder(folder)


@pytest.fixture
def box(places):
    started = []
    os.makedirs(f"{places}/threads", exist_ok=True)

    def start(name="offline", short="/none"):
        os.makedirs(f"{places}/run/{name}", exist_ok=True)
        process = subprocess.Popen([sys.executable, "-I", box_server.__file__, f"{places}/threads", f"{places}/run/{name}", "", short],
                                   stdout=subprocess.PIPE, text=True, cwd="/")
        assert process.stdout.readline() == "Ready for commands\n"
        started.append(process)
        return process

    start()
    start("online")
    yield start
    for process in started:
        process.kill()
        process.wait()
        process.stdout.close()


def copy(places, name):
    folder = f"{places}/threads/p1/{name}/repo"
    os.makedirs(folder)
    return folder


async def run(places, command, folder="p1/c1", box="offline", seconds=20, keys=None):
    output = Output()
    code, why = await Boxes(places).run(folder, command, box, seconds, output.add, keys)
    return code, why, output.text()


@needs_box
async def test_command_runs_in_its_copy(box, places):
    copy(places, "c1")
    assert await Boxes(places).ready()
    assert await run(places, "echo hi > a.txt; cat a.txt; echo oops >&2; exit 3") == (3, "", "hi\noops")
    assert await run(places, "pwd; echo $HOME") == (0, "", f"{places}/threads/p1/c1/repo\n{places}/threads/p1/c1/home")
    code, _, text = await run(places, "env")
    assert code == 0 and not any(name in text for name in ("API_KEY", "ODYSSEUS", "PYTEST"))
    assert (await run(places, "kill -9 $$"))[0] == 137


@needs_box
async def test_command_cannot_leave_its_copy(box, places):
    copy(places, "c1")
    other = copy(places, "c2")
    open(f"{other}/own.txt", "w").write("other thread")
    open(f"{places}/projects.db", "w").write("secret")
    os.symlink(f"{places}/projects.db", f"{places}/threads/p1/c1/repo/link")
    parent = f"{places}/threads/p1/c1"
    for command in (
            f"cat {places}/projects.db", "cat link", f"cat {other}/own.txt", f"echo x > {other}/own.txt", f"rm {other}/own.txt",
            f"ls {places}/threads", f"mv {parent}/repo {parent}/gone", f"ln -s {places} {parent}/new", f"rm -d {parent}/repo",
            f"cat {places}/run/offline/key", f"rm {places}/run/offline/box.sock", f"mv {other}/own.txt own.txt",
            f"ln {other}/own.txt own.txt", f"truncate -s 0 {other}/own.txt", "head -c 1 /proc/$PPID/mem", "readlink /proc/$PPID/cwd",
            "cat ~root/.bashrc", f"touch {os.path.dirname(box_server.__file__)}/x.py"):
        code, _, text = await run(places, command)
        assert code != 0, f"{command}: {text}"
        assert "secret" not in text and "other thread" not in text
    assert open(f"{other}/own.txt").read() == "other thread"
    assert os.path.isdir(f"{parent}/repo") and os.listdir(f"{places}/threads/p1") != []


_SOCKET = "import os, socket; socket.socket(socket.AF_UNIX).bind(os.path.join(os.environ['TMPDIR'], 'x' * 40))"


@needs_box
async def test_sockets_fit_in_the_temporary_folder(box, places):
    """In the container the path of a copy is about 100 characters, and the address of a socket cannot be longer than 107."""
    name = f"{'a' * 32}/{'b' * 32}"
    os.makedirs(f"{places}/threads/{name}/repo")
    short = short_folder.make("t")
    try:
        box("short", short)
        code, _, text = await run(places, f'python3 -c "{_SOCKET}"', folder=name)
        assert code and "path too long" in text
        assert (await run(places, f'python3 -c "{_SOCKET}"', folder=name, box="short"))[0] == 0
    finally:
        remove_folder(short)


@needs_box
async def test_temporary_folder_belongs_to_one_command(box, places):
    copy(places, "c1")
    short = short_folder.make("t")
    try:
        box("short", short)
        os.makedirs(f"{short}/tmp/other", 0o700)
        open(f"{short}/tmp/other/a.txt", "w").write("other thread")
        script = "printf '#!/bin/sh\\necho started\\n' > $TMPDIR/x && chmod +x $TMPDIR/x && $TMPDIR/x"
        assert await run(places, script, box="short") == (0, "", "started")
        for command in (f"ls {short}", f"ls {short}/tmp", f"cat {short}/tmp/other/a.txt", f"touch {short}/tmp/x"):
            code, _, text = await run(places, command, box="short")
            assert code and "other thread" not in text, command
        # Whatever a command leaves there goes away, and nothing outside it.
        assert (await run(places, f"mkdir -p $TMPDIR/a/b; ln -s {short}/tmp/other $TMPDIR/link; chmod 0 $TMPDIR/a $TMPDIR",
                          box="short"))[0] == 0
        assert os.listdir(f"{short}/tmp") == ["other"] and os.listdir(f"{short}/tmp/other") == ["a.txt"]
        os.utime(f"{short}/tmp/other", (0, 0))  # left behind by a container that was stopped
        await run(places, "true", box="short")
        assert os.listdir(f"{short}/tmp") == []
    finally:
        remove_folder(short)


@needs_box
async def test_command_cannot_ask_the_other_box_for_internet(box, places):
    """It can reach the socket, but not the key."""
    copy(places, "c1")
    script = ("import socket,json; s=socket.socket(socket.AF_UNIX); s.connect('%s/run/online/box.sock'); "
              "s.sendall(json.dumps({'key':'','folder':'p1/c1','command':'id','seconds':5}).encode()+b'\\n'); "
              "print(s.recv(999).decode())") % places
    assert "wrong key" in (await run(places, f'python3 -c "{script}"'))[2]


@needs_box
@pytest.mark.parametrize("leave", ["sleep 300 & echo started", "setsid nohup sleep 300 >/dev/null 2>&1 & echo started",
                                   "(setsid sh -c 'setsid sleep 300 & sleep 300' &) ; sleep 0.3; echo started",
                                   "setsid sleep 300 & sleep 0.3; echo started; kill -9 $PPID"])
async def test_nothing_stays_behind(box, places, leave):
    copy(places, "c1")
    started = time.monotonic()
    _, _, text = await run(places, leave.replace("300", "31415"))
    assert "started" in text and time.monotonic() - started < 8
    assert subprocess.run(["pgrep", "-f", "sleep 31415"], capture_output=True).returncode == 1


@needs_box
async def test_time_limit_and_stop(box, places):
    folder = copy(places, "c1")
    code, why, text = await run(places, "echo busy; trap '' TERM; sleep 60", seconds=1)
    assert (code, why, text) == (None, "time", "busy")
    task = asyncio.create_task(run(places, "touch begun; sleep 2; touch late"))
    while not os.path.exists(f"{folder}/begun"):
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(2.5)
    assert not os.path.exists(f"{folder}/late")
    assert (await run(places, "yes"))[1] == "output"


@needs_box
async def test_strange_requests(box, places):
    copy(places, "c1")
    os.makedirs(f"{places}/threads/p1/c3")
    os.symlink("/etc", f"{places}/threads/p1/c3/repo")
    for folder in ("../x", "p1/none", "p1/c3", "p1", "/etc/ssl", "p1/c1/repo"):
        with pytest.raises(ToolError):
            await run(places, "id", folder=folder)
    os.remove(f"{places}/run/offline/box.sock")
    assert not await Boxes(places).ready()
    with pytest.raises(ToolError, match="cannot run on this computer"):
        await run(places, "id")


# Git data of a copy

@pytest.fixture
def clone(places, repo):  # noqa: F811
    store = Git(places)
    target = f"{places}/threads/p1/c1/repo"
    start = store.clone_for_thread(str(repo), "custom", target, "work")
    return store, target, start


def test_git_settings_in_the_copy_start_nothing(clone, repo, places):  # noqa: F811
    """Everything a command could leave behind in its copy, to run a program inside Odysseus."""
    ours, target, start = clone
    ours.show_git(target, start)
    mark, trap = f"{places}/ran", f"touch {places}/ran; cat"
    settings = {"core.fsmonitor": trap, "filter.x.clean": trap, "filter.x.smudge": trap, "filter.x.process": trap,
                "diff.external": trap, "diff.x.textconv": trap, "merge.x.driver": trap, "core.pager": trap,
                "core.sshCommand": trap, "core.worktree": places}
    for folder in (target, f"{target}/inner"):
        os.makedirs(folder, exist_ok=True)
        if not os.path.isdir(f"{folder}/.git"):
            git(folder, "init", "-q")
            git(folder, "commit", "-q", "--allow-empty", "-m", "x")
        for name in ("pre-commit", "post-checkout", "post-commit", "reference-transaction"):
            os.makedirs(f"{folder}/.git/hooks", exist_ok=True)
            with open(f"{folder}/.git/hooks/{name}", "w") as handle:
                handle.write(f"#!/bin/sh\n{trap}\n")
            os.chmod(f"{folder}/.git/hooks/{name}", 0o755)
        with open(f"{folder}/.gitattributes", "w") as handle:
            handle.write("* filter=x diff=x merge=x\n")
        with open(f"{folder}/new.txt", "w") as handle:
            handle.write("new\n")
        for key, value in settings.items():
            git(folder, "config", key, value)
    git(target, "config", "--unset", "core.worktree")
    files = FileTools(target, ours, writable=True)
    for turn in range(3):
        with open(f"{target}/inner/new.txt", "w") as handle:
            handle.write(f"new {turn}\n")
        files.call("write_file", {"path": f"a{turn}.txt", "content": "x\n"})
        assert ours.commit_all(target, "work")
        files.call("list_files", {"recursive": True})
        files.call("search_files", {"text": "new"})
        ours.changes(target, start)
    (repo / "app.py").write_text("one\ntwo\n3\n")
    git(repo, "commit", "-qam", "newer")
    newer = ours.fetch_commit(target, str(repo), {}, "custom")
    ours.add_base(target, "work", newer, "merge")
    ours.start_conflict(target, newer, "again")
    ours.show_git(target, newer)
    assert not os.path.exists(mark)
    names = [item["path"] for item in ours.changes(target, start)["files"]]
    assert {"a0.txt", "a1.txt", "a2.txt", "new.txt"} <= set(names) and "inner" not in names


def test_known_submodule_starts_nothing(places, repo):  # noqa: F811
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{head},sub")
    git(repo, "commit", "-qm", "with a submodule")
    ours, target = Git(places), f"{places}/threads/p1/c1/repo"
    start = ours.clone_for_thread(str(repo), "custom", target, "work")
    os.makedirs(f"{target}/sub", exist_ok=True)
    git(f"{target}/sub", "init", "-q")
    for name in (".gitattributes", "b.txt"):
        with open(f"{target}/sub/{name}", "w") as handle:
            handle.write("* filter=x\n")
    git(f"{target}/sub", "add", ".")
    git(f"{target}/sub", "commit", "-qm", "x")
    git(f"{target}/sub", "config", "filter.x.clean", f"touch {places}/ran; cat")
    time.sleep(0.01)
    with open(f"{target}/sub/b.txt", "w") as handle:
        handle.write("* filter=y\n")
    with open(f"{target}/a.txt", "w") as handle:
        handle.write("a\n")
    assert ours.commit_all(target, "work")
    ours.start_conflict(target, start, "again")
    assert not os.path.exists(f"{places}/ran")
    assert [item["path"] for item in ours.changes(target, start)["files"]] == ["a.txt"]


def test_copy_from_before_is_taken_over(clone, places):
    ours, target, start = clone
    os.rename(f"{places}/gits/c1", f"{target}/.git")
    assert ours.head(target) == start
    assert not os.path.exists(f"{target}/.git") and os.path.isdir(f"{places}/gits/c1")


def test_folder_without_rights_is_removed(places):
    os.makedirs(f"{places}/a/b/c")
    os.makedirs(f"{places}/outside")
    os.chmod(f"{places}/outside", 0o755)
    os.symlink(f"{places}/outside", f"{places}/a/b/link")
    os.chmod(f"{places}/a/b", 0o500)
    remove_folder(f"{places}/a")
    assert not os.path.exists(f"{places}/a")
    assert os.stat(f"{places}/outside").st_mode & 0o777 == 0o755


# A whole thread

@pytest.fixture
def thread(places, repo, monkeypatch, box):  # noqa: F811
    monkeypatch.setattr(models, "known_secrets", lambda: ())
    store, fake = Store(places), FakeModel()
    runner = Runner(store, Git(places), stream=fake, context_window=lambda target: 32_000,
                    resolve_model=lambda owner, endpoint, model: models.ModelTarget("http://local", "m", {}))
    runner.done_check.works_alone = False  # tests/test_project_done_check.py looks at the list
    return runner, store.create_project("me", "Test", str(repo), "custom"), fake


def results(runner, chat):
    return [message["content"] for message in runner.store.list_messages(chat["id"]) if message["role"] == "tool"]


@needs_box
async def test_a_failure_shows_behind_a_pipe(thread, places):
    runner, project, _ = thread
    chat = runner.store.create_thread(project["id"], "Pipes", "", "")
    os.makedirs(f"{runner.store.folder}/threads/{project['id']}/{chat['id']}/repo")
    runner.live[chat["id"]] = {}
    for command, state, ok in (
            ("sh -c 'echo 1 failed; exit 1' | tail -5", "failed, exit code 1", False), ("echo a | cat | tail -1", "passed", True),
            ("cat /usr/lib/*/libc.so.6 | head -c 1 | wc -c", "passed", True),
            ("python3 -c 'import signal, os; signal.signal(13, signal.SIG_DFL); [os.write(1, bytes(99999)) for _ in range(99)]' | head -c 1 | wc -c",
             "ended early", False)):
        text, passed = await runner.commands._run(chat, command, "offline", 1)
        assert text.startswith(f"[{state}") and passed is ok, (command, text)
    for command, names in (("nosuchtool .; echo x", "nosuchtool"), ("python3 -m nosuchmodule", "nosuchmodule")):
        text, _ = await runner.commands._run(chat, command, "offline", 1)
        assert f"[Odysseus: not installed here: {names}." in text, text
    assert "not installed" not in (await runner.commands._run(chat, "ls nosuchfile", "offline", 1))[0]


@needs_box
async def test_thread_runs_its_tests(thread):
    runner, project, fake = thread
    runner.store.update_project(project["id"], commands_always=json.dumps(["bash check.sh"]))
    fake.script["thread"] = [
        [call("write_file", path="check.sh", content="grep -q four app.py && git diff --stat\n")],
        [call("run_command", command="bash check.sh")],
        [call("edit_file", path="app.py", old_text="three", new_text="four")],
        [call("run_command", command="bash check.sh")],
        [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Check", "do it")
    await settle(runner)
    assert runner.store.get_chat(chat["id"])["status"] == "done"
    answers = results(runner, chat)
    assert answers[1].startswith("[failed, exit code 1, ") and answers[3].startswith("[passed, ")
    assert "app.py" in answers[3]
    kind, messages, names = fake.requests[0]
    assert "run_command" in names and "You can run commands" in messages[0]["content"]
    assert [item["path"] for item in (await runner.changes(runner.store.get_chat(chat["id"])))["files"]] == ["app.py", "check.sh"]


@needs_box
async def test_thread_waits_for_the_user(thread):
    runner, project, fake = thread
    both = [{"type": "tool_calls", "calls": [
        {"id": "a", "name": "run_command", "arguments": json.dumps({"command": "touch one.txt"})},
        {"id": "b", "name": "run_command", "arguments": json.dumps({"command": "touch two.txt", "internet": True})}]}]
    fake.script["thread"] = [both, [call("run_command", command="touch three.txt")], [{"delta": "Done"}]]
    chat_id = runner.start_thread(project, "Ask", "do it")["id"]
    await settle(runner)
    chat = runner.store.get_chat(chat_id)
    asked = runner.commands.asked(chat)
    assert chat["status"] == "waiting" and asked["command"] == "touch one.txt" and asked["always"] == ["touch one.txt"]
    assert runner.store.list_projects("me")[0]["ready"] == 1
    with pytest.raises(Busy):
        await runner.merge(project, chat_id, chat["head_commit"])

    # A restart in between changes nothing.
    runner.recover()
    assert runner.store.get_chat(chat_id)["status"] == "waiting"
    runner.commands.answer(project, chat_id, asked["id"], "always")
    with pytest.raises(GitError):
        runner.commands.answer(project, chat_id, asked["id"], "once")
    await settle(runner)
    assert "touch one.txt" in json.loads(runner.store.get_project(project["id"])["commands_always"])

    second = runner.commands.asked(runner.store.get_chat(chat_id))
    assert second["internet"] and second["always"] == []
    with pytest.raises(GitError):
        runner.commands.answer(project, chat_id, second["id"], "always")
    runner.commands.answer(project, chat_id, second["id"], "once")
    await settle(runner)

    third = runner.commands.asked(runner.store.get_chat(chat_id))
    assert third["command"] == "touch three.txt" and len(fake.requests) == 2
    runner.commands.answer(project, chat_id, third["id"], "no")
    await settle(runner)
    chat = runner.store.get_chat(chat_id)
    assert chat["status"] == "done" and not chat["asked"]
    assert "does not want this command" in results(runner, chat)[-1]
    assert [item["path"] for item in (await runner.changes(chat))["files"]] == ["one.txt", "two.txt"]


@needs_box
async def test_message_or_stop_instead_of_an_answer(thread):
    runner, project, fake = thread
    ask = [call("run_command", command="touch x.txt")]
    fake.script["thread"] = [ask, [{"delta": "Fine"}], ask]
    chat_id = runner.start_thread(project, "Ask", "do it")["id"]
    await settle(runner)
    runner.send(chat_id, "Do it without that")
    await settle(runner)
    assert runner.store.get_chat(chat_id)["status"] == "done"
    assert [message["role"] for message in fake.requests[-1][1]][-3:] == ["assistant", "tool", "user"]
    assert "[not run." in results(runner, {"id": chat_id})[-1]
    runner.send(chat_id, "again")
    await settle(runner)
    assert runner.store.get_chat(chat_id)["status"] == "waiting"
    await runner.stop(chat_id)
    chat = runner.store.get_chat(chat_id)
    assert chat["status"] == "stopped" and not chat["asked"]


@needs_box
async def test_command_and_question_in_one_answer(thread):
    runner, project, fake = thread
    options = [{"label": "Yes"}, {"label": "No"}]
    fake.script["thread"] = [[{"type": "tool_calls", "calls": [
        {"id": "a", "name": "run_command", "arguments": json.dumps({"command": "touch one.txt"})},
        {"id": "b", "name": "ask_user", "arguments": json.dumps({"question": "Go on?", "options": options})},
        {"id": "c", "name": "run_command", "arguments": json.dumps({"command": "touch two.txt"})}]}], [{"delta": "Done"}]]
    chat_id = runner.start_thread(project, "Both", "do it")["id"]
    await settle(runner)
    chat = runner.store.get_chat(chat_id)
    assert chat["status"] == "waiting" and runner.question(chat_id) is None
    runner.commands.answer(project, chat_id, runner.commands.asked(chat)["id"], "once")
    await settle(runner)
    chat, question = runner.store.get_chat(chat_id), runner.question(chat_id)
    assert chat["status"] == "asking" and question["question"] == "Go on?"
    assert [item["path"] for item in (await runner.changes(chat))["files"]] == ["one.txt"]
    runner.answer(chat_id, question["message_id"], 0)
    await settle(runner)
    assert runner.store.get_chat(chat_id)["status"] == "done" and len(fake.requests) == 2


@needs_box
async def test_settings_of_the_project_count(thread):
    runner, project, fake = thread
    runner.store.update_project(project["id"], commands_ask=0)
    fake.script["thread"] = [
        [call("run_command", command="touch free.txt")], [call("run_command", command="git push origin x")],
        [call("run_command", command="touch net.txt", internet=True)]]
    chat_id = runner.start_thread(project, "Free", "do it")["id"]
    await settle(runner)
    answers = results(runner, {"id": chat_id})
    assert answers[0].startswith("[passed") and "never allows git push" in answers[1]
    assert runner.store.get_chat(chat_id)["status"] == "waiting"

    runner.store.update_project(project["id"], commands_on=0)
    fake.script["thread"] = [[{"delta": "No commands"}]]
    runner.send(chat_id, "go on")
    await settle(runner)
    kind, messages, names = fake.requests[-1]
    assert "run_command" not in names and "cannot run commands" in messages[0]["content"]


async def test_without_a_box_there_is_no_tool(places, repo, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "known_secrets", lambda: ())
    store, fake = Store(places), FakeModel()
    runner = Runner(store, Git(places), stream=fake, context_window=lambda target: 32_000,
                    resolve_model=lambda owner, endpoint, model: models.ModelTarget("http://local", "m", {}))
    runner.done_check.works_alone = False  # tests/test_project_done_check.py looks at the list
    project = store.create_project("me", "Test", str(repo), "custom")
    fake.script["thread"] = [[{"delta": "Done"}]]
    chat = runner.start_thread(project, "None", "do it")
    await settle(runner)
    assert "run_command" not in fake.requests[0][2]
    await runner.remove_clone(chat)
    assert os.listdir(f"{places}/gits") == [] and not os.path.exists(f"{places}/threads/{project['id']}/{chat['id']}")


# API

@pytest.fixture
def client(thread, monkeypatch):
    import routes.project_thread_routes as routes
    who = {"name": "me"}
    monkeypatch.setattr(routes, "require_user", lambda request: who["name"])
    monkeypatch.setattr(routes, "owner_is_admin_or_single_user", lambda owner: True)
    app = FastAPI()
    app.include_router(routes.setup_project_thread_routes(runner=thread[0]))
    with TestClient(app, base_url="http://test/") as api:
        yield api, who, f"/api/project-threads/projects/{thread[1]['id']}"


def until(ready):
    end = time.monotonic() + 20
    while not (value := ready()):
        assert time.monotonic() < end
        time.sleep(0.05)
    return value


@needs_box
def test_api_question_and_answer(client, thread):
    api, who, project = client
    thread[2].script["thread"] = [[call("run_command", command="touch one.txt")], [{"delta": "Done"}]]
    chat_id = api.post(f"{project}/threads", json={"title": "Ask", "task": "do it"}).json()["id"]
    state = lambda: next(chat for chat in api.get(project).json()["chats"] if chat["id"] == chat_id)  # noqa: E731
    asked = until(lambda: state()["asked"])
    assert (asked["command"], asked["internet"], asked["always"]) == ("touch one.txt", False, ["touch one.txt"])

    answer = f"/api/project-threads/chats/{chat_id}/command"
    assert api.post(answer, json={"id": asked["id"], "answer": "yes"}).status_code == 422
    assert api.post(answer, json={"id": "other", "answer": "once"}).status_code == 409
    who["name"] = "other"
    assert api.post(answer, json={"id": asked["id"], "answer": "once"}).status_code == 404
    who["name"] = "me"
    assert state()["status"] == "waiting"
    assert api.post(answer, json={"id": asked["id"], "answer": "once"}).status_code == 200
    until(lambda: state()["status"] == "done")
    assert state()["asked"] is None
    assert api.post(answer, json={"id": asked["id"], "answer": "once"}).status_code == 409


@needs_box
async def test_full_access_asks_nothing_but_never_still_counts(thread):
    runner, project, fake = thread
    runner.store.update_project(project["id"], commands_ask=commands.MODE_NUMBERS["full"])
    fake.script["thread"] = [
        [call("run_command", command="touch net.txt", internet=True)], [call("run_command", command="sudo id", internet=True)],
        [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Full", "do it")
    await settle(runner)
    answers = results(runner, chat)
    assert answers[0].startswith("[passed") and "never allows sudo" in answers[1]

    # A key in the project: a command with internet asks again.
    runner.commands.home.save_key(project["id"], "SOME_KEY", "abcdef0123456789")
    fake.script["thread"] = [[call("run_command", command="touch net2.txt", internet=True)]]
    second = runner.start_thread(project, "Key", "do it")
    await settle(runner)
    assert runner.store.get_chat(second["id"])["status"] == "waiting"


@needs_box
def test_wider_mode_answers_the_open_question(client, thread):
    api, _, project = client
    thread[2].script["thread"] = [[call("run_command", command="touch one.txt")],
                                  [call("run_command", command="touch two.txt", internet=True)], [{"delta": "Done"}]]
    chat_id = api.post(f"{project}/threads", json={"title": "Ask", "task": "do it"}).json()["id"]
    state = lambda: next(chat for chat in api.get(project).json()["chats"] if chat["id"] == chat_id)  # noqa: E731
    until(lambda: state()["asked"])
    # A command without network runs by itself now, one with internet still asks.
    api.patch(f"{project}/commands", json={"mode": "approve"})
    until(lambda: (state()["asked"] or {}).get("internet"))
    api.patch(f"{project}/commands", json={"mode": "approve"})
    assert state()["status"] == "waiting"
    api.patch(f"{project}/commands", json={"mode": "full"})
    until(lambda: state()["status"] == "done")


@needs_box
def test_api_rules(client):
    api, who, project = client
    assert api.get(f"{project}/commands").json() == {"ready": True, "internet_ready": True, "home_ready": False}
    rules = api.get(project).json()["project"]["commands"]
    assert rules == {"on": True, "mode": "ask", "always": list(ALWAYS), "never": list(NEVER),
                     "home": False, "home_always": False, "addresses": [], "keys": []}
    changed = api.patch(f"{project}/commands", json={"mode": "approve", "always": ["make  check", "make check"]}).json()["commands"]
    assert changed == {**rules, "mode": "approve", "always": ["make check"]}
    assert api.patch(f"{project}/commands", json={"always": ["npm test && id"]}).status_code == 400
    assert api.patch(f"{project}/commands", json={"mode": "everything"}).status_code == 422
    who["name"] = "other"
    assert api.get(f"{project}/commands").status_code == 404
    assert api.patch(f"{project}/commands", json={"mode": "full"}).status_code == 404


def test_output_full_text_keeps_middle_and_caps_memory():
    short = Output()
    short.add("hello\n")
    assert not short.was_cut and short.full_text() == "hello"

    output = Output()
    output.add("head\n10%\r50%\r100%\r\n\x1b[32mgreen\x1b[0m\n")
    for number in range(1_500):
        output.add(f"middle-{number:04d}\n")
    output.add("tail-end\n")
    assert output.was_cut
    full = output.full_text()
    assert full.startswith("head\n100%\ngreen\nmiddle-0000")
    assert "middle-0750" in full and full.endswith("tail-end")
    assert "\x1b" not in full and "50%" not in full

    huge = Output()
    huge.add("a" * 1_200_000)
    assert len(huge.full_text()) == commands._MAX_FULL_CHARS


@pytest.fixture
def fake_commands(places, repo, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "known_secrets", lambda: ())
    store, fake = Store(places), FakeModel()
    runner = Runner(store, Git(places), stream=fake, context_window=lambda target: 32_000,
                    resolve_model=lambda owner, endpoint, model: models.ModelTarget("http://local", "m", {}))
    project = store.create_project("me", "Test", str(repo), "custom")
    chat = store.create_thread(project["id"], "Logs", "", "")
    runner.live[chat["id"]] = {}
    return runner, project, chat


async def test_command_logs_save_redact_rotate_and_remove(fake_commands):
    runner, project, chat = fake_commands
    cmds = runner.commands
    assert cmds.read_output(chat, {}) == "No command logs have been saved in this thread yet."

    runner.store.known_secrets = ("sk-known-secret-123456",)
    runner.commands.home.save_key(project["id"], "MY_TOKEN", "topsecret-value-9876")
    runner.store.update_chat(chat["id"], home_since=time.time())

    middle_lines = "\n".join(f"line {i:04d}" for i in range(1_500))
    long_output = (
        "start\n"
        f"{middle_lines}\n"
        "token: topsecret-value-9876 and b64 "
        f"{__import__('base64').b64encode(b'topsecret-value-9876').decode()}\n"
        "model key sk-known-secret-123456\n"
        "PASSWORD = 'inline-pass-value'\n"
        "end-line\n"
    )

    scripted = [long_output, long_output]

    async def fake_run(folder, command, box, seconds, on_text, keys=None):
        text = scripted.pop(0)
        on_text(text)
        return 1, ""

    cmds.boxes.run = fake_run

    # A temp-copy run (place != "") does not create a command log.
    temp_out, code = await cmds._run_in(chat, "pytest", "offline", 1, place="p1/temp")
    assert code == 1 and "saved as command log" not in temp_out
    assert cmds._list_logs(chat["id"]) == []

    # A thread run with truncated middle saves log 1, redacts secrets, and appends hint.
    out, code = await cmds._run_in(chat, "pytest --secret=sk-known-secret-123456", "home", 1)
    assert code == 1
    assert "[Odysseus: full output (" in out
    assert "saved as command log 1. Use read_command_output with log=1 to search or read lines that were left out.]" in out

    log_dir = os.path.join(runner.store.folder, "command_logs", chat["id"])
    assert os.stat(log_dir).st_mode & 0o777 == 0o700
    saved = json.loads(open(os.path.join(log_dir, "1.json"), encoding="utf-8").read())
    assert saved["id"] == 1 and saved["cut"] is True and saved["state"] == "failed, exit code 1"
    assert saved["lines"] == len(saved["text"].splitlines())
    assert "topsecret-value-9876" not in saved["text"]
    assert "sk-known-secret-123456" not in saved["text"] and "sk-known-secret-123456" not in saved["command"]
    assert "inline-pass-value" not in saved["text"]
    assert "[MY_TOKEN]" in saved["text"] and "***" in saved["text"]

    # Up to 30 logs are retained; running 34 more keeps logs 6..35.
    for idx in range(2, 36):
        scripted.append(f"run {idx}\n")
        short_out, _ = await cmds._run_in(chat, f"echo {idx}", "offline", 1)
        assert "saved as command log" not in short_out
    kept_ids = [item_id for item_id, _ in cmds._list_logs(chat["id"])]
    assert kept_ids == list(range(6, 36))

    cmds.remove_logs(chat["id"])
    assert not os.path.exists(log_dir)


async def test_read_command_output_lists_searches_and_slices(fake_commands):
    runner, _, chat = fake_commands
    cmds = runner.commands
    assert commands.READ_COMMAND_OUTPUT["function"]["name"] == "read_command_output"

    first_lines = "\n".join(
        ["alpha", "beta", "gamma", "FAILED test_one: AssertionError", "detail 1", "detail 2", "detail 3", "detail 4"]
        + [f"filler {i}" for i in range(40)]
        + ["omega", "Another FAILED line", "tail a", "tail b", "tail c"]
    )
    outputs = [first_lines, "\n".join(f"item {i}" for i in range(1, 20))]

    async def fake_run(folder, command, box, seconds, on_text, keys=None):
        on_text(outputs.pop(0))
        return 0, ""

    cmds.boxes.run = fake_run
    await cmds._run_in(chat, "pytest -v", "offline", 1)
    await cmds._run_in(chat, "ls -la", "offline", 1)

    # Without arguments, lists saved logs.
    listing = cmds.read_output(chat, {})
    assert "Saved command logs (2):" in listing and "- log 1: pytest -v" in listing and "- log 2: ls -la" in listing

    # Search on log 1 gives 2 lines before and 3 lines after each match with --- between non-adjacent hunks.
    searched = cmds.read_output(chat, {"log": 1, "search": "failed"})
    assert "2: beta\n3: gamma\n4: FAILED test_one: AssertionError\n5: detail 1\n6: detail 2\n7: detail 3" in searched
    assert "---" in searched
    assert "49: omega\n50: Another FAILED line\n51: tail a\n52: tail b\n53: tail c" in searched
    assert "8: detail 4" not in searched

    # Omitting log with search or start_line inspects the latest log (log 2).
    latest_search = cmds.read_output(chat, {"search": "item 15"})
    assert "[Command log 2: ls -la" in latest_search and "15: item 15" in latest_search
    latest_slice = cmds.read_output(chat, {"start_line": 10, "line_count": 3})
    assert "[Command log 2: ls -la" in latest_slice
    assert "10: item 10\n11: item 11\n12: item 12" in latest_slice and "13: item 13" not in latest_slice

    # No matches message
    assert "No lines matched 'missing'." in cmds.read_output(chat, {"log": 2, "search": "missing"})

    # Large search/slice output is capped at 14,000 chars.
    outputs.append("\n".join(f"match-{i:04d} " + "x" * 120 for i in range(400)))
    await cmds._run_in(chat, "big", "offline", 1)
    big_search = cmds.read_output(chat, {"search": "match-"})
    big_slice = cmds.read_output(chat, {"start_line": 1, "line_count": 300})
    assert len(big_search) <= 14_000 and "cut off at 14000 characters" in big_search
    assert len(big_slice) <= 14_000 and "cut off at 14000 characters" in big_slice

    for bad in ({"log": 0}, {"log": True}, {"log": 999}, {"start_line": 0}, {"line_count": True}, {"search": 123}):
        with pytest.raises(ToolError):
            cmds.read_output(chat, bad)

