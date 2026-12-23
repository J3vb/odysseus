"""Projects with more than one code folder: each thread works in one of them, with the branch and GitHub of that folder."""
import subprocess
from pathlib import Path

import pytest

from src.project_threads import code_folders
from src.project_threads.store import CODE_FIELDS
from src.project_threads.tools import MAIN_TOOLS, ToolError
from tests.test_project_pulls import FakeGithub, client, own_commit, world  # noqa: F401
from tests.test_project_threads import call, git, settle


@pytest.fixture
def two(world, tmp_path):
    """The project of `world` with a second folder that has its own GitHub repository."""
    runner, project, fake, github, repo = world
    score, bare = tmp_path / "score", tmp_path / "score.git"
    score.mkdir()
    git(score, "init", "-q", "-b", "main")
    (score / "server.py").write_text("port = 1\n")
    git(score, "add", ".")
    git(score, "commit", "-qm", "start")
    git(tmp_path, "clone", "-q", "--bare", str(score), str(bare))
    other = FakeGithub(bare)
    other.about = {**other.about, "full_name": "me/score", "fork": False}
    first = runner.pulls._connect
    runner.pulls._connect = lambda key, name="": other.connect(key, name) if name == "me/score" else first(key, name)
    return runner, project, fake, runner.store.add_folder(project, str(score), "main"), other, score


def results(runner, project):
    return [message["content"] for message in runner.store.list_messages(runner.store.main_chat(project["id"])["id"])
            if message["role"] == "tool"]


async def test_the_main_chat_reads_all_folders_and_chooses_one_for_a_thread(two):
    runner, project, fake, folder, _, score = two
    fake.script["main"] = [
        [call("list_files")], [call("read_file", path="score/server.py")], [call("search_files", text="o")],
        [call("read_file", path="server.py")], [call("start_thread", title="A", task="Change the port")],
        [call("start_thread", title="A", task="Change the port", folder="score")], [{"delta": "Started"}]]
    fake.script["thread"] = [[call("list_files")], [call("edit_file", path="server.py", old_text="1", new_text="2")], [{"delta": "Done"}]]
    runner.send(runner.store.main_chat(project["id"])["id"], "Change the port")
    await settle(runner)
    listed, read, found, no_folder, not_chosen, started = results(runner, project)
    assert listed == "code/\nscore/"
    assert "port = 1" in read and "[In code]" in found and "server.py:1:port = 1" in found
    assert "name of a code folder: code, score" in no_folder and "one of: code, score" in not_chosen
    thread = next(chat for chat in runner.store.list_chats(project["id"]) if chat["kind"] == "thread")
    assert thread["folder"] == folder["folder"] and str(thread["id"]) in started
    prompts = {kind: messages[0]["content"] for kind, messages, *_ in fake.requests}
    assert "more than one code folder" in prompts["main"] and "You work in the code folder score" in prompts["thread"]
    code = runner.store.code_of(thread)
    commit = runner.git.head(runner.clone_path(thread), thread["branch"])
    await runner.merge(code, thread["id"], commit)
    assert (score / "server.py").read_text() == "port = 2\n"
    assert runner.display_status(runner.store.get_chat(thread["id"])) == "merged"


async def test_proposals_know_their_folder(two):
    runner, project, fake, folder, *_ = two
    idea = {"title": "Port", "why": "Free", "task": "Change it"}
    fake.script["main"] = [[call("suggest_threads", threads=[idea])], [call("suggest_threads", threads=[{**idea, "folder": "Score"}])],
                           [{"delta": "Shall I?"}]]
    fake.script["thread"] = [[{"delta": "Done"}]]
    main = runner.store.main_chat(project["id"])["id"]
    runner.send(main, "What can we do?")
    await settle(runner)
    message = next(item for item in runner.store.list_messages(main) if item["meta"].get("suggested"))
    assert message["meta"]["suggested"][0]["folder"] == folder["folder"]
    changed = runner.start_suggested(project, message["id"], 0)
    await settle(runner)
    assert runner.store.get_chat(changed["meta"]["suggested"][0]["chat_id"])["folder"] == folder["folder"]


async def test_each_folder_has_its_own_github(two, world):
    runner, project, fake, folder, other, score = two
    github = world[3]
    await runner.pulls.link(project, "me/code")
    await runner.pulls.link(folder, "me/score")
    folder = runner.store.fresh(folder)
    assert (folder["github_repo"], runner.store.get_project(project["id"])["github_repo"]) == ("me/score", "me/code")
    runner.store.update_code(folder, auto_merge=1)
    before = runner.store.get_project(project["id"])
    fake.script["thread"] = [[call("edit_file", path="server.py", old_text="1", new_text="2")], [{"delta": "Done"}]]
    chat = runner.start_thread(project, "Port", "do it", folder=folder["folder"])
    await settle(runner)
    chat = runner.store.get_chat(chat["id"])
    assert (chat["pr_number"], len(other.pulls), len(github.pulls)) == (1, 1, 0)
    assert [item["id"] for item in runner.store.watched_pulls()] == [chat["id"]]
    await runner.pulls.check(chat["id"])
    await settle(runner)
    assert runner.display_status(runner.store.get_chat(chat["id"])) == "merged"
    assert (score / "server.py").read_text() == "port = 2\n"
    assert "Python tests" in runner.store.fresh(folder)["known_checks"]
    after = runner.store.get_project(project["id"])
    assert {key: after[key] for key in CODE_FIELDS} == {key: before[key] for key in CODE_FIELDS}


