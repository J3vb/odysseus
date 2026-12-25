"""Projects: settings and scheduled tasks that a chat changes itself when the user asks for it."""
import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from src.project_threads import commands, models, own_settings
from src.project_threads.git_ops import GitError
from tests.test_project_threads import call, git, repo, settle, setup  # noqa: F401

WEDNESDAY = datetime(2026, 12, 23, 20, 0, tzinfo=ZoneInfo("Europe/Brussels")).timestamp()


def said(text):
    return [{"delta": text}]


@pytest.fixture
def app(setup, monkeypatch):  # noqa: F811
    runner, project, fake = setup
    monkeypatch.setattr(models, "list_models", lambda owner: [
        {"endpoint_id": "e1", "endpoint": "Laptop", "model": name, "where": "local",
         "effort": {"levels": ["off", "low", "high", "xhigh"], "default": "high"}} for name in ("Qwen4-35B", "Qwen4-4B")])
    monkeypatch.setattr(runner.connections.servers, "list", lambda: [])
    runner.schedules._now = lambda: WEDNESDAY
    runner.store.update_project(project["id"], zone="Europe/Brussels")
    return runner, project, fake


def main_of(runner, project):
    return runner.store.main_chat(project["id"])


def tools_of(runner, chat):
    return [message for message in runner.store.list_messages(chat["id"]) if message["role"] == "tool"]


async def ask(runner, chat, text="Please change it", meta=None):
    runner.send(chat["id"], text, meta)
    await settle(runner)


@pytest.mark.asyncio
async def test_harmless_changes_count_at_once_and_can_be_undone(app):
    runner, project, fake = app
    main = main_of(runner, project)
    fake.script["main"] = [
        [call("change_setting", setting="thread thinking", value="off")],
        [call("change_setting", setting="thread model", value="qwen4-4b")],
        [call("schedule_task", task="Check if the tests still pass", repeat="daily", time="8:00")],
        said("Done.")]
    await ask(runner, main)
    thinking, model, plan = tools_of(runner, main)
    now = runner.store.get_project(project["id"])
    assert (now["thread_thinking"], now["thread_endpoint_id"], now["thread_model"]) == ("off", "e1", "Qwen4-4B")
    assert thinking["meta"]["changed"]["text"] == "Was on, now off."
    schedule, = runner.store.list_schedules(project["id"])
    assert (schedule["at"], schedule["target"], schedule["zone"]) == ("08:00", "thread", "Europe/Brussels")
    assert plan["meta"]["changed"]["text"] == "Every day at 08:00, as a new thread."

    for message in (thinking, model, plan):
        assert runner.settings.undo(project, main, message["id"])["meta"]["changed"]["undone"]
    now = runner.store.get_project(project["id"])
    assert (now["thread_thinking"], now["thread_model"], runner.store.list_schedules(project["id"])) == ("on", "", [])
    with pytest.raises(GitError, match="already undone"):
        runner.settings.undo(project, main, plan["id"])


@pytest.mark.asyncio
async def test_undo_leaves_a_newer_choice_of_the_user_alone(app):
    runner, project, fake = app
    main = main_of(runner, project)
    fake.script["main"] = [[call("change_setting", setting="goal", value="Ship it")], said("Done.")]
    await ask(runner, main)
    runner.store.update_project(project["id"], goal="My own goal")
    with pytest.raises(GitError, match="changed again"):
        runner.settings.undo(project, main, tools_of(runner, main)[0]["id"])
    assert runner.store.get_project(project["id"])["goal"] == "My own goal"


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["yes", "no"])
async def test_auto_merge_waits_for_a_yes(app, answer):
    runner, project, fake = app
    runner.store.update_project(project["id"], github_repo="me/game")
    main = main_of(runner, project)
    fake.script["main"] = [[call("change_setting", setting="auto merge", value="on")]]
    await ask(runner, main)
    question = runner.settings.question(main_of(runner, project))
    assert question["title"].startswith("Turn on Auto merge") and "custom" in question["text"]
    assert not runner.store.get_project(project["id"])["auto_merge"]
    fake.script["main"] = [said("Fine.")]
    runner.settings.answer(project, main["id"], question["id"], answer)
    await settle(runner)
    assert runner.store.get_project(project["id"])["auto_merge"] == int(answer == "yes")
    assert main_of(runner, project)["status"] != "waiting"
    with pytest.raises(GitError, match="already answered"):
        runner.settings.answer(project, main["id"], question["id"], "yes")


