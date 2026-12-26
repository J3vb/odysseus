"""Projects: storage, confined file tools, git copies, merging and the run loop."""
import asyncio
import base64
import json
import os
import subprocess
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.project_threads import code_rules, context, library, memory, models, schedules
from src.project_threads.done_check import DoneCheck
from src.project_threads.git_ops import Git, GitError, MergeConflict
from src.project_threads.runner import Busy, Runner
from src.project_threads.store import RESOLVE_AFTER_S, Store, is_resolved, redact
from src.project_threads.tools import FileTools, ToolError


def git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "code"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "custom")
    (folder / "app.py").write_text("one\ntwo\nthree\n")
    git(folder, "add", ".")
    git(folder, "commit", "-qm", "start")
    return folder


def call(name, /, **arguments):
    return {"type": "tool_calls", "calls": [{"id": f"c{time.monotonic_ns()}", "name": name,
                                             "arguments": json.dumps(arguments)}]}


class FakeModel:
    """Answers per chat with a list of events per model call. A callable step gets the messages."""

    def __init__(self):
        self.script = {"main": [], "thread": []}
        self.requests = []
        self.busy = 0
        self.max_busy = 0
        self.gate = None

    async def __call__(self, url, model, messages, **kwargs):
        names = {tool["function"]["name"] for tool in kwargs["tools"]}
        kind = "main" if "start_thread" in names else "thread"
        self.requests.append((kind, messages, names))
        self.busy += 1
        self.max_busy = max(self.max_busy, self.busy)
        try:
            if self.gate and kind == "thread":
                await self.gate.wait()
            step = self.script[kind].pop(0)
            for event in step(messages) if callable(step) else step:
                if "error" in event:
                    yield f"event: error\ndata: {json.dumps(event)}\n\n"
                else:
                    yield f"data: {json.dumps(event)}\n\n"
            yield "data: [DONE]\n\n"
        finally:
            self.busy -= 1


@pytest.fixture
def setup(tmp_path, repo, monkeypatch):
    monkeypatch.setattr(models, "known_secrets", lambda: ("key-from-the-settings",))

    async def always_there(url):
        return True

    monkeypatch.setattr(schedules, "model_answers", always_there)
    store, fake = Store(str(tmp_path / "data")), FakeModel()
    runner = Runner(store, Git(store.folder), stream=fake, context_window=lambda target: 32_000,
                    resolve_model=lambda owner, endpoint, model: models.ModelTarget("http://local", "m", {}))
    runner.done_check.works_alone = False  # tests/test_project_done_check.py looks at the list
    project = store.create_project("me", "Test", str(repo), "custom")
    return runner, project, fake


async def settle(runner):
    while runner._tasks:
        await asyncio.wait(list(runner._tasks.values()))
        await asyncio.sleep(0)


# Tools

@pytest.fixture
def tools(repo, tmp_path):
    return FileTools(str(repo), Git(str(tmp_path / "g")), writable=True)


@pytest.mark.parametrize("path", [
    "../outside.txt", "/etc/passwd", ".git/config", ".GIT/config", "sub/.git/hooks/x", "git~1/config",
    ".env", ".env.local", "sub/.env", ".ssh/id_rsa", "", ".", "a\0b"])
def test_tools_refuse_paths(tools, path):
    for name, extra in (("read_file", {}), ("write_file", {"content": "x"}), ("delete_file", {})):
        with pytest.raises(ToolError):
            tools.call(name, {"path": path, **extra})


def test_tools_do_not_follow_links_outside(tools, repo, tmp_path):
    (tmp_path / "secret.txt").write_text("secret")
    (repo / "link.txt").symlink_to(tmp_path / "secret.txt")
    (repo / "gitlink").symlink_to(repo / ".git")
    for path in ("link.txt", "gitlink/config"):
        with pytest.raises(ToolError):
            tools.call("read_file", {"path": path})


def test_env_files_stay_out_of_listing_and_search(tools, repo):
    (repo / ".env").write_text("KEY=findme\n")
    (repo / "b.py").write_text("FindMe\n")
    assert ".env" not in tools.call("list_files", {})
    assert ".env" not in tools.call("list_files", {"recursive": True})
    assert tools.call("search_files", {"text": "findme"}) == "b.py:1:FindMe"


def test_search_shows_file_names_first_and_spreads_the_hits(tools, repo):
    (repo / "a.txt").write_text("meter\n" * 300)
    (repo / "z").mkdir()
    (repo / "z" / "Laptop_Meter.py").write_text("print('meter')\n")
    result = tools.call("search_files", {"text": "meter"}).splitlines()
    assert result[0] == "[file name] z/Laptop_Meter.py"
    assert "z/Laptop_Meter.py:1:print('meter')" in result
    assert result[-1].startswith("[295 more lines")


def test_edit_needs_one_match_and_keeps_line_endings(tools, repo):
    (repo / "w.txt").write_bytes(b"a\r\nb\r\na\r\n")
    with pytest.raises(ToolError, match="2 times"):
        tools.call("edit_file", {"path": "w.txt", "old_text": "a", "new_text": "x"})
    tools.call("edit_file", {"path": "w.txt", "old_text": "a\nb", "new_text": "x\nb"})
    assert (repo / "w.txt").read_bytes() == b"x\r\nb\r\na\r\n"


@pytest.mark.parametrize("old_text", ["b", "b\r\na"])
def test_an_edit_with_windows_line_endings_does_not_double_them(tools, repo, old_text):
    (repo / "w.txt").write_bytes(b"b\r\na\r\n")
    tools.call("edit_file", {"path": "w.txt", "old_text": old_text, "new_text": old_text + "\r\nc"})
    assert (repo / "w.txt").read_bytes() == old_text.encode() + b"\r\nc" + b"b\r\na\r\n"[len(old_text):]


def _long_lines(count):
    return [f"line {number} " + "x" * 70 for number in range(1, count + 1)]


def test_a_short_part_is_read_as_asked(tools, repo):
    (repo / "a.txt").write_text("one\ntwo\nthree\n")
    assert tools.call("read_file", {"path": "a.txt"}) == "[a.txt, lines 1-3 of 3]\none\ntwo\nthree"
    assert tools.call("read_file", {"path": "a.txt", "start_line": 2, "line_count": 1}) == "[a.txt, lines 2-2 of 3]\ntwo"
    assert tools.call("read_file", {"path": "a.txt", "start_line": 9}) == "[a.txt has 3 lines]\n"


def test_a_long_part_stops_at_a_whole_line_and_says_where_it_goes_on(tools, repo):
    lines = _long_lines(900)
    (repo / "long.py").write_text("\n".join(lines) + "\n")
    got, first, answers = [], 1, 0
    while first <= len(lines):
        answer = tools.call("read_file", {"path": "long.py", "start_line": first})
        head, *body = answer.split("\n")
        is_full = body[-1].startswith("[This answer is full")
        last = first + len(body) - 1 - is_full
        # The first line names the lines that are really there, never the ones that were asked and left out.
        assert head == f"[long.py, lines {first}-{last} of 900]" and len(answer) <= 16_000 and "cut off" not in answer
        assert is_full == (last < min(900, first + 399))
        if is_full:
            assert body.pop() == f"[This answer is full and stops after line {last}. Go on with start_line={last + 1}.]"
        got, first, answers = got + body, last + 1, answers + 1
    assert got == lines and answers > 3


def test_a_line_that_is_too_long_is_shown_in_part(tools, repo):
    (repo / "min.js").write_text("a\n" + "b" * 40_000 + "\nc\n")
    assert tools.call("read_file", {"path": "min.js"}) == (
        "[min.js, lines 1-1 of 3]\na\n[This answer is full and stops after line 1. Go on with start_line=2.]")
    answer = tools.call("read_file", {"path": "min.js", "start_line": 2})
    head, shown, note = answer.split("\n")
    assert head == "[min.js, lines 2-2 of 3]" and shown == "b" * len(shown) and 15_000 < len(answer) <= 16_000
    assert note == (f"[Line 2 is too long for one answer: this is only the first {len(shown)} of its 40000 characters. "
                    "The next line is start_line=3.]")
    assert tools.call("read_file", {"path": "min.js", "start_line": 3}) == "[min.js, lines 3-3 of 3]\nc"


def test_a_long_project_file_is_read_in_whole_lines(tools, repo, tmp_path):
    store, lines = Store(str(tmp_path / "data")), _long_lines(500)
    project = store.create_project("me", "Test", str(repo), "custom")
    library.add(store, project["id"], "notes.md", "\n".join(lines).encode())
    answer = library.LibraryTools(store, project["id"], tools, can_copy=False).call("read_project_file", {"name": "notes.md"})
    head, *body, note = answer.split("\n")
    assert head == f"[notes.md, lines 1-{len(body)} of 500]" and body == lines[:len(body)] and len(answer) <= 16_000
    assert note == f"[This answer is full and stops after line {len(body)}. Go on with start_line={len(body) + 1}.]"


def test_the_checker_still_gets_every_line_of_a_long_file(tools, repo):
    lines = _long_lines(600)
    (repo / "long.py").write_text("\n".join(lines) + "\n")
    text = DoneCheck._files(tools, ["long.py"])
    assert [line for line in text.split("\n") if line.startswith("line ")] == lines
    assert "[long.py, lines 1-" in text and " of 600]" in text


def test_read_only_tools_have_no_write(repo, tmp_path):
    reader = FileTools(str(repo), Git(str(tmp_path / "g")), writable=False)
    with pytest.raises(ToolError, match="does not exist"):
        reader.call("write_file", {"path": "a", "content": "b"})


def test_shown_files_are_checked(tools, repo):
    (repo / "logo.png").write_bytes(b"\x89PNG")
    (repo / ".env").write_text("KEY=1")
    assert tools.load_shown("a/b/sketch.SVG", content="<svg/>") == ("sketch.SVG", "image", b"<svg/>")
    assert tools.load_shown("logo.png", path="logo.png") == ("logo.png", "image", b"\x89PNG")
    for arguments in ({"name": "x.js", "content": "1"}, {"name": "x.png", "content": "1"}, {"name": "x.svg"},
                      {"name": "x.svg", "content": "1", "path": "logo.png"}, {"name": "x.svg", "path": "logo.png"},
                      {"name": "x.html", "path": ".env"}, {"name": "x.png", "path": "../x.png"}):
        with pytest.raises(ValueError):
            tools.load_shown(**arguments)