async def test_own_work_belongs_to_its_folder(two):
    runner, project, _, folder, other, score = two
    await runner.pulls.link(folder, "me/score")
    folder = runner.store.fresh(folder)
    own_commit(score)
    assert len((await runner.pulls.own_work(folder))["commits"]) == 1
    await runner.pulls.solve(folder, send=True)
    await settle(runner)
    chat = next(chat for chat in runner.store.list_chats(project["id"]) if chat["kind"] == "thread")
    assert chat["folder"] == folder["folder"] and other.pulls


async def test_a_removed_folder_lets_its_threads_finish(two):
    runner, project, fake, folder, _, score = two
    fake.script["thread"] = [[call("edit_file", path="server.py", old_text="1", new_text="2")], [{"delta": "Done"}], [{"delta": "Still here"}]]
    chat = runner.start_thread(project, "Port", "do it", folder=folder["folder"])
    await settle(runner)
    runner.store.take_folder_out(folder["folder"])
    assert [code["folder"] for code in runner.store.code_folders(project)] == [""]
    with pytest.raises(ToolError, match="not in the project"):
        runner.start_thread(project, "Again", "do it", folder=folder["folder"])
    with pytest.raises(ToolError, match="not in the project"):
        runner.start_thread(project, "Again", "do it", folder="unknown")
    runner.send(chat["id"], "Are you there?")
    await settle(runner)
    chat = runner.store.get_chat(chat["id"])
    assert chat["status"] != "error"
    await runner.merge(runner.store.code_of(chat), chat["id"], runner.git.head(runner.clone_path(chat), chat["branch"]))
    assert (score / "server.py").read_text() == "port = 2\n"
    assert runner.store.add_folder(project, str(score), "main")["folder"] == folder["folder"]
    await runner.delete_project(project)
    assert (score / "server.py").exists() and runner.store.get_project(project["id"]) is None
    with runner.store._db() as db:
        assert db.execute("SELECT COUNT(*) FROM folders").fetchone()[0] == 0


def test_one_folder_changes_nothing_for_the_model(world):
    runner, project, *_ = world
    folders = runner.store.code_folders(project)
    assert code_folders.with_folder(MAIN_TOOLS, folders) is MAIN_TOOLS
    assert code_folders.pick(folders, "anything") == folders[0]


def test_folders_with_the_same_name_can_be_told_apart():
    paths = ["/a/app", "/b/App", "/c/app/"]
    assert list(code_folders.named([{"repo_path": path} for path in paths])) == ["app", "App-2", "app-3"]


def test_api_adds_and_removes_a_folder(client, world, tmp_path):
    api, who, shared = client
    runner, project, fake, *_ = world
    base = f"/api/project-threads/projects/{project['id']}"
    second = tmp_path / "second"
    subprocess.run(["git", "clone", "-q", str(world[4]), str(second)], check=True)
    assert api.post(base + "/folders", json={"repo_path": str(world[4])}).status_code == 400
    assert api.post(base + "/folders", json={"repo_path": str(tmp_path / "nothing")}).status_code == 400
    shown = api.post(base + "/folders", json={"repo_path": str(second)}).json()
    assert [code["name"] for code in shown["folders"]] == ["code", "second"]
    linked = api.post(base + "/folders", json={"repo_path": "https://github.com/me/code", "branch": "custom"}).json()["folders"][2]
    assert linked["repo_path"] == str(shared / "code") and linked["github_repo"] == "me/code" and linked["name"] == "code-2"
    assert api.get(base).json()["project"]["github_repo"] == ""
    query = {"folder": linked["id"]}
    rules = api.patch(base + "/merging", params=query, json={"auto_merge": True}).json()
    assert [code["auto_merge"] for code in rules["folders"]] == [False, False, True]
    assert api.patch(base + "/merging", params={"folder": "nope"}, json={}).status_code == 404
    fake.script["thread"] = [[{"delta": "Done"}]]
    chat = api.post(base + "/threads", json={"title": "T", "task": "do it", "folder": shown["folders"][1]["id"]}).json()
    assert chat["folder"] == shown["folders"][1]["id"]
    who["name"] = "other"
    assert api.post(base + "/folders", json={"repo_path": str(second)}).status_code == 404
    assert api.delete(f"{base}/folders/{linked['id']}").status_code == 404
    assert api.get(f"/api/project-threads/chats/{chat['id']}/messages").status_code == 404
    who["name"] = "me"
    assert api.delete(base + "/github", params=query).json()["folders"][2]["github_repo"] == ""
    assert api.delete(f"{base}/folders/{linked['id']}").json()["folders"][2]["removed"]
    assert (shared / "code" / "app.py").exists()


def test_escape_answers_a_confirmation_with_cancel():
    """Escape clicks the close button of the top window. Without one the question stayed open, and the next yes also answered it."""
    source = (Path(__file__).parents[1] / "static/js/ui.js").read_text()
    assert '<button id="styled-confirm-cancel" data-action="close">' in source