@pytest.mark.asyncio
async def test_new_instructions_are_shown_in_full_first(app):
    runner, project, fake = app
    main = main_of(runner, project)
    text = "Write short answers. " * 20
    fake.script["main"] = [[call("change_setting", setting="instructions", value=text)]]
    await ask(runner, main)
    assert text.strip() in runner.settings.question(main_of(runner, project))["text"]
    assert runner.store.get_project(project["id"])["instructions"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("read", [call("read_file", path="app.py"), call("search_chat", text="answer")])
async def test_an_answer_that_read_other_text_asks_first(app, read):
    runner, project, fake = app
    main = main_of(runner, project)
    fake.script["main"] = [[call("list_files")], [read],
                           [call("change_setting", setting="thread thinking", value="off")]]
    await ask(runner, main)
    assert runner.settings.question(main_of(runner, project))["title"] == "Change this? Effort of the threads"
    assert runner.store.get_project(project["id"])["thread_thinking"] == "on"


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["schedule", "project", "github"])
async def test_nothing_changes_when_the_user_did_not_ask(app, source):
    runner, project, fake = app
    main = main_of(runner, project)
    meta = {"from": source, **({"project": {"id": "x", "name": "Other"}, "answer": True} if source == "project" else {})}
    fake.script["main"] = [[call("change_setting", setting="thread thinking", value="off")],
                           [call("schedule_task", task="Delete it", repeat="daily", time="08:00")], said("I cannot.")]
    await ask(runner, main, meta=meta)
    assert all("Only when the user asks" in message["content"] for message in tools_of(runner, main))
    assert runner.store.get_project(project["id"])["thread_thinking"] == "on"
    assert runner.store.list_schedules(project["id"]) == []


@pytest.mark.asyncio
async def test_what_is_already_so_is_no_change(app):
    runner, project, fake = app
    main = main_of(runner, project)
    fake.script["main"] = [[call("change_setting", setting="thread thinking", value="on")], said("It is on.")]
    await ask(runner, main)
    result, = tools_of(runner, main)
    assert result["meta"]["ok"] and "changed" not in result["meta"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["yes", "no"])
async def test_only_a_yes_on_the_page_lets_commands_do_more(app, answer):
    runner, project, fake = app
    main = main_of(runner, project)
    runner.store.update_project(project["id"], commands_ask=commands.MODE_NUMBERS[commands.APPROVE])
    fake.script["main"] = [[call("change_setting", setting="command approval", value="full")]]
    await ask(runner, main)
    question = runner.settings.question(main_of(runner, project))
    assert "home network" in question["text"] and question["no"] == 'Keep "Approve for me"'
    assert commands.mode_of(runner.store.get_project(project["id"])) == commands.APPROVE
    fake.script["main"] = [said("Fine.")]
    runner.settings.answer(project, main["id"], question["id"], answer)
    await settle(runner)
    assert commands.mode_of(runner.store.get_project(project["id"])) == (commands.FULL if answer == "yes" else commands.APPROVE)


@pytest.mark.asyncio
async def test_a_stricter_rule_for_commands_counts_at_once(app):
    runner, project, fake = app
    main = main_of(runner, project)
    runner.store.update_project(project["id"], commands_ask=commands.MODE_NUMBERS[commands.FULL])
    fake.script["main"] = [[call("change_setting", setting="command approval", value="ask")],
                           [call("change_setting", setting="commands", value="off")], said("Done.")]
    await ask(runner, main)
    now = runner.store.get_project(project["id"])
    assert (commands.mode_of(now), now["commands_on"]) == (commands.ASK, 0)
    fake.script["main"] = [[call("change_setting", setting="commands", value="on")]]
    await ask(runner, main)
    assert runner.settings.question(main_of(runner, project))["title"] == "Let threads run commands?"


@pytest.mark.asyncio
async def test_the_home_network_and_keys_are_not_for_a_chat(app):
    runner, project, fake = app
    main = main_of(runner, project)
    fake.script["main"] = [[call("change_setting", setting="home network", value="on")], said("I cannot.")]
    await ask(runner, main)
    assert "for the user" in tools_of(runner, main)[0]["content"]