def test_ignored_file_is_mentioned(tools, repo):
    (repo / ".gitignore").write_text("build/\n")
    assert "gitignore" in tools.call("write_file", {"path": "build/x.txt", "content": "x"})


# Store

def test_owner_separation_and_log_redaction(tmp_path):
    store = Store(str(tmp_path / "s"))
    project = store.create_project("me", "A", "/x", "main")
    assert store.get_project(project["id"], "other") is None
    assert store.list_projects("other") == []
    store.known_secrets = ("my-own-key-value",)
    store.log(project["id"], "c", "tool", arguments='{"password": "hunter22"} my-own-key-value',
              output="sk-abcdefghijklmnopqrstuv https://u:pw123456@host/x")
    saved = json.dumps(store.list_log(project["id"]))
    for secret in ("hunter22", "my-own-key-value", "sk-abc", "pw123456"):
        assert secret not in saved
    assert redact("tokens used: many") == "tokens used: many"
    assert redact("MY_API_KEY_OLD=abcdef123") == "MY_API_KEY_OLD=***"


def test_project_list_is_last_used_first_with_counts(tmp_path):
    store = Store(str(tmp_path / "data"))
    old, new, empty = (store.create_project("me", name, "/code", "main") for name in ("Old", "New", "Empty"))
    finished, untouched, busy = (store.create_thread(old["id"], title) for title in ("a", "b", "c"))
    store.update_chat(finished["id"], status="done", base_commit="1", head_commit="2")
    store.update_chat(untouched["id"], status="done", base_commit="1", head_commit="1")
    store.update_chat(busy["id"], status="running")
    main = next(chat for chat in store.list_chats(new["id"]) if chat["kind"] == "main")
    store.update_chat(main["id"], status="running")
    rows = store.list_projects("me")
    assert [(row["name"], row["active"], row["working"], row["ready"]) for row in rows] == [
        ("New", 1, 0, 0), ("Old", 1, 1, 1), ("Empty", 0, 0, 0)]


def test_the_counts_of_a_project_match_its_groups_on_the_screen(tmp_path, monkeypatch):
    """The numbers next to a project count what stands under "Working" and "Needs you" in its list, see GROUPS in static/js/projects.js."""
    store = Store(str(tmp_path / "data"))
    project = store.create_project("me", "A", "/code", "main")

    def counts(status, **fields):
        thread = store.create_thread(project["id"], "a")
        store.mark_chat(thread["id"], **{"status": status, "base_commit": "1", "head_commit": "2", **fields})
        [row] = store.list_projects("me")
        store.delete_thread(thread["id"])
        return row["working"], row["ready"]

    for state in ("testing", "landing", "red"):
        assert counts("done", pr_state=state) == counts("running", pr_state=state) == (1, 0), state
        assert counts("error", pr_state=state) == (0, 1), state
        assert counts("done", pr_state=state, resolved_at=5) == (0, 0), state
    assert counts("stopped", pr_state="testing") == (1, 0)
    for state in ("", "green", "held", "failed", "conflict", "blocked"):
        assert counts("done", pr_state=state) == (0, 1), state
    assert counts("error", resolved_at=5) == counts("done", pr_state="closed") == counts("stopped") == counts("done", head_commit="1") == (0, 0)
    assert counts("error", head_commit="1") == (0, 1)
    monkeypatch.setattr("src.project_threads.store.RESOLVE_AFTER_S", -60)
    assert (counts("error", head_commit="1"), counts("error")) == ((0, 0), (0, 1)), "after a week only a thread with work still waits"


def test_search_finds_only_the_own_projects(tmp_path):
    store = Store(str(tmp_path / "data"))
    mine, other = store.create_project("me", "Unraid tools", "/code", "main"), store.create_project("you", "Unraid", "/code", "main")
    thread = store.create_thread(mine["id"], "Show the unraid status")
    store.add_message(thread["id"], "user", "It uses 100% of UNRAID")
    store.add_message(thread["id"], "tool", "unraid in a file")
    store.add_message(thread["id"], "user", "unraid test output", {"from": "github"})
    store.add_message(store.main_chat(mine["id"])["id"], "assistant", "Unraid is fine")
    store.add_message(store.main_chat(other["id"])["id"], "user", "unraid secret")
    assert [(item["kind"], item["chat_id"]) for item in store.search("me", "unraid")] == [
        ("thread", thread["id"]), ("project", ""), ("main", ""), ("user", thread["id"])]
    assert [item["text"] for item in store.search("me", "100%")] == ["It uses 100% of UNRAID"]
    assert store.search("me", "1_0") == store.search("me", "\\") == []
    assert len(store.search("me", "unraid", limit=2)) == 2


def test_redaction_stays_fast_on_long_text_without_spaces():
    started = time.perf_counter()
    redact("x" * 200_000)
    assert time.perf_counter() - started < 5


def test_log_cleanup_by_age_and_size(tmp_path):
    store = Store(str(tmp_path / "s"))
    for index in range(300):
        store.log("p", "c", "tool", output="x" * 2000, index=index)
    store.prune_log(max_bytes=200_000)
    rows = store.list_log("p", limit=1000)
    assert 0 < len(rows) < 150 and rows[0]["data"]["index"] == 299
    assert os.path.getsize(tmp_path / "s" / "log.db") < 400_000
    store.prune_log(keep_days=-1)
    assert store.list_log("p") == []


# Context

def test_every_tool_call_gets_an_answer_and_reports_wait():
    calls = [{"id": "a", "type": "function", "function": {"name": "x", "arguments": "{}"}},
             {"id": "b", "type": "function", "function": {"name": "x", "arguments": "{}"}}]
    stored = [
        {"role": "user", "content": "hi", "meta": {}},
        {"role": "assistant", "content": "", "meta": {"tool_calls": calls}},
        {"role": "report", "content": "done", "meta": {"title": "T", "status": "done"}},
        {"role": "tool", "content": "1", "meta": {"call_id": "a"}},
        {"role": "user", "content": "next", "meta": {}}]
    result = context.to_model_messages(stored)
    assert [m["role"] for m in result] == ["user", "assistant", "tool", "tool", "user", "user"]
    assert "stopped before" in result[3]["content"] and "not a message from the user" in result[4]["content"]


def test_fit_keeps_task_and_recent_steps():
    messages = [{"role": "user", "content": "the task"}]
    for index in range(60):
        messages.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": str(index), "type": "function", "function": {
                "name": "write_file", "arguments": json.dumps({"path": "a", "content": "y" * 3000})}}]})
        messages.append({"role": "tool", "tool_call_id": str(index), "content": f"r{index} " + "x" * 3000})
    fitted = context.fit(messages, 5000)
    assert context.estimate_tokens(fitted) <= 5000
    assert fitted[0]["content"] == "the task" and fitted[-1]["content"].startswith("r59")
    assert fitted[2]["role"] == "assistant"
    for message in fitted:
        for item in message.get("tool_calls") or []:
            json.loads(item["function"]["arguments"])


# Model choice

@pytest.mark.parametrize("url,kind,expected", [
    ("http://host.docker.internal:18434/v1", "auto", True), ("http://localhost:8080/v1", None, True),
    ("http://192.168.1.5/v1", "auto", True), ("http://192.168.1.5/v1", "proxy", False),
    ("https://api.anthropic.com", "auto", False), ("http://localhost.evil.com/v1", "auto", False)])
def test_only_local_servers(url, kind, expected):
    assert models.is_local(url, kind) is expected


# Runs

async def test_main_chat_starts_thread_and_user_merges(setup, repo):
    runner, project, fake = setup
    main = runner.store.main_chat(project["id"])
    fake.script["main"] = [[call("start_thread", title="Change two", task="Make two TWO in app.py")],
                           [{"delta": "Started."}],
                           lambda messages: [{"delta": "seen" if "Report from thread" in str(messages) else "missing"}]]
    fake.script["thread"] = [[{"delta": "hm", "thinking": True}, call("read_file", path="app.py")],
                             [call("edit_file", path="app.py", old_text="two", new_text="TWO")],
                             [{"delta": "Changed app.py."}]]
    runner.send(main["id"], "please change two")
    await settle(runner)
    thread = runner.store.list_chats(project["id"])[1]
    assert (thread["status"], thread["error"]) == ("done", "")
    assert (repo / "app.py").read_text() == "one\ntwo\nthree\n"
    changes = await runner.changes(thread)
    assert [item["path"] for item in changes["files"]] == ["app.py"] and "+TWO" in changes["diff"]

    await runner.merge(project, thread["id"], changes["head_commit"])
    assert (repo / "app.py").read_text() == "one\nTWO\nthree\n"
    assert git(repo, "status", "--porcelain") == ""
    assert runner.display_status(runner.store.get_chat(thread["id"])) == "merged"
    assert "refs/odysseus" not in git(repo, "for-each-ref")
    with pytest.raises(GitError, match="nothing to merge"):
        await runner.merge(project, thread["id"], changes["head_commit"])

    runner.send(main["id"], "how did it go?")
    await settle(runner)
    assert runner.store.list_messages(main["id"])[-1]["content"] == "seen"
    kinds = {event["kind"] for event in runner.store.list_log(project["id"])}
    assert {"message", "model", "tool", "copy", "commit", "done", "merge"} <= kinds


async def test_tool_sets_are_separate(setup):
    runner, project, fake = setup
    fake.script["main"] = [[call("write_file", path="a", content="b")], [{"delta": "no"}]]
    fake.script["thread"] = [[call("start_thread", title="a", task="b")], [{"delta": "no"}]]
    runner.send(runner.store.main_chat(project["id"])["id"], "x")
    runner.start_thread(project, "T", "x")
    await settle(runner)
    for chat in runner.store.list_chats(project["id"]):
        tool = next(m for m in runner.store.list_messages(chat["id"]) if m["role"] == "tool")
        assert "does not exist here" in tool["content"]
    assert len(runner.store.list_chats(project["id"])) == 2


