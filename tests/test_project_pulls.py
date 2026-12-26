"""Projects on GitHub: sending work, following the tests, merging, signing in and cloning."""
import asyncio
import json
import os
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.project_threads import models, pulls
from src.project_threads.git_ops import Git, GitError, OutOfStep
from src.project_threads.github import Github, GithubError, clean_repo, shorten_log
from src.project_threads.github_login import GithubLogin
from src.project_threads.runner import Runner
from src.project_threads.store import Store
from tests.test_project_threads import FakeModel, call, git, settle

KEY = "gho_" + "a" * 36


class FakeGithub:
    """GitHub in a folder: a bare repository and what the tests of each commit say."""

    def __init__(self, folder):
        self.folder, self.pulls, self.results, self.mergeable = str(folder), {}, {}, True
        self.default, self.login_error = ["Python tests", "gitleaks"], None
        self.unknown, self.comments = set(), []
        self.about = {"full_name": "me/code", "private": False, "fork": True, "default_branch": "dev",
                      "permissions": {"push": True}}

    def connect(self, key, repo=""):
        fake = self

        class Client(Github):
            def __init__(self):
                super().__init__(key, repo)
                self.git_url = fake.folder

            def login(self):
                if fake.login_error:
                    raise fake.login_error
                return "me"

            def repository(self):
                if repo in fake.unknown:
                    raise GithubError("not found", 404)
                return fake.about

            def branch_head(self, branch):
                return fake.head(branch)

            def pull(self, number):
                item = fake.pulls[number]
                return {**item, "head": {"sha": fake.head(item["branch"])}, "mergeable": fake.mergeable}

            def comments(self, number, after):
                return [item for item in fake.comments if item["at"] > after]

            def open_pull(self, branch, base, title, body):
                number = len(fake.pulls) + 1
                fake.pulls[number] = {"number": number, "branch": branch, "base": base, "title": title, "body": body,
                                      "state": "open", "merged": False}
                return fake.pulls[number]

            def close_pull(self, number):
                fake.pulls[number]["state"] = "closed"

            def merge(self, number, head, title):
                item = fake.pulls[number]
                if fake.head(item["branch"]) != head:
                    raise GithubError("changed", 409)
                tree = git(fake.folder, "merge-tree", "--write-tree", item["base"], head).splitlines()[0]
                commit = git(fake.folder, "commit-tree", tree, "-p", item["base"], "-p", head, "-m", title)
                git(fake.folder, "update-ref", f"refs/heads/{item['base']}", commit)
                item.update(state="closed", merged=True, merge_commit_sha=commit)
                return commit

            def merged_heads(self, base):
                return ["without tests", "before"]

            def checks(self, head, known_jobs=None):
                if head == "without tests":
                    return []
                states = fake.results.get(head, {})
                return [{"name": name, "state": states.get(name, "red" if name == "gitleaks" else "ok"), "note": "",
                         "jobs": [1]} for name in fake.default]

            def job_log(self, job_id):
                return "2026-12-22T21:00:00.1Z FAILED tests/test_a.py::test_b\n##[error]Process completed with exit code 1."

        return Client()

    def head(self, branch):
        return subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/heads/{branch}"], cwd=self.folder,
                              capture_output=True, text=True).stdout.strip()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A code folder that is in step with GitHub, and a project that uses it."""
    monkeypatch.setattr(models, "known_secrets", lambda: ("key-from-the-settings",))
    monkeypatch.setattr("src.secret_storage.decrypt", lambda value: value.removeprefix("enc:"))
    monkeypatch.setattr("src.secret_storage.encrypt", lambda value: "enc:" + value)
    monkeypatch.setattr(pulls, "START_WAIT_S", 0)
    repo, bare = tmp_path / "code", tmp_path / "github.git"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "custom")
    (repo / "app.py").write_text("one\ntwo\nthree\n")
    (repo / "old.txt").write_text("old\n" * 5)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "start")
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(bare))
    github, fake = FakeGithub(bare), FakeModel()
    store = Store(str(tmp_path / "data"))
    runner = Runner(store, Git(store.folder), stream=fake, context_window=lambda target: 32_000, connect=github.connect,
                    resolve_model=lambda owner, endpoint, model: models.ModelTarget("http://local", "m", {}))
    runner.done_check.works_alone = False  # tests/test_project_done_check.py looks at the list
    # The tests look at GitHub when they want to.
    monkeypatch.setattr(runner.pulls, "wake", lambda: None)
    store.save_github_login("me", "me", "enc:" + KEY)
    project = store.create_project("me", "Test", str(repo), "custom")
    return runner, project, fake, github, repo


async def linked(world, auto=True):
    runner, project, *_ = world
    await runner.pulls.link(project, "me/code")
    runner.store.update_project(project["id"], auto_merge=int(auto))
    return runner.store.get_project(project["id"])


async def work(world, project, title, *calls, answer="Done"):
    runner, _, fake, *_ = world
    fake.script["thread"] += [[item] for item in calls] + [[{"delta": answer}]]
    chat = runner.start_thread(project, title, "do it")
    await settle(runner)
    return runner.store.get_chat(chat["id"])


async def look(world, chat):
    await world[0].pulls.check(chat["id"])
    return world[0].store.get_chat(chat["id"])


async def test_green_work_becomes_a_pull_request_and_merges(world):
    runner, _, _, github, repo = world
    project = await linked(world)
    assert json.loads(project["ignored_checks"]) == ["gitleaks"]
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"),
                      call("write_file", path="a.txt", content="2\n"), answer="I made a for @someone")
    assert (chat["status"], chat["pr_state"], chat["pr_number"]) == ("done", "testing", 1)
    pull = github.pulls[1]
    assert pull["base"] == "custom" and "@someone" not in pull["body"] and "someone" in pull["body"]
    # The steps of the thread stay private, GitHub gets one commit.
    assert git(github.folder, "rev-list", "--count", f"custom..{chat['branch']}") == "1"
    chat = await look(world, chat)
    assert chat["pr_state"] == "merged" and runner.display_status(chat) == "merged"
    assert git(github.folder, "show", "custom:a.txt") == "2"
    assert (repo / "a.txt").read_text() == "2\n"
    assert not os.path.exists(runner.clone_path(chat))
    report = runner.store.list_messages(runner.store.main_chat(project["id"])["id"])[-1]
    assert report["meta"]["status"] == "merged" and "#1" in report["content"]


async def test_without_auto_merge_the_user_presses_merge(world):
    runner, _, _, github, _ = world
    project = await linked(world, auto=False)
    chat = await look(world, await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n")))
    assert chat["pr_state"] == "green" and not github.pulls[1]["merged"]
    with pytest.raises(GitError):
        await runner.merge(project, chat["id"], "0" * 40)
    assert await runner.merge(project, chat["id"], chat["head_commit"]) == github.head("custom")


async def test_red_tests_go_back_to_the_thread_two_times(world):
    runner, _, fake, github, _ = world
    project = await linked(world)
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"))
    for attempt in (1, 2):
        github.results[chat["pr_head"]] = {"Python tests": "red"}
        fake.script["thread"] += [[call("write_file", path="a.txt", content=f"try {attempt}\n")], [{"delta": "Fixed"}]]
        await look(world, chat)
        await settle(runner)
        chat = runner.store.get_chat(chat["id"])
        assert (chat["pr_state"], chat["pr_tries"], chat["pr_number"]) == ("testing", attempt, 1)
    order = [message for message in runner.store.list_messages(chat["id"]) if message["meta"].get("from") == "github"]
    assert len(order) == 2 and "FAILED tests/test_a.py::test_b" in order[0]["content"]
    github.results[chat["pr_head"]] = {"Python tests": "red"}
    chat = await look(world, chat)
    assert chat["pr_state"] == "failed" and chat["pr_failure"] == "FAILED tests/test_a.py::test_b"
    assert not runner._tasks and not github.pulls[1]["merged"]
    # A test that was only unlucky and is green later still counts.
    github.results[chat["pr_head"]] = {}
    assert (await look(world, chat))["pr_state"] == "merged"


async def test_comments_on_github_go_to_the_thread_before_it_merges(world):
    runner, _, fake, github, _ = world
    project = await linked(world)
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"))
    github.comments = [{"at": f"2026-12-23T10:00:{second:02}Z", "author": "me", "where": "a.txt line 1" if second == 1 else "",
                        "text": f"Remark {second}, not {KEY}"} for second in range(1, 12)]
    fake.script["thread"] += [[call("write_file", path="a.txt", content="2\n")], [{"delta": "Fixed"}]]
    await look(world, chat)
    await settle(runner)
    order = runner.store.list_messages(chat["id"])[-4]
    assert order["meta"]["title"] == "Comment on GitHub by me" and "me, about a.txt line 1:\nRemark 1, not" in order["content"]
    assert "Remark 10," in order["content"] and "Remark 11," not in order["content"] and KEY not in order["content"]
    chat = runner.store.get_chat(chat["id"])
    assert chat["pr_state"] == "testing" and not github.pulls[1]["merged"]

    # The rest comes next. Without a change the pull request goes on.
    fake.script["thread"] += [[{"delta": "Because of that."}]]
    await look(world, chat)
    await settle(runner)
    assert "Remark 11," in runner.store.list_messages(chat["id"])[-2]["content"]
    assert (await look(world, chat))["pr_state"] == "merged"


def test_client_reads_only_comments_of_people_of_the_repository():
    def item(login, at, association="OWNER", kind="User", moment="created_at", **more):
        return {"user": {"login": login, "type": kind}, "author_association": association, "body": login, moment: at, **more}

    answers = {
        "/repos/me/code/issues/7/comments": [item("late", "3"), item("stranger", "3", "NONE"), item("robot", "3", kind="Bot")],
        "/repos/me/code/pulls/7/comments": [item("line", "2", path="a.py", line=None, original_line=4), item("old", "1")],
        "/repos/me/code/pulls/7/reviews": [item("review", "4", "COLLABORATOR", moment="submitted_at"),
                                           {**item("empty", "4", moment="submitted_at"), "body": ""}]}
    client = Github(KEY, "me/code", transport=httpx.MockTransport(lambda request: httpx.Response(200, json=answers[request.url.path])))
    assert [(found["author"], found["where"]) for found in client.comments(7, "1")] == [
        ("line", "a.py line 4"), ("late", ""), ("review", "")]


async def test_a_thread_that_repairs_nothing_asks_the_user(world):
    runner, _, fake, github, _ = world
    project = await linked(world)
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"))
    github.results[chat["pr_head"]] = {"Python tests": "red"}
    fake.script["thread"] += [[{"delta": "Not my change"}]]
    await look(world, chat)
    await settle(runner)
    chat = runner.store.get_chat(chat["id"])
    assert chat["pr_state"] == "failed" and "changed nothing" in chat["pr_note"]


@pytest.mark.parametrize("step,why", [
    (call("delete_file", path="old.txt"), "deletes old.txt"),
    (call("write_file", path=".github/workflows/ci.yml", content="x"), "tests that run on GitHub"),
    (call("write_file", path="conftest.py", content="x"), "how tests run, in conftest.py")])
async def test_some_changes_always_wait_for_the_user(world, step, why):
    runner, *_ = world
    project = await linked(world)
    chat = await look(world, await work(world, project, "Risky", step))
    assert chat["pr_state"] == "held" and why in chat["pr_note"]
    await runner.merge(project, chat["id"], chat["head_commit"])
    assert runner.store.get_chat(chat["id"])["pr_state"] == "merged"


async def test_second_pull_request_is_tested_on_the_newest_code_and_waits_its_turn(world):
    runner, _, _, github, repo = world
    project = await linked(world)
    one, two, three = [await work(world, project, name, call("write_file", path=name, content="x\n"))
                       for name in ("one", "two", "three")]
    assert (await look(world, one))["pr_state"] == "merged"
    old = two["pr_head"]
    two = await look(world, two)
    assert two["pr_state"] == "testing" and two["pr_turn"] and two["pr_head"] != old
    three = await look(world, three)
    assert three["pr_state"] == "landing" and "#2" in three["pr_note"]
    # Only its own file counts as its change, not what came in with the newest code.
    assert [item["path"] for item in (await runner.changes(two))["files"]] == ["two"]
    assert (await look(world, two))["pr_state"] == "merged"
    assert (await look(world, three))["pr_state"] == "testing"
    assert (await look(world, three))["pr_state"] == "merged"
    assert {"one", "two", "three"} <= set(os.listdir(repo))


async def test_conflict_waits_and_the_thread_can_solve_it(world):
    runner, _, fake, github, repo = world
    project = await linked(world)
    one, two = [await work(world, project, name, call("edit_file", path="app.py", old_text="two", new_text=name))
                for name in ("first", "second")]
    await look(world, one)
    two = await look(world, two)
    assert two["pr_state"] == "conflict" and "app.py" in two["pr_note"]
    fake.script["thread"] += [[{"delta": "I do nothing"}]]
    await runner.pulls.retry(project, two["id"])
    await settle(runner)
    two = runner.store.get_chat(two["id"])
    assert two["pr_state"] == "conflict" and "not solved" in two["pr_note"]
    assert "<<<<<<<" not in git(github.folder, "show", f"{two['branch']}:app.py")
    fake.script["thread"] += [[call("write_file", path="app.py", content="one\nfirst second\nthree\n")], [{"delta": "Ok"}]]
    await runner.pulls.retry(project, two["id"])
    await settle(runner)
    two = await look(world, two)
    assert two["pr_state"] == "merged" and (repo / "app.py").read_text() == "one\nfirst second\nthree\n"


@pytest.mark.parametrize("auto", [True, False])
@pytest.mark.parametrize("checks", ["none", "wait", "red"])
async def test_a_conflict_shows_right_away_without_tests(world, monkeypatch, auto, checks):
    """GitHub starts no tests when there is a conflict, so waiting for them would never end."""
    monkeypatch.setattr(pulls, "START_WAIT_S", 60)
    runner, _, _, github, _ = world
    project = await linked(world, auto=auto)
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"))
    if checks == "none":
        github.default = []
    else:
        github.results[chat["pr_head"]] = {"Python tests": checks}
    github.mergeable = False
    chat = await look(world, chat)
    assert chat["pr_state"] == "conflict" and chat["pr_state"] in pulls.RETRY and "custom" in chat["pr_note"]
    # GitHub works it out again each time custom changes. The button stays until there is an answer.
    github.mergeable = None
    assert (await look(world, chat))["pr_state"] == "conflict"
    github.mergeable = True
    assert (await look(world, chat))["pr_state"] == "testing"


async def test_the_files_of_a_conflict_stay_in_the_note(world):
    runner, _, _, github, _ = world
    project = await linked(world)
    one, two = [await work(world, project, name, call("edit_file", path="app.py", old_text="two", new_text=name))
                for name in ("first", "second")]
    await look(world, one)
    assert "app.py" in (await look(world, two))["pr_note"]
    github.mergeable = False
    two = await look(world, two)
    assert two["pr_state"] == "conflict" and "app.py" in two["pr_note"]


async def test_secrets_never_reach_github(world):
    runner, _, fake, github, _ = world
    project = await linked(world)
    for secret in ("sk-" + "b" * 30, "key-from-the-settings", KEY):
        chat = await work(world, project, "Leak", call("write_file", path="a.txt", content=f"x = '{secret}'\n"))
        assert chat["pr_state"] == "blocked" and "a.txt" in chat["pr_note"] and secret not in chat["pr_note"]
        assert not github.head(chat["branch"]) and not github.pulls
    # Taken out again: also the step in between may not become public.
    fake.script["thread"] += [[call("write_file", path="a.txt", content="x = 1\n")], [{"delta": "Ok"}]]
    runner.send(chat["id"], "take it out")
    await settle(runner)
    assert runner.store.get_chat(chat["id"])["pr_state"] == "testing"
    assert KEY not in git(github.folder, "log", "-p", "--all")


async def test_commits_that_are_only_local_are_not_sent_along(world):
    _, _, _, github, repo = world
    project = await linked(world)
    (repo / "private.txt").write_text("x")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "mine")
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"))
    assert chat["pr_state"] == "blocked" and "not on GitHub yet" in chat["pr_note"]
    assert chat["pr_problem"] == "folder"
    assert not github.head(chat["branch"])


def own_commit(repo, name="private.txt", text="x\n"):
    (repo / name).write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", f"Mine: {name}")


@pytest.mark.parametrize("send", (False, True))
async def test_own_work_is_set_aside_and_the_thread_goes_on(world, send):
    runner, _, _, github, repo = world
    project = await linked(world, auto=False)
    own_commit(repo)
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"))
    assert chat["pr_state"] == "blocked"
    old = git(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text("one\ntwo\nthree\nnot committed\n")
    (repo / "loose.txt").write_text("git does not know this")
    found = await runner.pulls.own_work(project)
    assert [item["title"] for item in found["commits"]] == ["Mine: private.txt"]
    assert found["files"] == 2 and found["changed"] == ["app.py"]

    name = await runner.pulls.solve(project, send)
    assert git(repo, "rev-parse", "HEAD") == github.head("custom") and not (repo / "private.txt").exists()
    assert not git(repo, "status", "--porcelain", "--untracked-files=no")
    assert (repo / "loose.txt").exists()
    kept = git(repo, "log", "--format=%H", name).split()
    assert old in kept and git(repo, "show", f"{name}:private.txt") == "x"
    assert "not committed" in git(repo, "show", f"{name}:app.py") + git(repo, "show", "custom:app.py")

    chat = await look(world, chat)
    assert chat["pr_state"] == "green" and chat["pr_problem"] == ""
    assert git(github.folder, "diff", "--name-only", "custom", chat["branch"]) == "a.txt"
    own = [item for item in runner.store.list_chats(project["id"]) if item["title"].startswith("Own work")]
    assert len(own) == int(send) and len(github.pulls) == 1 + int(send)
    if send:
        assert set(git(github.folder, "diff", "--name-only", "custom", own[0]["branch"]).split()) == {"private.txt", "app.py"}
        assert "Mine: private.txt" in next(item for item in github.pulls.values() if item["branch"] == own[0]["branch"])["body"]
    assert not runner.store.get_project(project["id"])["github_note"]


async def test_two_projects_can_share_a_code_folder(world):
    runner, project, _, github, repo = world
    first = await linked(world)
    second = runner.store.create_project("me", "Second", str(repo), "custom")
    await runner.pulls.link(second, "me/code")
    runner.store.update_project(second["id"], auto_merge=1)
    second = runner.store.get_project(second["id"])
    # The same title and the same file, in both projects at once.
    one = await work(world, first, "Same", call("edit_file", path="app.py", old_text="one", new_text="1"))
    two = await work(world, second, "Same", call("edit_file", path="app.py", old_text="three", new_text="3"))
    assert one["branch"] != two["branch"] and runner.clone_path(one) != runner.clone_path(two)
    assert (await look(world, one))["pr_state"] == "merged"
    assert (await look(world, two))["pr_state"] == "testing"  # once more, with the work of the first project
    assert (await look(world, two))["pr_state"] == "merged"
    assert (repo / "app.py").read_text() == "1\ntwo\n3\n"

    # Own work in the folder stops both, and is solved for both at once.
    own_commit(repo)
    blocked = [await work(world, item, "More", call("write_file", path=f"{index}.txt", content="x\n"))
               for index, item in enumerate((first, second))]
    assert [chat["pr_problem"] for chat in blocked] == ["folder", "folder"]
    runner.pulls._tell(second, OutOfStep("out of step"))
    await runner.pulls.solve(first, False)
    assert [runner.store.get_chat(chat["id"])["pr_state"] for chat in blocked] == ["testing", "testing"]
    assert not runner.store.get_project(second["id"])["github_note"]


async def test_own_work_with_a_conflict_or_a_key_stays_with_the_user(world):
    runner, _, _, github, repo = world
    project = await linked(world, auto=False)
    own_commit(repo, "app.py", "mine\ntwo\nthree\n")
    own_commit(repo, "key.txt", KEY)
    chat = await work(world, project, "Change app", call("write_file", path="app.py", content="thread\ntwo\nthree\n"))
    name = await runner.pulls.solve(project, True)
    chat = runner.store.get_chat(chat["id"])
    assert chat["pr_state"] == "conflict" and "app.py" in chat["pr_note"]
    own = next(item for item in runner.store.list_chats(project["id"]) if item["title"].startswith("Own work"))
    assert own["pr_state"] == "blocked" and "password or key" in own["pr_note"] and own["pr_problem"] == ""
    assert not github.pulls and KEY in git(repo, "show", f"{name}:key.txt")


async def test_setting_aside_changes_nothing_when_it_cannot_finish(world):
    runner, _, _, github, repo = world
    project = await linked(world)
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"))
    own_commit(repo)
    await look(world, chat)
    assert runner.store.get_project(project["id"])["github_problem"] == "folder"
    (repo / "a.txt").write_text("in the way, and git does not know it")
    (repo / "app.py").write_text("busy\n")
    old = git(repo, "rev-parse", "HEAD")
    with pytest.raises(GitError):
        await runner.pulls.solve(project, False)
    assert git(repo, "rev-parse", "HEAD") == old and git(repo, "branch", "--list", "own-work*") == ""
    assert (repo / "a.txt").read_text().startswith("in the way") and (repo / "app.py").read_text() == "busy\n"
    assert git(repo, "status", "--porcelain") == "M app.py\n?? a.txt"


async def test_signing_in_again_clears_the_message(world):
    runner, *_ = world
    project = await linked(world)
    runner.pulls._tell(project, GithubError("refused", 401))
    assert runner.store.get_project(project["id"])["github_problem"] == "login"
    runner.store.save_github_login("me", "me", "enc:" + KEY)
    assert runner.store.get_project(project["id"])["github_note"] == ""


async def test_uncommitted_work_in_the_code_folder_is_left_alone(world):
    runner, _, _, _, repo = world
    project = await linked(world)
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"))
    (repo / "app.py").write_text("busy\n")
    assert (await look(world, chat))["pr_state"] == "merged"
    assert (repo / "app.py").read_text() == "busy\n" and not (repo / "a.txt").exists()
    assert "not up to date" in runner.store.get_project(project["id"])["github_note"]
    git(repo, "checkout", "-q", "app.py")
    await runner.pulls.sync_before_copy(project)
    assert (repo / "a.txt").exists() and not runner.store.get_project(project["id"])["github_note"]


def on_github(github, tmp_path, name, text="new\n"):
    """Someone else sends a change to GitHub."""
    other = tmp_path / f"other-{name}"
    git(tmp_path, "clone", "-q", "-b", "custom", github.folder, str(other))
    own_commit(other, name, text)
    git(other, "push", "-q", "origin", "custom")


def system_text(fake, kind):
    return next(messages for asked, messages, _ in reversed(fake.requests) if asked == kind)[0]["content"]


async def test_a_thread_has_the_newest_code_when_the_folder_cannot_follow(world, tmp_path):
    runner, _, fake, github, repo = world
    project = await linked(world)
    on_github(github, tmp_path, "progress.js")
    (repo / "app.py").write_text("busy, and not committed\n")
    chat = await work(world, project, "Change it", call("edit_file", path="progress.js", old_text="new", new_text="newer"))
    assert chat["pr_state"] == "testing" and "can be old" not in system_text(fake, "thread")
    assert (repo / "app.py").read_text().startswith("busy") and not (repo / "progress.js").exists()
    git(repo, "checkout", "-q", "app.py")
    own_commit(repo)
    chat = await work(world, project, "Once more", call("edit_file", path="progress.js", old_text="new", new_text="newest"))
    assert chat["pr_state"] == "testing" and "also has commits that are not on GitHub" in system_text(fake, "thread")
    assert git(github.folder, "diff", "--name-only", "custom", chat["branch"]) == "progress.js"
    assert runner.store.get_project(project["id"])["github_problem"] == "folder" and (repo / "private.txt").exists()


async def test_a_thread_knows_when_its_code_can_be_old(world, monkeypatch):
    runner, _, fake, _, repo = world
    project = await linked(world)
    await work(world, project, "Look", answer="Nothing to do")
    assert "can be old" not in system_text(fake, "thread")

    def offline(*args):
        raise GitError("Could not resolve host")

    monkeypatch.setattr(runner.git, "fetch_commit", offline)
    chat = await work(world, project, "Look again", answer="Nothing to do")
    today = git(repo, "log", "-1", "--format=%cs")
    assert "can be old" in chat["code_note"] and "Could not resolve host" in chat["code_note"] and today in chat["code_note"]
    assert chat["code_note"] in system_text(fake, "thread")
    runner.store.update_code(project, github_repo="")
    assert not (await work(world, runner.store.get_project(project["id"]), "Only here", answer="Ok"))["code_note"]
    git(repo, "remote", "add", "origin", "https://github.com/me/code")
    assert "not linked to GitHub" in (await work(world, runner.store.get_project(project["id"]), "Not linked", answer="Ok"))["code_note"]


async def test_the_main_chat_reads_the_newest_code(world, tmp_path, monkeypatch):
    runner, _, fake, github, repo = world
    project = await linked(world)
    main = runner.store.main_chat(project["id"])["id"]
    fetched, fetch = [], runner.git.fetch_commit
    monkeypatch.setattr(runner.git, "fetch_commit", lambda *args: fetched.append(args) or fetch(*args))

    async def ask():
        fake.script["main"] = [[{"delta": "Fine"}]]
        runner.send(main, "How long does it take?")
        await settle(runner)
        return system_text(fake, "main")

    on_github(github, tmp_path, "progress.js")
    assert "can be old" not in await ask() and (repo / "progress.js").exists()
    on_github(github, tmp_path, "more.js")
    await ask()
    assert len(fetched) == 1 and not (repo / "more.js").exists()  # not before every answer
    monkeypatch.setattr(pulls, "FRESH_S", 0)
    own_commit(repo)
    text = await ask()
    assert "each have their own commits" in text and "A new thread does get the newest code" in text
    monkeypatch.setattr(pulls, "FRESH_WAIT_S", 0.1)
    monkeypatch.setattr(runner.git, "fetch_commit", lambda *args: time.sleep(1) or fetch(*args))
    assert "did not answer in time" in await ask()
    await asyncio.wait(runner.pulls._syncing)


async def test_own_commits_on_top_of_the_newest_code_are_not_old(world):
    runner, _, fake, _, repo = world
    project = await linked(world)
    own_commit(repo)
    chat = await work(world, project, "Read it", answer="Ok")
    assert not chat["code_note"] and chat["base_commit"] == git(repo, "rev-parse", "HEAD")


async def test_changes_on_github_are_noticed(world):
    runner, _, _, github, _ = world
    project = await linked(world, auto=False)
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"))
    await runner.pulls.close(project, chat["id"])
    assert (await look(world, chat))["pr_state"] == "closed"
    await runner.pulls.retry(project, chat["id"])
    chat = runner.store.get_chat(chat["id"])
    assert (chat["pr_state"], chat["pr_number"]) == ("testing", 2)
    github.connect(KEY, "me/code").merge(2, chat["pr_head"], "by hand")
    assert (await look(world, chat))["pr_state"] == "merged"
    # New work after a merge gets a new branch and a new pull request.
    runner.start_thread
    world[2].script["thread"] += [[call("write_file", path="b.txt", content="1\n")], [{"delta": "Ok"}]]
    runner.send(chat["id"], "and b")
    await settle(runner)
    again = runner.store.get_chat(chat["id"])
    assert again["branch"] != chat["branch"] and (again["pr_state"], again["pr_number"]) == ("testing", 3)


def update_branch(github, tmp_path, branch, way):
    """The button "Update branch" on GitHub. It merges the newest custom into the branch, or puts the work on top of it."""
    other = tmp_path / f"update-{way}"
    git(tmp_path, "clone", "-q", "-b", branch, github.folder, str(other))
    git(other, way, "-q", "origin/custom")
    git(other, "push", "-q", "--force", "origin", branch)


@pytest.mark.parametrize("was_stuck", [False, True])
@pytest.mark.parametrize("way", ["merge", "rebase"])
async def test_a_branch_that_github_brought_up_to_date_goes_on(world, tmp_path, way, was_stuck):
    runner, _, fake, github, _ = world
    project = await linked(world, auto=False)
    chat = await look(world, await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n")))
    on_github(github, tmp_path, "news.txt")
    update_branch(github, tmp_path, chat["branch"], way)
    if was_stuck:
        runner.store.update_chat(chat["id"], pr_state="blocked", pr_note="Someone else changed this branch on GitHub.")
        await runner.pulls.retry(project, chat["id"])
        chat = runner.store.get_chat(chat["id"])
    else:
        chat = await look(world, chat)
    assert chat["pr_state"] == "testing" and chat["pr_head"] == chat["head_commit"] == github.head(chat["branch"])
    assert [item["path"] for item in (await runner.changes(chat))["files"]] == ["a.txt"]

    fake.script["thread"] += [[call("write_file", path="a.txt", content="2\n")], [{"delta": "Ok"}]]
    runner.send(chat["id"], "make it 2")
    await settle(runner)
    chat = await look(world, chat)
    assert chat["pr_state"] == "green"
    assert await runner.merge(project, chat["id"], chat["head_commit"])
    assert git(github.folder, "show", "custom:a.txt") == "2" and git(github.folder, "show", "custom:news.txt") == "new"


async def test_github_can_bring_a_branch_up_to_date_while_the_thread_works(world, tmp_path):
    runner, _, fake, github, repo = world
    project = await linked(world)
    chat = await work(world, project, "Second", call("edit_file", path="app.py", old_text="two", new_text="second"))
    on_github(github, tmp_path, "old.txt", "news\n")
    update_branch(github, tmp_path, chat["branch"], "merge")
    fake.script["thread"] += [[call("write_file", path="old.txt", content="mine\n")], [{"delta": "Ok"}]]
    runner.send(chat["id"], "and the old file")
    await settle(runner)
    chat = runner.store.get_chat(chat["id"])
    assert chat["pr_state"] == "conflict" and "old.txt" in chat["pr_note"]
    fake.script["thread"] += [[call("write_file", path="old.txt", content="news and mine\n")], [{"delta": "Ok"}]]
    await runner.pulls.retry(project, chat["id"])
    await settle(runner)
    assert (await look(world, chat))["pr_state"] == "merged"
    assert (repo / "old.txt").read_text() == "news and mine\n" and "second" in (repo / "app.py").read_text()


async def test_work_of_someone_else_on_the_branch_is_never_undone(world, tmp_path):
    runner, _, _, github, repo = world
    project = await linked(world, auto=False)
    chat = await look(world, await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n")))
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", "-b", chat["branch"], github.folder, str(other))
    own_commit(other, "b.txt")
    git(other, "push", "-q", "origin", chat["branch"])
    theirs = github.head(chat["branch"])
    chat = await look(world, chat)
    for _ in range(2):
        assert chat["pr_state"] == "blocked" and "Someone else" in chat["pr_note"]
        await runner.pulls.retry(project, chat["id"])
        chat = await look(world, chat)
    assert github.head(chat["branch"]) == theirs
    # The way out is on GitHub, so that is still followed.
    assert [item["id"] for item in runner.store.watched_pulls()] == [chat["id"]]
    github.connect(KEY, "me/code").merge(1, theirs, "by hand")
    chat = await look(world, chat)
    assert chat["pr_state"] == "merged" and (repo / "b.txt").exists() and not runner.store.watched_pulls()


async def test_no_tests_on_github_asks_the_user(world):
    runner, _, _, github, _ = world
    project = await linked(world)
    github.default = []
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"))
    assert (await look(world, chat))["pr_state"] == "testing"
    runner.store.update_chat(chat["id"], pr_since=1)
    chat = await look(world, chat)
    assert chat["pr_state"] == "held" and "No tests" in chat["pr_note"]


async def test_link_refuses_a_branch_of_the_makers_and_someone_elses_repository(world):
    runner, project, _, github, _ = world
    github.about["permissions"] = {"push": False}
    with pytest.raises(GithubError, match="may not write"):
        await runner.pulls.link(project, "me/code")
    github.about["permissions"] = {"push": True}
    for branch in ("main", "dev"):
        with pytest.raises(GithubError, match="belongs to the makers"):
            await runner.pulls.link({**project, "base_branch": branch}, "me/code")
    assert not runner.store.get_project(project["id"])["github_repo"]


async def test_the_watcher_merges_by_itself_and_stops(world, monkeypatch):
    runner, *_ = world
    monkeypatch.undo()
    monkeypatch.setattr(models, "known_secrets", lambda: ())
    monkeypatch.setattr("src.secret_storage.decrypt", lambda value: value.removeprefix("enc:"))
    monkeypatch.setattr(pulls, "START_WAIT_S", 0)
    monkeypatch.setattr(pulls, "BUSY_POLL_S", 0.05)
    project = await linked(world)
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"))
    await asyncio.wait_for(runner.pulls._watcher, 10)
    assert runner.store.get_chat(chat["id"])["pr_state"] == "merged"


# The client

def test_merged_pull_requests_come_newest_first():
    pulls_there = [{"merged_at": merged, "head": {"sha": sha}} for sha, merged in
                   (("old", "2026-12-21T10:00:00Z"), ("closed", None), ("new", "2026-12-22T10:00:00Z"))]
    github = Github(KEY, "me/code", transport=httpx.MockTransport(lambda request: httpx.Response(200, json=pulls_there)))
    assert github.merged_heads("custom") == ["new", "old"]


def test_client_groups_tests_and_uses_the_newest_run():
    def answer(request):
        assert request.headers["authorization"] == f"Bearer {KEY}"
        if request.url.path.endswith("/actions/runs"):
            run = {"event": "pull_request", "updated_at": "x", "status": "completed", "conclusion": "success"}
            return httpx.Response(200, json={"workflow_runs": [
                {**run, "id": 1, "workflow_id": 1, "run_number": 1, "name": "CI"},
                {**run, "id": 2, "workflow_id": 1, "run_number": 2, "name": "CI"},
                {**run, "id": 3, "workflow_id": 2, "run_number": 1, "name": "PR checks", "conclusion": "startup_failure"}]})
        jobs = {"2": [("Python (1/2)", "completed", "success"), ("Python (2/2)", "in_progress", None),
                      ("audit (advisory)", "completed", "failure"), ("gate", "completed", "skipped")]}
        return httpx.Response(200, json={"jobs": [
            {"id": index, "name": name, "status": status, "conclusion": conclusion}
            for index, (name, status, conclusion) in enumerate(jobs.get(request.url.path.split("/")[-2], []), 1)]})

    checks = Github(KEY, "me/code", transport=httpx.MockTransport(answer)).checks("a" * 40)
    assert [(check["name"], check["state"], check["note"]) for check in checks] == [
        ("audit (advisory)", "red", ""), ("gate", "skip", ""), ("PR checks", "red", ""), ("Python", "wait", "1 of 2")]


def test_client_errors_are_readable_and_hold_no_key():
    def client(status, **headers):
        return Github(KEY, "me/code", transport=httpx.MockTransport(
            lambda request: httpx.Response(status, json={"message": "no"}, headers=headers)))

    for status, text in ((401, "Sign in again"), (403, "may not do this"), (404, "was not found")):
        with pytest.raises(GithubError, match=text) as caught:
            client(status).repository()
        assert KEY not in str(caught.value)
    with pytest.raises(GithubError, match="wait a while"):
        client(403, **{"x-ratelimit-remaining": "0"}).repository()
    assert client(404).branch_head("x") == ""
    assert KEY not in repr(client(200)) and Github("", "me/code").git_config() == {}


def test_repository_names():
    for text in ("me/code", "https://github.com/me/code", "github.com/me/code.git", "https://www.github.com/me/code/",
                 "git@github.com:me/code.git", "ssh://git@github.com/me/code", "https://x:y@github.com/me/code.git"):
        assert clean_repo(text) == "me/code"
    for text in ("", "code", "https://evil.example/me/code", "me/code/tree/main", "--upload-pack=x/y z"):
        with pytest.raises(GithubError):
            clean_repo(text)


def test_log_is_cut_to_the_failure():
    log = "\n".join(["2026-12-22T21:00:00.1Z noise"] * 500 + [
        "2026-12-22T21:00:00.1Z ===== FAILURES =====", "2026-12-22T21:00:00.1Z \x1b[31mE   assert 1 == 2\x1b[0m",
        "2026-12-22T21:00:00.1Z FAILED tests/a.py::b - assert", "2026-12-22T21:00:00.1Z ##[error]Process completed with 1",
        "2026-12-22T21:00:00.1Z Post job cleanup"])
    text, summary = shorten_log(log)
    assert text.startswith("===== FAILURES") and "\x1b" not in text and "cleanup" not in text
    assert summary == "FAILED tests/a.py::b - assert"


def test_key_is_not_in_the_command_and_only_for_github(tmp_path, monkeypatch):
    seen = []
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda command, **options: seen.append((command, options["env"])) or real(
        ["true"], capture_output=True, text=True))
    Git(str(tmp_path)).push_commit(str(tmp_path), "https://github.com/me/code.git", Github(KEY).git_config(), "a" * 40, "b")
    command, env = seen[0]
    assert KEY not in " ".join(command) and env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert env["GIT_ALLOW_PROTOCOL"] == "https" and "credential.helper=" in command and "--force" not in command


# Signing in

FAKE_GH = """#!/bin/sh
if [ "$2" = token ]; then cat "$GH_CONFIG_DIR/key"; exit 0; fi
echo "! First copy your one-time code: AB12-CD34"
echo "Open this URL to continue in your web browser: https://github.com/login/device"
%s
"""


@pytest.fixture
def signing(tmp_path, world, monkeypatch):
    store = Store(str(tmp_path / "login"))
    monkeypatch.setattr("shutil.which", lambda name: None)

    def make(rest):
        os.makedirs(os.path.join(store.folder, "bin"), exist_ok=True)
        path = os.path.join(store.folder, "bin", "gh")
        with open(path, "w") as handle:
            handle.write(FAKE_GH % rest)
        os.chmod(path, 0o755)
        return GithubLogin(store, world[3].connect), store
    return make


async def test_signing_in_keeps_only_an_encrypted_login(signing):
    login, store = signing(f'sleep 0.3; echo {KEY} > "$GH_CONFIG_DIR/key"')
    state = await login.start("me")
    assert state["code"] == "AB12-CD34" and state["login"] == ""
    await asyncio.wait_for(login._open["me"]["task"], 10)
    assert login.state("me")["login"] == "me" and login.state("me")["code"] == ""
    assert store.github_login("me")["secret"] == "enc:" + KEY
    assert not [name for name in os.listdir(store.folder) if name.startswith("gh-")]


async def test_signing_in_asks_for_a_login_that_does_not_end(signing):
    login, _ = signing(f'grep -q "expiring_credentials: disabled" "$GH_CONFIG_DIR/config.yml" || exit 1\n'
                       f'echo {KEY} > "$GH_CONFIG_DIR/key"')
    await login.start("me")
    await asyncio.wait_for(login._open["me"]["task"], 10)
    assert login.state("me")["login"] == "me"


async def test_a_refused_login_is_not_shown_as_signed_in(signing, world):
    login, store = signing("sleep 60")
    store.save_github_login("me", "me", "enc:" + KEY)
    assert (await login.check("me"))["login"] == "me"
    world[3].login_error = GithubError("GitHub could not be reached")
    assert (await login.check("me"))["login"] == "me"
    world[3].login_error = GithubError("refused", 401)
    state = await login.check("me")
    assert state["login"] == "" and "Sign in again" in state["error"]
    # The new code shows while the old login is still there.
    await login.start("me")
    state = await login.check("me")
    assert state["code"] == "AB12-CD34" and state["login"] == "" and state["error"] == ""
    await login.cancel("me")


async def test_signing_in_can_fail_or_be_cancelled(signing):
    login, store = signing("echo denied; exit 1")
    await login.start("me")
    await asyncio.wait_for(login._open["me"]["task"], 10)
    assert "denied" in login.state("me")["error"]
    login, store = signing("sleep 60")
    await login.start("me")
    await login.cancel("me")
    assert login.state("me")["code"] == "" and store.github_login("me") is None
    assert not [name for name in os.listdir(store.folder) if name.startswith("gh-")]


# The API

@pytest.fixture
def client(world, tmp_path, monkeypatch):
    import routes.project_thread_routes as routes
    who = {"name": "me"}
    shared = tmp_path / "projects"
    shared.mkdir()
    monkeypatch.setenv("ODYSSEUS_HOST_WORKSPACE_MOUNT", str(shared))
    monkeypatch.setattr(routes, "require_user", lambda request: who["name"])
    monkeypatch.setattr(routes, "owner_is_admin_or_single_user", lambda owner: True)
    app = FastAPI()
    app.include_router(routes.setup_project_thread_routes(runner=world[0]))
    with TestClient(app) as api:
        yield api, who, shared


def test_api_clones_a_link_and_connects_it(client, world):
    api, _, shared = client
    base = "/api/project-threads"
    found = api.get(base + "/github/branches", params={"repo": "https://github.com/me/code"}).json()
    assert found == {"repo": "me/code", "branches": ["custom"], "default": "custom", "folder": str(shared / "code"),
                     "exists": False}
    body = {"name": "X", "repo_path": "https://github.com/me/code", "branch": "custom"}
    project = api.post(base + "/projects", json=body).json()
    assert (project["repo_path"], project["base_branch"]) == (str(shared / "code"), "custom")
    assert project["github_repo"] == "me/code" and project["github_public"] and not project["auto_merge"]
    assert (shared / "code" / "app.py").exists()
    assert KEY not in (shared / "code" / ".git" / "config").read_text()
    assert api.post(base + "/projects", json={**body, "branch": "nope"}).status_code == 400


def test_api_never_overwrites_a_folder(client, world):
    api, _, shared = client
    folder = shared / "code"
    folder.mkdir()
    (folder / "mine.txt").write_text("mine")
    body = {"name": "X", "repo_path": "https://github.com/me/code"}
    answer = api.post("/api/project-threads/projects", json=body)
    assert answer.status_code == 400 and (folder / "mine.txt").read_text() == "mine"
    git(folder, "init", "-q", "-b", "custom")
    git(folder, "add", ".")
    git(folder, "commit", "-qm", "x")
    assert "something else" in api.post("/api/project-threads/projects", json=body).json()["detail"]
    git(folder, "remote", "add", "origin", "git@github.com:Me/Code.git")
    assert api.post("/api/project-threads/projects", json=body).json()["repo_path"] == str(folder)


def test_api_connects_a_folder_to_its_own_repository(client, world):
    api, who, shared = client
    base = "/api/project-threads/projects"

    def folder(name, **remotes):
        path = shared / name
        path.mkdir()
        (path / "x").write_text("x")
        git(path, "init", "-q", "-b", "custom")
        git(path, "add", ".")
        git(path, "commit", "-qm", "x")
        for remote, address in remotes.items():
            git(path, "remote", "add", remote, address)
        return str(path)

    def create(path):
        return api.post(base, json={"name": "X", "repo_path": path}).json()

    # The makers' repository comes first, but the user may not write to it.
    world[3].unknown = {"makers/code"}
    both = {"origin": "https://github.com/makers/code.git", "fork": "git@github.com:me/code.git"}
    project = create(folder("both", **both))
    assert project["github_repo"] == "me/code" and project["github_note"] == ""
    assert api.get(f"{base}/{project['id']}/github").json() == {"repositories": ["makers/code", "me/code"], "no_code": False}
    git(shared / "both", "config", "branch.custom.remote", "fork")
    assert api.get(f"{base}/{project['id']}/github").json() == {"repositories": ["me/code", "makers/code"], "no_code": False}
    # Nothing to connect to is no problem and gives no message.
    for path in (folder("other", origin="https://gitlab.example/me/code.git"),
                 folder("theirs", origin="https://github.com/makers/code"), folder("alone")):
        project = create(path)
        assert project["github_repo"] == "" and project["github_note"] == ""
    who["name"] = "other"
    assert api.get(f"{base}/{project['id']}/github").status_code == 404


def test_api_gives_a_project_without_code_the_folder_of_the_repository(client, world):
    api, _, shared = client
    base, github = "/api/project-threads/projects", world[3]
    git(github.folder, "branch", "dev", "custom")

    def create(**fields):
        return api.post(base, json={"name": "X", **fields}).json()

    empty = create()
    link = f"{base}/{empty['id']}/github"
    assert empty["base_branch"] == "main" and api.get(link).json() == {"repositories": [], "no_code": True}
    # The branch of the makers is refused before anything is cloned.
    answer = api.post(link, json={"repo": "me/code", "branch": "dev"})
    assert answer.status_code == 400 and "belongs to the makers" in answer.json()["detail"]
    assert not os.listdir(shared)
    project = api.post(link, json={"repo": "me/code", "branch": "custom"}).json()
    assert (project["repo_path"], project["base_branch"], project["github_repo"]) == (str(shared / "code"), "custom", "me/code")
    # A second one finds the folder that is there, and its branch.
    git(shared / "code", "remote", "set-url", "origin", "https://github.com/me/code.git")
    found = api.get("/api/project-threads/github/branches", params={"repo": "me/code"}).json()
    assert found["default"] == "custom" and found["exists"]
    second = create()
    project = api.post(f"{base}/{second['id']}/github", json={"repo": "me/code"}).json()
    assert (project["repo_path"], project["base_branch"]) == (str(shared / "code"), "custom")
    assert api.get(f"{base}/{second['id']}/github").json()["no_code"] is False


def test_api_orders_projects(client, world):
    api, who, _ = client
    base = "/api/project-threads/projects"
    first = world[1]["id"]
    second, third = [api.post(base, json={"name": name}).json()["id"] for name in ("Second", "Third")]

    def order():
        return [item["id"] for item in api.get(base).json()["projects"]]

    assert order() == [third, second, first]  # the last used one on top, until the user moves one
    answer = api.put(base + "/order", json={"ids": [first, "unknown", third]}).json()
    assert [item["id"] for item in answer["projects"]] == order() == [first, third, second]
    api.patch(f"{base}/{second}", json={"name": "Used"})
    assert order() == [first, third, second]
    new = api.post(base, json={"name": "New"}).json()["id"]
    assert order() == [new, first, third, second]
    who["name"] = "other"
    api.put(base + "/order", json={"ids": [second, first]})
    who["name"] = "me"
    assert order() == [new, first, third, second]


async def test_a_deleted_project_is_gone_and_the_code_stays(world):
    runner, _, fake, github, repo = world
    project = await linked(world, auto=False)
    other = runner.store.create_project("me", "Other", str(repo), "custom")
    kept = runner.start_thread(other, "Stays", "do it")
    await settle(runner)
    chat = await work(world, project, "Make a", call("write_file", path="a.txt", content="1\n"))
    runner.store.show_file(project["id"], chat["id"], "a.html", "page", b"x")
    shown = runner.store.shown_path(runner.store.list_shown_files(project["id"])[0]["id"])
    before = git(repo, "rev-parse", "HEAD")
    busy = runner.start_thread(project, "Busy", "do it")
    assert busy["id"] in runner._tasks
    await runner.delete_project(project)
    store = runner.store
    assert store.get_project(project["id"]) is None and store.get_chat(chat["id"]) is None and not runner._tasks
    assert not store.list_messages(chat["id"]) and not store.list_log(project["id"]) and not store.usage(project["id"])
    assert not os.path.exists(shown) and not os.path.exists(os.path.join(store.folder, "threads", project["id"]))
    assert git(repo, "rev-parse", "HEAD") == before and (repo / "app.py").exists()
    assert github.pulls[1]["state"] == "open" and github.head(chat["branch"])
    assert store.get_chat(kept["id"]) and store.list_messages(kept["id"])
    await runner.pulls.check(chat["id"])  # a look that was already waiting


def test_api_deletes_a_project(client, world):
    api, who, _ = client
    base, store = "/api/project-threads/projects", world[0].store
    empty = api.post(base, json={"name": "Empty"}).json()["id"]
    used = api.post(base, json={"name": "Used"}).json()["id"]
    folders = [Path(store.folder, "repos", item) for item in (empty, used)]
    (folders[1] / "mine.txt").write_text("mine")
    who["name"] = "other"
    assert api.delete(f"{base}/{empty}").status_code == 404
    who["name"] = "me"
    assert [api.delete(f"{base}/{item}").status_code for item in (empty, used)] == [200, 200]
    assert not folders[0].exists() and (folders[1] / "mine.txt").exists()
    assert api.get(f"{base}/{empty}").status_code == 404


def test_api_does_not_connect_other_code(client, world):
    api, _, shared = client
    base, runner = "/api/project-threads/projects", world[0]
    empty = api.post(base, json={"name": "X"}).json()
    folder = os.path.join(runner.store.folder, "repos", empty["id"])
    Path(folder, "mine.txt").write_text("mine")
    git(folder, "add", ".")
    git(folder, "commit", "-qm", "mine")
    git(folder, "branch", "-m", "custom")
    runner.store.move_project(empty["id"], folder, "custom")
    answer = api.post(f"{base}/{empty['id']}/github", json={"repo": "me/code", "branch": "custom"})
    assert answer.status_code == 400 and "holds something else" in answer.json()["detail"]
    assert api.get(f"{base}/{empty['id']}").json()["project"]["repo_path"].endswith(empty["id"])


def test_api_solves_own_work(client, world):
    api, who, _ = client
    runner, project, _, github, repo = world
    base = f"/api/project-threads/projects/{project['id']}"
    assert api.get(base + "/own-work").status_code == 409  # no repository is connected yet
    api.post(base + "/github", json={"repo": "me/code"})
    assert api.get(base + "/own-work").json() == {"commits": [], "files": 0, "changed": []}
    assert api.post(base + "/own-work", json={}).json() == {"branch": ""}
    own_commit(repo)
    assert api.get(base + "/own-work").json()["commits"][0]["title"] == "Mine: private.txt"
    who["name"] = "other"
    assert api.get(base + "/own-work").status_code == 404
    assert api.post(base + "/own-work", json={"send": True}).status_code == 404
    who["name"] = "me"
    name = api.post(base + "/own-work", json={"send": False}).json()["branch"]
    assert git(repo, "show", f"{name}:private.txt") == "x" and git(repo, "rev-parse", "HEAD") == github.head("custom")


def test_api_rules_and_owner(client, world):
    api, who, _ = client
    runner, project, *_ = world
    base = f"/api/project-threads/projects/{project['id']}"
    assert api.patch(base + "/merging", json={"auto_merge": True}).status_code == 400
    assert api.post(base + "/github", json={"repo": "me/code"}).json()["github_repo"] == "me/code"
    rules = api.patch(base + "/merging", json={"auto_merge": True, "ignored_checks": ["x"]}).json()
    assert rules["auto_merge"] is True and rules["ignored_checks"] == ["x"]
    chat = runner.store.create_thread(project["id"], "t")
    action = f"/api/project-threads/chats/{chat['id']}/pull-request"
    assert api.post(action, json={"action": "close"}).status_code == 409
    assert api.post(action, json={"action": "_publish"}).status_code == 422
    everything = json.dumps([api.get(base).json(), api.get("/api/project-threads/github").json()])
    assert KEY not in everything
    who["name"] = "other"
    for method, path, body in (("post", base + "/github", {"repo": "a/b"}), ("delete", base + "/github", None),
                               ("patch", base + "/merging", {"auto_merge": False}), ("post", action, {"action": "retry"})):
        assert api.request(method, path, json=body).status_code == 404
    assert api.get("/api/project-threads/github").json()["login"] == ""
    who["name"] = "me"
    assert api.delete(base + "/github").json()["github_repo"] == ""
    assert api.delete("/api/project-threads/github").json()["login"] == ""


def test_an_older_database_gets_the_new_columns(tmp_path):
    store = Store(str(tmp_path / "s"))
    project = store.create_project("me", "A", "/x", "main")
    with store._db() as db:
        db.execute("ALTER TABLE projects DROP COLUMN github_repo")
        db.execute("ALTER TABLE chats DROP COLUMN pr_state")
    again = Store(str(tmp_path / "s"))
    assert again.get_project(project["id"])["github_repo"] == ""
    assert again.main_chat(project["id"])["pr_state"] == ""


def test_api_shows_the_folder_name_of_the_computer(client, monkeypatch):
    api, _, shared = client
    monkeypatch.setenv("ODYSSEUS_WORKSPACE_MOUNTS", f"/home/me/projects={shared}")
    base = "/api/project-threads"
    link = {"repo": "https://github.com/me/code"}
    assert api.get(base + "/github/branches", params=link).json()["folder"] == "/home/me/projects/code"
    project = api.post(base + "/projects", json={"name": "X", "repo_path": link["repo"]}).json()
    assert project["repo_path"] == "/home/me/projects/code" and (shared / "code" / "app.py").exists()


async def test_linked_work_is_never_merged_only_on_the_laptop(world):
    runner, _, _, _, repo = world
    project = await linked(world, auto=False)
    chat = await work(world, project, "Clock", call("write_file", path="clock.txt", content="tick"))
    before = git(repo, "rev-parse", "custom")
    runner.store.update_chat(chat["id"], pr_number=0, pr_state="")
    with pytest.raises(GitError):
        await runner.merge(project, chat["id"], runner.store.get_chat(chat["id"])["head_commit"])
    assert git(repo, "rev-parse", "custom") == before


def test_a_field_with_suggestions_can_be_made():
    """`list` and `form` only have a getter in a browser, so setting them as a property stops the whole screen."""
    source = (Path(__file__).resolve().parents[1] / "static/js/projects.js").read_text()
    helper = source[source.index("const ATTRIBUTES"):source.index("function icon(")]
    script = helper + """
    class Input {
      attributes = {};
      get list() { return null; }
      get form() { return null; }
      set value(text) { this.text = text; }
      setAttribute(name, value) { this.attributes[name] = value; }
      append() {}
    }
    globalThis.document = { createElement: () => new Input() };
    const node = h('input', { list: 'names', form: 'f', value: 'x' });
    console.log(JSON.stringify([node.attributes, node.text]));
    """
    result = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == [{"list": "names", "form": "f"}, "x"]


def test_a_thread_without_a_pull_request_shows_no_zeros():
    source = (Path(__file__).resolve().parents[1] / "static/js/projects.js").read_text()
    head = source[source.index("function renderThreadHead"):source.index("function renderThreadView")]
    assert "pull?.number &&" not in source and head.count("pull?.number > 0 &&") == 1