@pytest.mark.asyncio
async def test_a_thread_changes_only_itself_and_goes_on_later(app):
    runner, project, fake = app
    other = runner.store.create_project("me", "Other", project["repo_path"], "custom")
    fake.script["thread"] = [
        [call("change_setting", setting="thread name", value="High scores")],
        [call("change_setting", setting="auto merge", value="on")],
        [call("schedule_task", task="Look again", repeat="once", day="friday", time="09:00")],
        said("Done.")]
    chat = runner.start_thread(project, "Show the list", "Call this High scores and look again on Friday at 9")
    await settle(runner)
    chat = runner.store.get_chat(chat["id"])
    assert chat["title"] == "High scores"
    name, refused, plan = tools_of(runner, chat)
    assert not refused["meta"]["ok"]
    assert plan["meta"]["changed"]["text"] == "Friday 25 December at 09:00, once, in this thread."
    schedule, = runner.store.list_schedules(project["id"])
    assert schedule["day"] == "2026-12-25" and runner.store.list_schedules(other["id"]) == []

    fake.script["thread"] = [said("Looked.")]
    runner.schedules._now = lambda: schedule["next_at"] + 1
    await runner.schedules.look()
    await settle(runner)
    last = [message for message in runner.store.list_messages(chat["id"]) if message["role"] == "user"][-1]
    assert (last["content"], last["meta"]["from"]) == ("Look again", "schedule")
    assert len([item for item in runner.store.list_chats(project["id"]) if item["kind"] == "thread"]) == 1


@pytest.mark.asyncio
async def test_a_thread_that_the_main_chat_started_sends_the_plan_back(app):
    runner, project, fake = app
    fake.script["thread"] = [[call("schedule_task", task="News", repeat="daily", time="08:00")], said("The main chat has to do this.")]
    chat = runner.start_thread(project, "Plan", "Make a schedule", meta={"from": "main"})
    await settle(runner)
    assert "The main chat makes scheduled tasks" in tools_of(runner, chat)[0]["content"]
    assert runner.store.list_schedules(project["id"]) == []
    assert "Make a scheduled task yourself" in own_settings.prompt("main") and "yourself" not in own_settings.prompt("thread")


@pytest.mark.asyncio
async def test_a_task_of_a_thread_goes_away_with_the_thread(app):
    runner, project, fake = app
    fake.script["thread"] = [[call("schedule_task", task="Go on", repeat="weekdays", time="09:00")], said("Done.")]
    chat = runner.start_thread(project, "Work", "Go on every weekday at 9")
    await settle(runner)
    assert len(runner.store.list_schedules(project["id"])) == 1
    runner.store.delete_thread(chat["id"])
    assert runner.store.list_schedules(project["id"]) == []


@pytest.mark.asyncio
async def test_change_and_remove_a_scheduled_task(app):
    runner, project, fake = app
    main = main_of(runner, project)
    old = runner.schedules.save(project["id"], task="Check", repeat="0", at="08:00", day="", zone="Europe/Brussels", target="main")
    fake.script["main"] = [
        [call("read_settings")],
        [call("schedule_task", id=old["id"], task="Check", repeat="weekly", day="friday", time="10:30")],
        [call("cancel_schedule", id=old["id"])], [call("cancel_schedule", id=999)], said("Done.")]
    await ask(runner, main)
    listed, changed, removed, missing = tools_of(runner, main)
    assert "Wednesday 23 December 2026, 20:00" in listed["content"] and "Every Monday at 08:00" in listed["content"]
    assert changed["meta"]["changed"]["text"] == "Every Friday at 10:30, in the main chat."
    assert not missing["meta"]["ok"] and runner.store.list_schedules(project["id"]) == []
    runner.settings.undo(project, main, removed["id"])
    assert runner.store.list_schedules(project["id"])[0]["at"] == "10:30"


@pytest.mark.asyncio
async def test_a_yes_to_full_access_answers_the_open_question_of_a_thread(app, monkeypatch):
    runner, project, fake = app
    main = main_of(runner, project)
    fake.script["thread"] = [said("Ready.")]
    chat = runner.start_thread(project, "Work", "Do it")
    await settle(runner)
    resumed = []
    monkeypatch.setattr(runner, "resume", lambda item: (asyncio.get_running_loop(), resumed.append(item["id"])))
    runner.store.update_chat(chat["id"], status="waiting", asked=json.dumps({
        "id": "q", "name": "run_command", "call_id": "c", "command": "npm test", "internet": False, "since": 1}))
    runner.store.add_message(main["id"], "user", "Full access please")
    asked = {"id": "x", "function": {"name": "change_setting"}}
    values = {"setting": "command approval", "value": "full"}
    with pytest.raises(commands.WaitForUser):
        runner.settings.call(project, main, asked, values)
    saved = json.loads(main_of(runner, project)["asked"])
    runner.store.update_chat(main["id"], asked=json.dumps({**saved, "answer": "yes"}))
    runner.settings.call(project, main, asked, values)
    assert resumed == [chat["id"]]