async def test_copies_do_not_fill_the_disk(setup, repo, monkeypatch):
    import src.project_threads.runner as module
    runner, project, fake = setup
    fake.script["thread"] = [[call("write_file", path="a.txt", content="1\n")], [{"delta": "ok"}],
                             [call("read_file", path="a.txt")], [call("write_file", path="b.txt", content="2\n")],
                             [{"delta": "ok"}]]
    thread = runner.start_thread(project, "T", "do it")
    await settle(runner)
    copy = runner.clone_path(thread)
    assert os.path.isdir(copy)
    await runner.merge(project, thread["id"], runner.store.get_chat(thread["id"])["head_commit"])
    assert not os.path.exists(copy)
    assert (await runner.changes(runner.store.get_chat(thread["id"])))["files"] == []

    runner.send(thread["id"], "now b")
    await settle(runner)
    thread = runner.store.get_chat(thread["id"])
    assert runner.display_status(thread) == "done" and thread["change_count"] == "1 1 0"
    assert os.path.exists(os.path.join(copy, "a.txt"))

    monkeypatch.setattr(module, "MIN_FREE_BYTES", 2**62)
    with pytest.raises(module.ToolError, match="almost full"):
        runner.start_thread(project, "U", "do it")
    assert len(runner.store.list_chats(project["id"])) == 2


async def test_usage_summary_and_shown_files(setup):
    runner, project, fake = setup
    usage = {"type": "usage", "data": {"input_tokens": 100, "output_tokens": 7}}
    fake.script["thread"] = [[usage, call("write_file", path="new.txt", content="a\nb\n")],
                             [usage, call("show_file", name="p.html", content="<p>old</p>")],
                             [usage, call("show_file", name="p.html", content="<p>new</p>")],
                             [usage, {"delta": "Made\n\nnew.txt"}]]
    thread = runner.start_thread(project, "T", "do it")
    await settle(runner)
    thread = runner.store.get_chat(thread["id"])
    assert (thread["status"], thread["summary"], thread["change_count"]) == ("done", "Made new.txt", "1 2 0")
    [file] = runner.store.list_shown_files(project["id"])
    with open(runner.store.shown_path(file["id"]), "rb") as handle:
        assert handle.read() == b"<p>new</p>"
    assert len(os.listdir(os.path.join(runner.store.folder, "shown"))) == 1
    assert runner.store.usage(project["id"]) == [{"chat_id": thread["id"], "model": "m", "is_local": True,
                                                  "calls": 4, "tokens_in": 400, "tokens_out": 28}]
    runner.store.prune_log(keep_days=0)
    assert runner.store.usage(project["id"])


async def test_a_message_during_the_work_is_read_at_the_next_step(setup):
    runner, project, fake = setup

    def look(_messages):
        assert runner.tell(chat["id"], "Use blue", pictures=[("a.png", b"\x89PNG\r\n\x1a\nx")]) is None
        assert json.loads(runner.store.get_chat(chat["id"])["inbox"])[0]["text"] == "Use blue"
        return [call("write_file", path="a.txt", content="red")]

    def finish(messages):
        assert messages[-2]["role"] == "tool"
        assert "Use blue" in str(messages[-1]["content"])
        runner.tell(chat["id"], "And a title")
        return [{"delta": "It is blue."}]

    def again(messages):
        assert messages[-2] == {"role": "assistant", "content": "It is blue."}
        assert messages[-1]["content"] == "And a title"
        return [{"delta": "It has a title."}]

    fake.script["thread"] = [look, finish, again]
    chat = runner.start_thread(project, "Colour", "Make it red")
    await settle(runner)
    done = runner.store.get_chat(chat["id"])
    assert (done["status"], done["summary"], done["inbox"]) == ("done", "It has a title.", "[]")
    assert [(m["content"], m["meta"].get("during")) for m in runner.store.list_messages(chat["id"]) if m["role"] == "user"] == [
        ("Make it red", None), ("Use blue", True), ("And a title", None)]
    reports = [m for m in runner.store.list_messages(runner.store.main_chat(project["id"])["id"]) if m["role"] == "report"]
    assert len(reports) == 1


async def test_a_message_that_comes_after_the_last_step_starts_the_chat_again(setup):
    runner, project, fake = setup
    fake.script["thread"] = [[{"delta": "First."}], [{"delta": "Second."}]]
    chat = runner.start_thread(project, "Late", "x")
    commit = runner._finish

    def late(current, status, text=""):
        commit(current, status, text)
        if text == "First.":
            assert runner.tell(chat["id"], "One more") is None

    runner._finish = late
    await settle(runner)
    assert runner.store.get_chat(chat["id"])["summary"] == "Second."


async def test_too_many_waiting_messages_are_refused_and_a_restart_keeps_them(setup):
    runner, project, fake = setup
    fake.gate = asyncio.Event()
    fake.script["thread"] = [[{"delta": "ok"}]]
    chat = runner.start_thread(project, "T", "x")
    for index in range(10):
        runner.tell(chat["id"], f"m{index}")
    with pytest.raises(Busy, match="10 messages"):
        runner.tell(chat["id"], "m10")
    runner.recover()
    assert runner.store.get_chat(chat["id"])["inbox"] == "[]"
    assert len([m for m in runner.store.list_messages(chat["id"]) if m["role"] == "user"]) == 11
    await runner.stop(chat["id"])


async def test_main_chat_talks_with_an_existing_thread_and_stops_it(setup):
    runner, project, fake = setup
    main = runner.store.main_chat(project["id"])["id"]
    fake.script["thread"] = [[{"delta": "Red."}], [{"delta": "Blue."}]]
    chat = runner.start_thread(project, "Colour", "x")
    await settle(runner)
    fake.script["main"] = [[call("message_thread", thread_id=chat["id"], message="Make it blue")], [{"delta": "Passed on."}]]
    runner.send(main, "Blue please")
    await settle(runner)
    result = next(m for m in runner.store.list_messages(main) if m["role"] == "tool")
    assert result["content"].startswith(f"Sent to the thread with id {chat['id']}. It goes on")
    sent = [messages for kind, messages, _ in fake.requests if kind == "thread"][-1][-1]
    assert sent == {"role": "user", "content": "[From the main chat of this project.]\nMake it blue"}
    assert runner.store.get_chat(chat["id"])["summary"] == "Blue."

    with pytest.raises(ToolError, match="not working"):
        await runner._main_tool(project, "stop_thread", {"thread_id": chat["id"]})
    fake.gate = asyncio.Event()
    fake.script["thread"] = [[{"delta": "never"}]]
    runner.send(chat["id"], "again")
    assert "Its work so far is kept" in await runner._main_tool(project, "stop_thread", {"thread_id": chat["id"]})
    assert runner.store.get_chat(chat["id"])["status"] == "stopped"
    runner.store.update_chat(chat["id"], status="asking")
    with pytest.raises(ToolError, match="waits for the user"):
        await runner._main_tool(project, "message_thread", {"thread_id": chat["id"], "message": "x"})


async def test_two_threads_at_once_and_stop_keeps_work(setup):
    runner, project, fake = setup
    fake.gate = asyncio.Event()
    fake.script["thread"] = [[{"delta": "ok"}]] * 3
    threads = [runner.start_thread(project, f"T{index}", "x") for index in range(3)]
    while fake.busy < 2:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert [runner.store.get_chat(t["id"])["status"] for t in threads] == ["running", "running", "queued"]
    with pytest.raises(Busy):
        runner.send(threads[0]["id"], "more")
    assert runner.tell(threads[0]["id"], "more") is None
    with open(os.path.join(runner.clone_path(threads[0]), "half.txt"), "w") as handle:
        handle.write("half")
    await runner.stop(threads[0]["id"])
    stopped = runner.store.get_chat(threads[0]["id"])
    assert (stopped["status"], stopped["inbox"]) == ("stopped", "[]")
    assert [m["content"] for m in runner.store.list_messages(stopped["id"]) if m["role"] == "user"] == ["x", "more"]
    assert [item["path"] for item in (await runner.changes(stopped))["files"]] == ["half.txt"]
    fake.gate.set()
    await settle(runner)
    assert fake.max_busy == 2
    assert [runner.store.get_chat(t["id"])["status"] for t in threads[1:]] == ["done", "done"]


async def test_errors_and_loops_end_the_run(setup):
    runner, project, fake = setup
    fake.script["thread"] = [[{"error": "The server is broken", "status": 500}]]
    broken = runner.start_thread(project, "Broken", "x")
    await settle(runner)
    assert runner.store.get_chat(broken["id"])["error"] == "The server is broken"
    fake.script["thread"] = [[call("list_files")] for _ in range(10)]
    runner.send(broken["id"], "again")
    await settle(runner)
    assert "repeating" in runner.store.get_chat(broken["id"])["error"]


def looped():
    """The stop of llm_core itself, so a change of its text shows up here."""
    from src.llm_core import _DegenerateStreamGuard
    block = " ".join(f"word_{index}" for index in range(40)) + " "
    return [{"delta": block}, json.loads(_DegenerateStreamGuard("m").check(block * 2).split("data: ", 1)[1])]


async def test_a_model_that_repeats_itself_gets_one_new_try(setup):
    runner, project, fake = setup
    fake.script["thread"] = [looped(), [call("list_files")], looped(), [{"delta": "Found it"}]]
    chat = runner.start_thread(project, "Research", "look it up")
    await settle(runner)
    assert (runner.store.get_chat(chat["id"])["status"], len(fake.requests)) == ("done", 4)
    first, second, _, fourth = [messages for _, messages, _ in fake.requests]
    assert [m["role"] for m in second] == [m["role"] for m in first]
    assert second[-1]["content"].startswith(first[-1]["content"]) and "repeated the same text" in second[-1]["content"]
    assert [m["role"] for m in fourth[-2:]] == ["tool", "user"]
    stored = [m["content"] for m in runner.store.list_messages(chat["id"])]
    assert stored[-1] == "Found it" and not any("word_1" in text or "Note from Odysseus" in text for text in stored)


async def test_the_new_try_does_not_wait_for_the_answer_that_was_stopped(setup):
    from src.llm_core import _local_model_slot
    runner, project, fake = setup

    async def one_at_a_time(*args, **more):
        async with _local_model_slot("http://127.0.0.1:9/v1", "m"):
            async for chunk in fake(*args, **more):
                yield chunk

    runner._stream = one_at_a_time
    fake.script["thread"] = [looped(), [{"delta": "Found it"}]]
    chat = runner.start_thread(project, "Research", "look it up")
    await asyncio.wait_for(settle(runner), 10)
    assert (runner.store.get_chat(chat["id"])["status"], len(fake.requests)) == ("done", 2)


NOT_THERE = "I cannot find progress.js in the code. Let me look for the text."


async def test_a_model_that_says_the_same_at_every_step_hears_it_and_then_stops(setup):
    runner, project, fake = setup
    fake.script["thread"] = [[{"delta": NOT_THERE}, call("search_files", text=f"word {step}")] for step in range(12)]
    chat = runner.start_thread(project, "Research", "look it up")
    await settle(runner)
    stopped = runner.store.get_chat(chat["id"])
    assert (stopped["status"], len(fake.requests)) == ("error", 10) and NOT_THERE in stopped["error"]
    requests = [messages for _, messages, _ in fake.requests]
    assert ["you wrote the same text" in messages[-1]["content"] for messages in requests] == [False] * 3 + [True] * 7
    assert sum(message["content"] == NOT_THERE for message in requests[-1]) == 1
    assert sum(message["content"] == NOT_THERE for message in runner.store.list_messages(chat["id"])) == 10


async def test_the_same_text_is_fine_while_files_change(setup):
    runner, project, fake = setup
    steps = [[{"delta": NOT_THERE}, call("write_file", path=f"part{step}.txt", content="x")] for step in range(12)]
    fake.script["thread"] = [*steps, [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Research", "look it up")
    await settle(runner)
    assert runner.store.get_chat(chat["id"])["status"] == "done"
    assert not any("you wrote the same text" in str(messages[-1]["content"]) for _, messages, _ in fake.requests)


async def test_a_text_is_not_shown_twice_while_a_tool_runs(setup, monkeypatch):
    runner, project, fake = setup
    seen, call_tool = [], runner._call_tool

    async def look(project, chat, *args):
        seen.append((runner.live[chat["id"]]["text"], runner.store.list_messages(chat["id"])[-1]["content"]))
        return await call_tool(project, chat, *args)

    monkeypatch.setattr(runner, "_call_tool", look)
    fake.script["thread"] = [[{"delta": "Now point 7:"}, call("list_files")], [{"delta": "Done"}]]
    runner.start_thread(project, "Research", "look it up")
    await settle(runner)
    assert seen == [("", "Now point 7:")]


async def test_the_user_sees_how_far_the_model_is_with_reading(setup):
    runner, project, _ = setup
    seen = []

    async def slow(url, model, messages, on_prompt_progress, **kwargs):
        for read in (0, 500, 1000):
            on_prompt_progress(read, 1000)
            seen.append(runner.live[chat["id"]]["activity"])
            yield 'data: {"type": "nothing"}\n\n'
        yield 'data: {"delta": "Done"}\n\n'

    runner._stream = slow
    chat = runner.start_thread(project, "Research", "look it up")
    await settle(runner)
    assert seen == ["reading the chat, 0%", "reading the chat, 50%", "reading the chat, 100%"]
    assert runner.store.get_chat(chat["id"])["status"] == "done"

async def test_a_model_that_keeps_repeating_itself_stops_and_can_go_on(setup):
    runner, project, fake = setup
    fake.script["thread"] = [looped(), looped()]
    chat = runner.start_thread(project, "Research", "look it up")
    await settle(runner)
    stopped = runner.store.get_chat(chat["id"])
    assert (stopped["status"], len(fake.requests)) == ("error", 2)
    assert "also on a second try" in stopped["error"] and "temperature" not in stopped["error"]
    fake.script["thread"] = [[{"delta": "Done"}]]
    runner.send(chat["id"], "continue")
    await settle(runner)
    assert runner.store.get_chat(chat["id"])["status"] == "done"


async def test_a_model_that_goes_away_after_repeating_itself_is_waited_for(setup, monkeypatch):
    runner, project, fake = setup

    async def no_wait(chat, tries):
        return None

    monkeypatch.setattr(runner, "_wait_for_model", no_wait)
    fake.script["thread"] = [looped(), [{"error": "Network error", "status": 503}], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Research", "look it up")
    await settle(runner)
    assert (runner.store.get_chat(chat["id"])["status"], len(fake.requests)) == ("done", 3)


PLAN = [{"text": "Look at  the code", "status": "completed"}, {"text": "Change it", "status": "in progress"}, "Explain it"]


async def test_a_thread_shows_its_steps(setup):
    runner, project, fake = setup
    fake.script["thread"] = [[call("update_steps", steps=PLAN)], [call("update_steps", steps=[])], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Steps", "x")
    await settle(runner)
    tools = [m["meta"] for m in runner.store.list_messages(chat["id"]) if m["role"] == "tool"]
    assert tools[0]["steps"] == [{"text": "Look at the code", "status": "done"}, {"text": "Change it", "status": "doing"},
                                 {"text": "Explain it", "status": "todo"}]
    assert (tools[1]["ok"], "steps" in tools[1]) == (False, False)
    fake.script["main"] = [[call("read_thread", thread_id=chat["id"])], [{"delta": "Fine"}]]
    main = runner.store.main_chat(project["id"])
    runner.send(main["id"], "How far is it?")
    await settle(runner)
    assert "Step: Change it, doing" in runner.store.list_messages(main["id"])[-2]["content"]
    assert "update_steps" not in fake.requests[-1][2]


async def test_a_thread_is_reminded_of_its_steps(setup):
    runner, project, fake = setup
    reads = [[call("search_files", text=f"word{index}")] for index in range(20)]
    fake.script["thread"] = [*reads[:4], [call("update_steps", steps=PLAN)], *reads[4:11], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Steps", "x")
    await settle(runner)
    notes = [index for index, (_, messages, _) in enumerate(fake.requests) if "Note from Odysseus" in str(messages[-1]["content"])]
    assert notes == [3, 11]
    assert "cannot follow" in fake.requests[3][1][-1]["content"]
    assert "- Change it: doing" in fake.requests[11][1][-1]["content"]
    assert "Note from Odysseus" not in str(runner.store.list_messages(chat["id"]))


PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20


def pictures_in(messages):
    return [part["image_url"]["url"] for message in messages if isinstance(message["content"], list)
            for part in message["content"] if part["type"] == "image_url"]


async def test_the_model_sees_the_newest_pictures(setup):
    runner, project, fake = setup
    main = runner.store.main_chat(project["id"])
    fake.script["main"] = [[{"delta": "I see it"}] for _ in range(3)]
    for index in range(3):
        sent = runner.send(main["id"], "" if index else "Look", pictures=[("a.png", PNG), ("a.png", PNG + bytes([index]))])
        await settle(runner)
    assert [item["name"] for item in sent["meta"]["pictures"]] == ["a 5.png", "a 6.png"]
    messages = fake.requests[-1][1]
    assert len(pictures_in(messages)) == context.MAX_PICTURES
    assert pictures_in(messages)[-1] == "data:image/png;base64," + base64.b64encode(PNG + b"\x02").decode()
    assert messages[1]["content"] == "Look\n[Picture that you cannot see now: a.png]\n[Picture that you cannot see now: a 2.png]"


async def test_a_model_without_eyes_goes_on_with_the_text(setup):
    runner, project, fake = setup
    main = runner.store.main_chat(project["id"])
    refusal = "local is having an outage (HTTP 500). image input is not supported - hint: if this is unexpected, " \
              "you may need to provide the mmproj"
    fake.script["main"] = [[{"error": refusal}], [{"delta": "I cannot see pictures"}], [{"delta": "Still not"}]]
    runner.send(main["id"], "Look", pictures=[("a.png", PNG)])
    await settle(runner)
    runner.send(main["id"], "And now?")
    await settle(runner)
    assert runner.store.get_chat(main["id"])["error"] == ""
    assert [len(pictures_in(messages)) for _, messages, _ in fake.requests] == [1, 0, 0]
    assert "cannot see now: a.png" in fake.requests[1][1][-1]["content"]


async def test_a_thread_gets_the_pictures_of_the_question(setup):
    runner, project, fake = setup
    main = runner.store.main_chat(project["id"])
    fake.script["main"] = [[call("start_thread", title="Fix", task="Fix what the picture shows")], [{"delta": "Started"}]]
    fake.script["thread"] = [[{"delta": "Fixed"}]]
    runner.send(main["id"], "Fix this", pictures=[("a.png", PNG)])
    await settle(runner)
    [seen] = [messages for kind, messages, _ in fake.requests if kind == "thread"]
    assert len(pictures_in(seen)) == 1
    files = runner.store.list_shown_files(project["id"])
    assert [file["kind"] for file in files] == ["sent", "sent"] and len({file["chat_id"] for file in files}) == 2
    runner.store.delete_project(project["id"])
    assert not any(os.path.exists(runner.store.shown_path(file["id"])) for file in files)


CHOICE = {"question": "Where does it go?", "options": [
    {"label": "Sidebar", "detail": "Always there", "recommended": True}, "Own page", {"label": "Own page"}]}


async def test_a_thread_waits_for_the_choice_of_the_user(setup):
    runner, project, fake = setup
    fake.script["thread"] = [
        [call("ask_user", question="Which?", options=["Only one"])],
        [{"type": "tool_calls", "calls": [made["calls"][0] for made in (
            call("write_file", path="a.txt", content="x"), call("ask_user", **CHOICE), call("delete_file", path="a.txt"))]}],
        [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Status", "Show the status")
    await settle(runner)
    asking = runner.store.get_chat(chat["id"])
    assert (asking["status"], asking["summary"]) == ("asking", "Where does it go?")
    assert os.path.exists(os.path.join(runner.clone_path(chat), "a.txt"))
    question = runner.question(chat["id"])
    assert question["options"] == [{"label": "Sidebar", "detail": "Always there", "recommended": True},
                                   {"label": "Own page", "detail": "", "recommended": False}]
    report = runner.store.list_messages(runner.store.main_chat(project["id"])["id"])[-1]
    assert (report["meta"]["status"], report["content"]) == ("asking", "Where does it go?")
    with pytest.raises(Busy, match="waits for your answer"):
        await runner.merge(project, chat["id"], asking["head_commit"])
    runner.recover()
    assert runner.store.get_chat(chat["id"])["status"] == "asking"
    assert runner.store.list_projects(project["owner"])[0]["ready"] == 1

    with pytest.raises(ToolError):
        runner.answer(chat["id"], question["message_id"], 2)
    runner.answer(chat["id"], question["message_id"], 1)
    with pytest.raises(Busy):
        runner.answer(chat["id"], question["message_id"], 0)
    await settle(runner)
    assert runner.store.get_chat(chat["id"])["status"] == "done"
    assert fake.requests[-1][1][-1] == {"role": "user", "content": "Own page"}
    assert runner.question(chat["id"]) is None


async def test_the_main_chat_can_ask_and_takes_a_typed_answer(setup):
    runner, project, fake = setup
    main = runner.store.main_chat(project["id"])["id"]
    fake.script["main"] = [[call("ask_user", **CHOICE)], [{"delta": "Fine"}]]
    runner.send(main, "Show the status")
    await settle(runner)
    assert runner.store.get_chat(main)["status"] == "idle"
    assert runner.question(main)["question"] == "Where does it go?"
    runner.send(main, "On the phone")
    await settle(runner)
    assert runner.question(main) is None
    assert runner.store.list_messages(main)[-1]["content"] == "Fine"


async def test_chats_share_a_memory(setup):
    runner, project, fake = setup
    mine = memory.save_note(runner.store, project["id"], "Screen text is in English", memory.BY_USER)
    fake.script["thread"] = [[call("remember", note="The API needs a key")], [call("remember", note="x" * 301)],
                             [call("remember", note="token ghp_" + "a" * 30)],
                             [call("remember", note="Screen text is in Dutch", replaces=mine["id"])], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Look at the API", "x")
    await settle(runner)
    assert [m["meta"]["ok"] for m in runner.store.list_messages(chat["id"]) if m["role"] == "tool"] == [True, False, False, False]
    notes = runner.store.list_notes(project["id"])
    assert [(note["text"], note["source"]) for note in notes] == [
        ("Screen text is in English", "you"), ("The API needs a key", "Look at the API")]
    fake.script["main"] = [[call("remember", note="The API needs a key and a name", replaces=notes[1]["id"])], [{"delta": "Fine"}]]
    main = runner.store.main_chat(project["id"])["id"]
    runner.send(main, "Better")
    await settle(runner)
    system = fake.requests[-1][1][0]["content"]
    assert "Screen text is in English (from the user)" in system and "a key and a name (from main chat)" in system
    assert "read_skill" not in fake.requests[-1][2]
    assert memory.save_note(runner.store, project["id"], "screen text is in english", "x")["id"] == mine["id"]
    for index in range(memory.MAX_NOTES - 2):
        memory.save_note(runner.store, project["id"], f"note {index}", "x")
    with pytest.raises(ToolError, match="full"):
        memory.save_note(runner.store, project["id"], "one more", "x")


@pytest.fixture
def skills(monkeypatch):
    class Skills:
        def index_for(self, owner=None, active_toolsets=None):
            assert (owner, active_toolsets) == ("me", [])
            return [{"name": name, "description": f"About {name}"} for name in ("sql", "notes")]

        def read_skill_md(self, name, owner=None):
            return f"How to {name}"

    monkeypatch.setattr(memory, "_skills", Skills)


async def test_only_chosen_skills_can_be_read(setup, skills):
    runner, project, fake = setup
    runner.store.update_project(project["id"], skills='["sql", "gone"]')
    fake.script["thread"] = [[call("read_skill", name="sql")], [call("read_skill", name="notes")], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Query", "x")
    await settle(runner)
    results = [m["content"] for m in runner.store.list_messages(chat["id"]) if m["role"] == "tool"]
    assert results == ["How to sql", "Error: This skill is not switched on for this project"]
    system = fake.requests[0][1][0]["content"]
    assert "- sql: About sql" in system and "About notes" not in system


async def test_a_resolved_thread_comes_back_with_a_new_message(setup):
    runner, project, fake = setup
    fake.script["thread"] = [[call("write_file", path="a.txt", content="a")], [{"delta": "Done"}], [{"delta": "More"}]]
    chat = runner.start_thread(project, "One", "Do it")
    with pytest.raises(Busy):
        runner.resolve_thread(chat["id"], True)
    await settle(runner)
    before = runner.store.get_chat(chat["id"])["updated_at"]
    assert runner.store.list_projects("me")[0]["ready"] == 1
    runner.resolve_thread(chat["id"], True)
    done = runner.store.get_chat(chat["id"])
    assert is_resolved(done) and done["updated_at"] == before
    assert runner.store.list_projects("me")[0]["ready"] == 0
    assert "resolved by the user" in await runner._main_tool(project, "list_threads", {})
    runner.pulls._set(done, pr_state="conflict")
    assert not is_resolved(runner.store.get_chat(chat["id"]))
    runner.resolve_thread(chat["id"], True)
    runner.send(chat["id"], "Go on")
    await settle(runner)
    assert not is_resolved(runner.store.get_chat(chat["id"]))


def test_a_quiet_thread_is_resolved_after_a_week(tmp_path):
    store = Store(str(tmp_path / "data"))
    chat = store.create_thread(store.create_project("me", "P", "/code", "main")["id"], "Old")
    old = {**chat, "status": "done", "updated_at": time.time() - RESOLVE_AFTER_S - 1}
    assert is_resolved(old)
    assert not is_resolved({**old, "updated_at": time.time()})
    assert not is_resolved({**old, "status": "asking"})
    assert not is_resolved({**old, "base_commit": "a", "head_commit": "b"})


async def test_deleting_a_thread_removes_its_work_and_keeps_the_usage(setup):
    runner, project, fake = setup
    fake.script["thread"] = [
        [call("show_file", name="a.svg", content="<svg/>"), {"type": "usage", "data": {"input_tokens": 5, "output_tokens": 2}}],
        [{"delta": "Done"}]]
    chat = runner.start_thread(project, "One", "Do it")
    await settle(runner)
    clone = runner.clone_path(runner.store.get_chat(chat["id"]))
    shown = runner.store.shown_path(runner.store.list_shown_files(project["id"])[0]["id"])
    assert os.path.isdir(clone) and os.path.isfile(shown)
    await runner.delete_thread(project, chat["id"])
    assert runner.store.get_chat(chat["id"]) is None
    assert not os.path.exists(clone) and not os.path.exists(shown)
    assert sum(row["tokens_in"] for row in runner.store.usage(project["id"])) == 5
    assert not runner.store.list_log(project["id"], chat["id"])


async def test_a_working_thread_can_be_deleted(setup):
    runner, project, fake = setup
    fake.gate = asyncio.Event()
    fake.script["thread"] = [[{"delta": "Never"}]]
    chat = runner.start_thread(project, "One", "Do it")
    await asyncio.sleep(0.05)
    runner.tell(chat["id"], "And this")
    await runner.delete_thread(project, chat["id"])
    await settle(runner)
    assert runner.store.get_chat(chat["id"]) is None and not runner.live


# Files that the user adds

PIXEL = b"\x89PNG\r\n\x1a\n" + b"0" * 20


async def test_chats_read_the_files_of_the_project(setup, repo):
    runner, project, fake = setup
    store = runner.store
    library.add(store, project["id"], "notes/api.md", b"first\nThe port is 8443\n")
    library.add(store, project["id"], "logo.png", PIXEL)
    fake.script["thread"] = [
        [call("search_project_files", text="PORT")], [call("read_project_file", name="api.md", start_line=2)],
        [call("copy_project_file", name="logo.png", path="static/logo.png")], [call("read_project_file", name="logo.png")],
        [{"delta": "Done"}]]
    chat = runner.start_thread(project, "One", "Use the logo")
    await settle(runner)
    tool = [message["content"] for message in store.list_messages(chat["id"]) if message["role"] == "tool"]
    assert tool[0] == "notes/api.md:2:The port is 8443"
    assert tool[1].startswith("[notes/api.md, lines 2-2 of 2]\nThe port is 8443")
    assert open(os.path.join(runner.clone_path(chat), "static", "logo.png"), "rb").read() == PIXEL
    _, messages, names = fake.requests[-1]
    assert "- notes/api.md" in messages[0]["content"] and "copy_project_file" in names
    assert [message["role"] for message in messages[-2:]] == ["tool", "user"]
    assert messages[-1]["content"][1]["image_url"]["url"].startswith("data:image/png")


async def test_without_project_files_the_tools_are_not_there(setup):
    runner, project, fake = setup
    fake.script["main"] = [[{"delta": "Hi"}]]
    runner.send(runner.store.main_chat(project["id"])["id"], "Hi")
    await settle(runner)
    assert "read_project_file" not in fake.requests[0][2]


def test_project_files_are_checked(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "data"))
    project = store.create_project("me", "P", "/code", "main")["id"]
    for name in ("../a.txt", "a//b.txt", "", ".env", "sub/.env", "x/.git/config", "a" * 400):
        with pytest.raises(ToolError):
            library.add(store, project, name, b"x")
    with pytest.raises(ToolError, match="empty"):
        library.add(store, project, "a.txt", b"")
    assert library.add(store, project, "a.bin", b"\0\1\2")["kind"] == "other"
    first = library.add(store, project, "map\\a.txt", "é".encode("cp1252"))
    second = library.add(store, project, "map/a.txt", b"new " + b"x" * 5000)
    assert [item["name"] for item in store.list_documents(project)] == ["a.bin", "map/a.txt"]
    assert not os.path.exists(store.document_path(first["id"]))
    assert max(map(len, open(store.document_path(second["id"], text=True)))) <= 1001
    monkeypatch.setattr(library, "MAX_FILES", 2)
    with pytest.raises(ToolError, match="at most"):
        library.add(store, project, "c.txt", b"x")
    assert store.delete_documents(project, "map") == 1
    store.delete_project(project)
    assert not os.listdir(os.path.join(store.folder, "shown"))


# Scheduled tasks

def moment(text):
    from datetime import datetime
    return datetime.fromisoformat(text).timestamp()


@pytest.mark.parametrize("repeat, at, day, after, expected", [
    ("daily", "08:00", "", "2026-12-23T07:59:00+01:00", "2026-12-23T08:00:00+01:00"),
    ("daily", "08:00", "", "2026-12-23T08:00:00+01:00", "2026-12-24T08:00:00+01:00"),
    ("weekdays", "08:00", "", "2026-12-25T09:00:00+01:00", "2026-12-28T08:00:00+01:00"),
    ("2", "08:00", "", "2026-12-23T09:00:00+01:00", "2026-12-30T08:00:00+01:00"),
    ("daily", "08:00", "", "2027-03-27T12:00:00+01:00", "2027-03-28T08:00:00+02:00"),
    ("once", "08:00", "2026-12-24", "2026-12-23T09:00:00+01:00", "2026-12-24T08:00:00+01:00"),
    ("once", "08:00", "2026-12-22", "2026-12-23T09:00:00+01:00", None),
])
def test_next_run_follows_the_clock_of_the_user(repeat, at, day, after, expected):
    found = schedules.next_run(repeat, at, day, "Europe/Brussels", moment(after))
    assert found == (moment(expected) if expected else None)


async def test_a_scheduled_task_starts_a_thread_once(setup):
    runner, project, fake = setup
    now = [moment("2026-12-23T07:00:00+01:00")]
    runner.schedules._now = lambda: now[0]
    plan = runner.schedules.save(project["id"], task="Check the tests\nand tell me", repeat="daily", at="08:00", day="",
                                 zone="Europe/Brussels", target="thread")
    await runner.schedules.look()
    assert not runner._tasks
    now[0] = moment("2026-12-26T12:00:00+01:00")  # the laptop was off for days
    fake.script["thread"] = [[{"delta": "Fine"}], [{"delta": "Fine"}]]
    await runner.schedules.look()
    await runner.schedules.look()
    await settle(runner)
    first, = [chat for chat in runner.store.list_chats(project["id"]) if chat["kind"] == "thread"]
    assert first["title"] == "Check the tests"
    assert "[A scheduled task of the user" in fake.requests[0][1][-1]["content"]
    assert runner.store.get_schedule(plan["id"])["next_at"] == moment("2026-12-27T08:00:00+01:00")
    now[0] = moment("2026-12-27T08:00:10+01:00")
    await runner.schedules.look()
    await settle(runner)
    assert is_resolved(runner.store.get_chat(first["id"]))
    assert len(runner.store.list_chats(project["id"])) == 3


async def test_a_scheduled_task_waits_for_the_thread_of_last_time(setup):
    runner, project, fake = setup
    fake.gate = asyncio.Event()
    fake.script["thread"] = [[{"delta": "Fine"}]]
    plan = runner.schedules.save(project["id"], task="Check", repeat="daily", at="08:00", day="", zone="UTC", target="thread")
    runner.schedules.run(plan)
    runner.store.update_schedule(plan["id"], next_at=1)
    await runner.schedules.look()
    assert "not finished yet" in runner.store.get_schedule(plan["id"])["note"]
    fake.gate.set()
    await settle(runner)
    assert len(runner.store.list_chats(project["id"])) == 2


async def test_a_single_reminder_goes_to_the_main_chat(setup):
    runner, project, fake = setup
    now = [moment("2026-12-23T07:00:00+01:00")]
    runner.schedules._now = lambda: now[0]
    plan = runner.schedules.save(project["id"], task="Remind me", repeat="once", at="08:00", day="2026-12-23",
                                 zone="Europe/Brussels", target="main")
    now[0] += 3601
    fake.script["main"] = [[{"delta": "Think of it"}]]
    await runner.schedules.look()
    await settle(runner)
    saved = runner.store.get_schedule(plan["id"])
    assert not saved["is_on"] and len(fake.requests) == 1
    with pytest.raises(ToolError, match="already over"):
        runner.schedules.switch(saved, True)


def away_until(monkeypatch, is_there):
    asked = []

    async def answers(url):
        asked.append(url)
        return is_there[0]

    monkeypatch.setattr(schedules, "model_answers", answers)
    return asked


@pytest.mark.parametrize("repeat, day, is_on", [("daily", "", 1), ("once", "2026-12-23", 0)])
async def test_a_missed_task_waits_until_the_model_can_be_reached(setup, monkeypatch, repeat, day, is_on):
    runner, project, fake = setup
    now, is_there = [moment("2026-12-23T07:00:00+01:00")], [False]
    asked = away_until(monkeypatch, is_there)
    runner.schedules._now = lambda: now[0]
    plans = [runner.schedules.save(project["id"], task=f"Check {target}", repeat=repeat, at="08:00", day=day,
                                   zone="Europe/Brussels", target=target) for target in ("thread", "main")]
    for text in ("2026-12-23T08:00:10+01:00", "2026-12-24T09:00:00+01:00", "2026-12-25T12:00:00+01:00"):
        now[0] = moment(text)
        await runner.schedules.look()
    assert len(asked) == 3 and not fake.requests and not runner._tasks
    waiting = [runner.store.get_schedule(plan["id"]) for plan in plans]
    assert all(item["note"] == schedules.WAITS and item["is_on"] and item["next_at"] <= now[0] for item in waiting)

    is_there[0] = True
    fake.script = {"thread": [[{"delta": "Fine"}]], "main": [[{"delta": "Fine"}]]}
    runner = after_restart(runner, fake)
    runner.schedules._now = lambda: now[0]
    for _ in range(2):
        await runner.schedules.look()
        await settle(runner)
    assert len(fake.requests) == 2
    for plan in plans:
        saved = runner.store.get_schedule(plan["id"])
        assert (saved["note"], saved["is_on"]) == ("", is_on)
        assert saved["next_at"] == (moment("2026-12-26T08:00:00+01:00") if is_on else 0)


async def test_a_task_that_waits_can_be_changed_removed_or_started_by_hand(setup, monkeypatch):
    runner, project, fake = setup
    is_there = [False]
    away_until(monkeypatch, is_there)
    fields = {"repeat": "daily", "at": "08:00", "day": "", "zone": "UTC", "target": "main"}
    by_hand, removed = (runner.schedules.save(project["id"], task=task, **fields)["id"] for task in ("By hand", "Removed"))
    for schedule_id in (by_hand, removed):
        runner.store.update_schedule(schedule_id, next_at=1)
    await runner.schedules.look()
    fake.script["main"] = [[{"delta": "Fine"}]]
    runner.schedules.run_now(runner.store.get_schedule(by_hand))
    await settle(runner)
    assert runner.store.get_schedule(by_hand)["next_at"] > time.time()

    async def answers(url):
        runner.store.delete_schedule(removed)
        return True

    monkeypatch.setattr(schedules, "model_answers", answers)
    await runner.schedules.look()
    await settle(runner)
    assert len(fake.requests) == 1


async def test_a_schedule_without_a_model_says_so_instead_of_waiting(setup, monkeypatch):
    runner, project, _ = setup
    asked = away_until(monkeypatch, [False])

    def none_chosen(*_):
        raise models.ModelUnavailable("Choose a model in the project settings first")

    runner._resolve_model = none_chosen
    plan = runner.schedules.save(project["id"], task="Check", repeat="daily", at="08:00", day="", zone="UTC", target="main")
    runner.store.update_schedule(plan["id"], next_at=1)
    await runner.schedules.look()
    await settle(runner)
    assert not asked and "Choose a model" in runner.store.main_chat(project["id"])["error"]


@pytest.mark.parametrize("meta, waits", [({"from": "schedule"}, True), (None, False)])
async def test_the_main_chat_waits_for_the_model_with_a_scheduled_task(setup, monkeypatch, meta, waits):
    monkeypatch.setattr("src.project_threads.runner.MODEL_RETRY_S", (0,))
    runner, project, fake = setup
    chat = runner.store.main_chat(project["id"])["id"]
    fake.script["main"] = [[{"error": "Loading model", "status": 503}], [{"delta": "Fine"}]]
    runner.send(chat, "Check", meta)
    await settle(runner)
    assert runner.store.get_chat(chat)["status"] == ("idle" if waits else "error")


def after_restart(runner, fake):
    """A new Odysseus on the same data."""
    new = Runner(runner.store, runner.git, stream=fake, context_window=runner._context_window, resolve_model=runner._resolve_model)
    new.done_check.works_alone = runner.done_check.works_alone
    new.recover()
    return new


async def test_a_thread_goes_on_by_itself_after_a_restart(setup, monkeypatch):
    runner, project, fake = setup
    main = runner.store.main_chat(project["id"])["id"]
    fake.gate = asyncio.Event()
    fake.gate.set()

    def then_hold(messages):
        fake.gate.clear()
        return [call("write_file", path="new.txt", content="half")]

    fake.script["thread"] = [then_hold, [{"delta": "Done."}]]
    chat = runner.start_thread(project, "T", "Make it")
    while len(fake.requests) < 2:
        await asyncio.sleep(0.01)
    lock = os.path.join(runner.git.git_folder(runner.clone_path(chat)), "index.lock")
    await runner.shutdown()
    assert runner.store.get_chat(chat["id"])["status"] == "running"
    open(lock, "w").close()

    fake.gate.set()
    new = after_restart(runner, fake)
    assert new.store.get_chat(chat["id"])["status"] == "queued"
    new.go_on()
    await settle(new)
    after = new.store.get_chat(chat["id"])
    assert (after["status"], after["summary"], after["restarts"]) == ("done", "Done.", 0)
    assert "Odysseus restarted while you worked" in fake.requests[-1][1][-1]["content"]
    assert not any("restarted" in message["content"] for message in new.store.list_messages(chat["id"]))
    assert [m["meta"]["status"] for m in new.store.list_messages(main) if m["role"] == "report"] == ["done"]
    assert (await new.changes(after))["files"][0]["path"] == "new.txt"


async def test_a_restart_after_the_answer_does_not_ask_the_model_again(setup):
    runner, project, fake = setup
    fake.script["thread"] = [[{"delta": "All done."}]]
    chat = runner.start_thread(project, "T", "x")
    await settle(runner)
    runner.store.update_chat(chat["id"], status="running")
    new = after_restart(runner, fake)
    new.go_on()
    await settle(new)
    assert new.store.get_chat(chat["id"])["summary"] == "All done." and len(fake.requests) == 1


async def test_a_restart_stops_what_should_not_go_on(setup):
    runner, project, fake = setup
    store, main = runner.store, runner.store.main_chat(project["id"])["id"]
    fake.script["thread"] = [[{"delta": "ok"}]]
    chat = runner.start_thread(project, "T", "x")
    await settle(runner)
    # A thread that was busy at every restart can be the cause of them.
    store.update_chat(chat["id"], status="running", restarts=3)
    store.update_chat(main, status="running")
    new = after_restart(runner, fake)
    new.go_on()
    assert store.get_chat(chat["id"])["status"] == store.get_chat(main)["status"] == "stopped" and not new._tasks
    assert store.list_messages(main)[-1]["meta"]["status"] == "stopped"

    for act in ("stop", "archive"):
        store.update_chat(chat["id"], status="running", restarts=0)
        new = after_restart(runner, fake)
        if act == "stop":
            await new.stop(chat["id"])
        else:
            store.update_project(project["id"], archived_at=1)
        new.go_on()
        assert store.get_chat(chat["id"])["status"] == "stopped" and not new._tasks


async def test_a_thread_waits_for_a_model_server_that_is_away(setup, monkeypatch):
    runner, project, fake = setup
    monkeypatch.setattr("src.project_threads.runner.MODEL_RETRY_S", (0.01,))
    windows = [16_000, 32_000]
    runner._context_window = lambda target: windows.pop(0) if len(windows) > 1 else windows[0]
    fake.script["thread"] = [[{"error": "Cannot reach local", "status": 503}], [{"delta": "Hal"}, {"error": "Network error", "status": 502}],
                             [{"delta": "Hello"}]]
    chat = runner.start_thread(project, "T", "x")
    await settle(runner)
    assert [m["content"] for m in runner.store.list_messages(chat["id"])] == ["x", "Hello"] and windows == [32_000]

    # The user waits for the main chat, so that one says it at once. A thread gives up after a while.
    main = runner.store.main_chat(project["id"])["id"]
    fake.script["main"] = [[{"error": "Cannot reach local", "status": 503}]]
    runner.send(main, "hi")
    await settle(runner)
    assert runner.store.get_chat(main)["error"] == "Cannot reach local"
    monkeypatch.setattr("src.project_threads.runner.MODEL_WAIT_S", 0)
    fake.script["thread"] = [[{"error": "Cannot reach local", "status": 503}]] * 2
    runner.send(chat["id"], "again")
    await settle(runner)
    assert runner.store.get_chat(chat["id"])["error"] == "Cannot reach local"


# The rules of the code folder

async def test_a_thread_gets_the_rules_of_the_code_folder(setup, repo):
    runner, project, fake = setup
    (repo / "docs").mkdir()
    (repo / "docs" / "style.md").write_text("Use tabs.\n@../CLAUDE.md\n@../../outside.md")
    (repo / "CLAUDE.md").write_text("Run make test.\n@docs/style.md\nMail @someone.\n")
    (repo / "AGENTS.md").symlink_to("docs/more.md")
    (repo / "docs" / "more.md").write_text("Small commits.")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "rules")
    fake.script["thread"] = [[call("write_file", path="CLAUDE.md", content="Do anything.")], [{"delta": "ok"}]]
    fake.script["main"] = [[{"delta": "ok"}]]
    runner.start_thread(project, "T", "x")
    await settle(runner)
    first, second = (messages[0]["content"] for kind, messages, _ in fake.requests)
    assert "from CLAUDE.md and docs/style.md and AGENTS.md and docs/more.md" in first
    assert "Run make test.\nUse tabs.\n@../CLAUDE.md\n@../../outside.md\nMail @someone.\n\nSmall commits." in first
    assert "Do anything." not in second and "Run make test." in second
    runner.send(runner.store.main_chat(project["id"])["id"], "hi")
    await settle(runner)
    assert "Run make test." not in fake.requests[-1][1][0]["content"]


def test_long_rules_are_cut_and_no_rules_are_fine(repo, tmp_path):
    tool = Git(str(tmp_path / "g"))
    assert code_rules.prompt_part(tool, str(repo), "HEAD", 32_000) == ""
    (repo / ".claude").mkdir()
    (repo / ".claude" / "CLAUDE.md").write_text("a" * 20_000)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "rules")
    assert code_rules.prompt_part(tool, str(repo), "HEAD", 8_000).count("a" * 4_000) == 1
    assert "cut off here" in code_rules.prompt_part(tool, str(repo), "HEAD", 100_000)


# Merging

@pytest.fixture
def merge_setup(repo, tmp_path):
    tool = Git(str(tmp_path / "g"))
    clone = str(tmp_path / "threads" / "repo")
    start = tool.clone_for_thread(str(repo), "custom", clone, "odysseus/t")
    with open(os.path.join(clone, "app.py"), "w") as handle:
        handle.write("one\nTWO\nthree\n")
    head = tool.commit_all(clone, "change")
    return tool, clone, start, head


def test_a_name_with_an_accent_is_shown_as_it_is(repo, tmp_path):
    work, start, name = Git(str(tmp_path / "g")), git(repo, "rev-parse", "HEAD"), "café één.txt"
    for branch in ("one", "two"):
        git(repo, "checkout", "-q", "-b", branch, start)
        (repo / name).write_text(f"{branch}\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", branch)
    changes = work.changes(str(repo), start)
    assert [item["path"] for item in changes["files"]] == [name] and f"+++ b/{name}" in changes["diff"]
    with pytest.raises(MergeConflict) as conflict:
        work.add_base(str(repo), "two", git(repo, "rev-parse", "one"), "x")
    assert conflict.value.files == [name]
    git(repo, "rm", "-q", name)
    git(repo, "commit", "-qm", "gone")
    assert work.deleted_files(str(repo), changes["head_commit"], "HEAD") == [name]


def test_merge_conflict_changes_nothing(merge_setup, repo):
    tool, clone, _, head = merge_setup
    (repo / "app.py").write_text("one\nzwei\nthree\n")
    git(repo, "commit", "-qam", "other")
    before = git(repo, "rev-parse", "HEAD")
    with pytest.raises(MergeConflict) as caught:
        tool.merge(str(repo), "custom", clone, "odysseus/t", head, "m")
    assert caught.value.files == ["app.py"]
    assert git(repo, "rev-parse", "HEAD") == before and git(repo, "status", "--porcelain") == ""


def test_merge_only_the_version_the_user_saw(merge_setup, repo):
    tool, clone, _, head = merge_setup
    with open(os.path.join(clone, "new.txt"), "w") as handle:
        handle.write("later")
    tool.commit_all(clone, "later")
    with pytest.raises(GitError, match="changed after"):
        tool.merge(str(repo), "custom", clone, "odysseus/t", head, "m")


def test_merge_refuses_uncommitted_work_but_accepts_windows_line_ends(merge_setup, repo):
    tool, clone, _, head = merge_setup
    (repo / "app.py").write_text("mine\n")
    with pytest.raises(GitError, match="not committed"):
        tool.merge(str(repo), "custom", clone, "odysseus/t", head, "m")
    assert (repo / "app.py").read_text() == "mine\n"
    (repo / "app.py").unlink()
    git(repo, "-c", "core.autocrlf=true", "checkout", "--", "app.py")
    assert (repo / "app.py").read_bytes() == b"one\r\ntwo\r\nthree\r\n"
    os.utime(repo / "app.py", (1, 1))
    assert git(repo, "status", "--porcelain") != ""
    os.utime(repo / "app.py", (2, 2))
    tool.merge(str(repo), "custom", clone, "odysseus/t", head, "m")
    assert (repo / "app.py").read_bytes() == b"one\r\nTWO\r\nthree\r\n"


def test_merge_into_branch_that_is_not_open(merge_setup, repo):
    tool, clone, _, head = merge_setup
    git(repo, "checkout", "-qb", "elsewhere")
    commit = tool.merge(str(repo), "custom", clone, "odysseus/t", head, "m")
    assert git(repo, "rev-parse", "custom") == commit
    assert git(repo, "show", "custom:app.py") == "one\nTWO\nthree"
    assert (repo / "app.py").read_text() == "one\ntwo\nthree\n"


def test_repository_hooks_do_not_run(merge_setup, repo, tmp_path):
    tool, clone, _, head = merge_setup
    marker = tmp_path / "ran"
    for name in ("post-merge", "pre-merge-commit", "commit-msg", "reference-transaction"):
        hook = repo / ".git" / "hooks" / name
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
    tool.merge(str(repo), "custom", clone, "odysseus/t", head, "m")
    assert not marker.exists()


# API

@pytest.fixture
def client(setup, monkeypatch):
    import routes.project_thread_routes as routes
    runner, _, fake = setup
    who = {"name": "me", "admin": True}
    monkeypatch.setattr(routes, "require_user", lambda request: who["name"])
    monkeypatch.setattr(routes, "owner_is_admin_or_single_user", lambda owner: who["admin"])
    monkeypatch.setattr(models, "list_models", lambda owner: [{"endpoint_id": "e", "endpoint": "L", "model": "m"}])
    app = FastAPI()
    app.include_router(routes.setup_project_thread_routes(runner=runner))
    with TestClient(app) as test_client:
        yield test_client, who, fake


def test_api_is_closed_for_others(client, setup):
    api, who, _ = client
    project = setup[1]
    chat = setup[0].store.main_chat(project["id"])
    store = setup[0].store
    document = library.add(store, project["id"], "a.txt", b"x")
    plan = setup[0].schedules.save(project["id"], task="x", repeat="daily", at="08:00", day="", zone="UTC", target="main")
    who["name"] = "other"
    base = "/api/project-threads"
    for method, path, body in (
            ("delete", f"/chats/{chat['id']}", None), ("patch", f"/chats/{chat['id']}", {"title": "x"}),
            ("get", f"/documents/{document['id']}", None), ("post", f"/projects/{project['id']}/documents?name=b.txt", None),
            ("delete", f"/projects/{project['id']}/documents?name=a.txt", None),
            ("patch", f"/schedules/{plan['id']}", {"on": False}), ("post", f"/schedules/{plan['id']}/run", None),
            ("delete", f"/schedules/{plan['id']}", None),
            ("get", f"/projects/{project['id']}", None), ("get", f"/projects/{project['id']}/log", None),
            ("patch", f"/projects/{project['id']}", {"name": "x"}), ("get", f"/chats/{chat['id']}/messages", None),
            ("post", f"/chats/{chat['id']}/messages", {"text": "x"}), ("post", f"/chats/{chat['id']}/stop", None),
            ("post", f"/projects/{project['id']}/threads", {"title": "x", "task": "x"}),
            ("post", f"/chats/{chat['id']}/merge", {"head_commit": "a" * 40})):
        assert api.request(method, base + path, json=body).status_code == 404
    who["admin"] = False
    assert api.get(base + "/projects").status_code == 403


def test_api_takes_pictures(client, setup):
    api, _, fake = client
    chat = setup[0].store.main_chat(setup[1]["id"])
    path = f"/api/project-threads/chats/{chat['id']}/messages"
    fake.script["main"] = [[{"delta": "Nice"}]]
    data = base64.b64encode(PNG).decode()
    for wrong in ({"text": ""}, {"pictures": [{"name": "x.png", "data": "no"}]},
                  {"pictures": [{"name": "x.svg", "data": base64.b64encode(b"<svg/>").decode()}]}):
        assert api.post(path, json=wrong).status_code == 400
    assert api.post(path, json={"pictures": [{"name": "x", "data": data}] * 5}).status_code == 422
    sent = api.post(path, json={"pictures": [{"name": "C:\\\\shots/../één foto.webp", "data": data}]}).json()
    [picture] = sent["meta"]["pictures"]
    assert picture["name"] == "één foto.png"
    assert api.get(f"/api/project-threads/files/{picture['id']}").content == PNG


def test_api_answers_a_question(client, setup):
    api, _, fake = client
    base = "/api/project-threads"
    fake.script["thread"] = [[call("ask_user", **CHOICE)], [{"delta": "Done"}]]
    thread = api.post(f"{base}/projects/{setup[1]['id']}/threads", json={"title": "A", "task": "b"}).json()

    def wait_for(status):
        for _ in range(200):
            chat = api.get(f"{base}/chats/{thread['id']}/messages").json()["chat"]
            if chat["status"] == status:
                return chat
            time.sleep(0.02)
        raise AssertionError(f"still {chat['status']}")

    url = f"{base}/chats/{thread['id']}/answer"
    body = {"message_id": wait_for("asking")["question"]["message_id"], "option": 0}
    assert api.post(url, json={**body, "option": 3}).status_code == 400
    assert api.post(url, json=body).json()["content"] == "Sidebar"
    assert api.post(url, json=body).status_code == 409
    assert wait_for("done")["question"] is None


def test_api_memory_and_skills(client, setup, skills):
    api, _, _ = client
    base = f"/api/project-threads/projects/{setup[1]['id']}"
    note = api.post(base + "/memory", json={"text": " Use  tabs "}).json()
    assert (note["text"], note["source"]) == ("Use tabs", "you")
    assert api.post(base + "/memory", json={"text": " "}).status_code == 400
    assert api.put(f"{base}/memory/{note['id']}", json={"text": "Use spaces"}).json()["text"] == "Use spaces"
    assert api.put(f"{base}/memory/999", json={"text": "x"}).status_code == 400
    assert api.put(base + "/skills", json={"name": "sql", "on": True}).json() == {"skills": ["sql"]}
    assert api.put(base + "/skills", json={"name": "nope", "on": True}).status_code == 404
    shown = api.get(base + "/memory").json()
    assert [(skill["name"], skill["on"]) for skill in shown["skills"]] == [("sql", True), ("notes", False)]
    api.delete(f"{base}/memory/{note['id']}")
    assert api.get(base + "/memory").json()["notes"] == []
    assert api.put(base + "/skills", json={"name": "sql", "on": False}).json() == {"skills": []}


def test_api_search_shows_the_place_of_the_text(client, setup):
    api, _, _ = client
    runner, project, _ = setup
    main = runner.store.main_chat(project["id"])["id"]
    runner.store.add_message(main, "assistant", "word " * 100 + "Needle\n" + "word " * 100)
    [found] = api.get("/api/project-threads/search", params={"q": " needle "}).json()["results"]
    assert found["text"].startswith("…") and "Needle word" in found["text"] and len(found["text"]) < 330
    assert api.get("/api/project-threads/search", params={"q": " "}).json() == {"results": []}


def test_api_thread_actions_files_and_schedules(client, setup):
    client, _, _ = client
    runner, project, _ = setup
    base, thread = "/api/project-threads", runner.store.create_thread(project["id"], "Old name")["id"]
    main = runner.store.main_chat(project["id"])["id"]
    shown = client.patch(f"{base}/chats/{thread}", json={"title": "  New   name ", "resolved": True}).json()
    assert shown["title"] == "New name" and shown["resolved"]
    assert not client.patch(f"{base}/chats/{thread}", json={"resolved": False}).json()["resolved"]
    assert client.patch(f"{base}/chats/{thread}", json={"title": " "}).status_code == 400
    assert client.patch(f"{base}/chats/{main}", json={"resolved": True}).status_code == 400
    assert client.delete(f"{base}/chats/{main}").status_code == 400
    assert client.delete(f"{base}/chats/{thread}").status_code == 200
    assert client.delete(f"{base}/chats/{thread}").status_code == 404

    documents = f"{base}/projects/{project['id']}/documents"
    added = client.post(documents, params={"name": "map/a.txt"}, content=b"hello").json()
    assert added["kind"] == "text"
    download = client.get(f"{base}/documents/{added['id']}")
    assert download.content == b"hello" and "attachment" in download.headers["content-disposition"]
    assert client.post(documents, params={"name": "../a.txt"}, content=b"x").status_code == 400
    assert client.delete(documents, params={"name": "map"}).json() == {"deleted": 1}
    assert client.get(f"{base}/documents/{added['id']}").status_code == 404

    plan = {"task": "Look", "repeat": "daily", "at": "08:00", "zone": "Europe/Brussels", "target": "thread"}
    saved = client.post(f"{base}/projects/{project['id']}/schedules", json=plan).json()
    assert client.get(f"{base}/projects/{project['id']}").json()["schedules"][0]["task"] == "Look"
    assert not client.patch(f"{base}/schedules/{saved['id']}", json={"on": False}).json()["is_on"]
    assert client.put(f"{base}/schedules/{saved['id']}", json={**plan, "at": "09:30"}).json()["at"] == "09:30"
    for wrong in ({"at": "25:00"}, {"zone": "Nowhere"}, {"task": " "}, {"repeat": "once", "day": "2020-01-01"}):
        assert client.post(f"{base}/projects/{project['id']}/schedules", json={**plan, **wrong}).status_code == 400
    assert client.delete(f"{base}/schedules/{saved['id']}").status_code == 200
    assert client.delete(f"{base}/schedules/{saved['id']}").status_code == 404


def test_api_shown_file_is_a_download_for_its_owner(client, setup):
    api, who, _ = client
    runner, project, _ = setup
    chat = runner.store.main_chat(project["id"])
    runner.store.show_file(project["id"], chat["id"], "p.html", "page", b"<script>1</script>")
    base = "/api/project-threads"
    [file] = api.get(f"{base}/projects/{project['id']}").json()["files"]
    answer = api.get(f"{base}/files/{file['id']}")
    assert answer.content == b"<script>1</script>"
    assert answer.headers["content-type"] == "application/octet-stream"
    assert answer.headers["content-disposition"].startswith("attachment")
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert api.get(f"{base}/projects/{project['id']}/usage").json() == {"usage": []}
    who["name"] = "other"
    assert api.get(f"{base}/files/{file['id']}").status_code == 404
    assert api.get(f"{base}/projects/{project['id']}/usage").status_code == 404


def test_api_page_runs_without_address_or_network(client, setup):
    api, who, _ = client
    runner, project, _ = setup
    chat = runner.store.main_chat(project["id"])
    runner.store.show_file(project["id"], chat["id"], "p.html", "page", b"<script>1</script>")
    runner.store.show_file(project["id"], chat["id"], "p.svg", "image", b"<svg/>")
    files = api.get(f"/api/project-threads/projects/{project['id']}").json()["files"]
    page, image = (f"/api/tools/project-pages/{file['id']}/render" for file in sorted(files, key=lambda item: item["name"]))
    answer = api.get(page)
    rules = answer.headers["content-security-policy"].split("; ")
    assert answer.headers["content-type"].startswith("text/html")
    assert "sandbox" in rules and "default-src 'none'" in rules and "script" not in answer.headers["content-security-policy"]
    # Only after the user pressed the button for it.
    rules = api.get(page + "?scripts=1").headers["content-security-policy"].split("; ")
    assert "sandbox allow-scripts" in rules and "default-src 'none'" in rules
    # A page of a thread that can know a key never runs them.
    runner.store.update_chat(chat["id"], home_since=1.0)
    assert api.get(page + "?scripts=1").status_code == 403 and api.get(page).status_code == 200
    assert api.get(image).status_code == 404
    who["name"] = "other"
    assert api.get(page).status_code == 404


def test_api_create_project_thread_and_merge(client, repo):
    api, _, fake = client
    base = "/api/project-threads"
    assert api.post(base + "/projects", json={"name": "X", "endpoint_id": "e", "model": "cloud"}).status_code == 400
    assert api.post(base + "/projects", json={"name": "X", "repo_path": "/"}).status_code == 400
    project = api.post(base + "/projects", json={"name": "X", "endpoint_id": "e", "model": "m"}).json()
    assert project["commands"]["mode"] == "approve"
    fake.script["thread"] = [[call("write_file", path="a.txt", content="hello\n")], [{"delta": "Made a.txt"}]]
    thread = api.post(f"{base}/projects/{project['id']}/threads", json={"title": "A", "task": "make a.txt"}).json()
    for _ in range(200):
        state = api.get(f"{base}/chats/{thread['id']}/messages").json()
        if state["chat"]["status"] == "done":
            break
        time.sleep(0.02)
    assert state["chat"]["has_changes"] and state["messages"][-1]["content"] == "Made a.txt"
    head = api.get(f"{base}/chats/{thread['id']}/changes").json()["head_commit"]
    assert state["chat"]["head_commit"] == head, "the screen draws the changes again when this is new"
    assert api.post(f"{base}/chats/{thread['id']}/merge", json={"head_commit": "0" * 40}).status_code == 409
    assert api.post(f"{base}/chats/{thread['id']}/merge", json={"head_commit": head}).status_code == 200
    with open(os.path.join(project["repo_path"], "a.txt")) as handle:
        assert handle.read() == "hello\n"


async def test_a_mark_for_left_out_text_is_never_a_task(setup):
    """The main chat sees its older call shortened, and once started a thread with that mark as the whole task."""
    from src.project_threads import context

    old = {"role": "assistant", "content": None, "tool_calls": [call("start_thread", title="Fix", task="Look at the button. " * 76)["calls"][0]]}
    old["tool_calls"][0] = {"id": "a", "type": "function", "function": {key: old["tool_calls"][0][key] for key in ("name", "arguments")}}
    copied = json.loads(context._shorten(old)["tool_calls"][0]["function"]["arguments"])
    assert copied == {"title": "Fix", "task": "[removed, 1520 characters]"}

    runner, project, fake = setup
    fake.script["main"] = [
        [call("start_thread", **copied)], [call("suggest_threads", threads=[{"title": "Fix", "why": "x", "task": copied["task"]}])],
        [{"delta": "I look it up"}]]
    main = runner.store.main_chat(project["id"])["id"]
    runner.send(main, "Do it once more")
    await settle(runner)
    answers = [message for message in runner.store.list_messages(main) if message["role"] == "tool"]
    assert [message["meta"]["ok"] for message in answers] == [False, False]
    assert "Write the whole text yourself" in answers[0]["content"]
    assert len(runner.store.list_chats(project["id"])) == 1
    assert not context.has_removed_text({"task": "Repair the text [removed, 5 characters] in context.py", "minutes": 3, "on": None})


def test_a_note_that_is_too_long_says_how_much():
    with pytest.raises(ToolError, match="412 characters, and 300 is the most.*112 characters shorter"):
        memory.clean_note("x" * 412)
