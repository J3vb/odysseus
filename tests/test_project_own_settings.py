"""Projects: settings and scheduled tasks that a chat changes itself when the user asks for it."""
import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from pydantic import ValidationError

from routes.project_thread_routes import Schedule
from src.project_threads import commands, models, own_settings, schedules
from src.project_threads.git_ops import GitError
from src.project_threads.tools import ToolError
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


@pytest.mark.parametrize("raw, expected", [
    ("15m", "every 15m"),
    ("every 15m", "every 15m"),
    ("every 15 minutes", "every 15m"),
    ("30m", "every 30m"),
    ("hourly", "every 1h"),
    ("every hour", "every 1h"),
    ("60 minutes", "every 1h"),
    ("2h", "every 2h"),
    ("every 2 hours", "every 2h"),
    ("5m", "every 5m"),
    ("24h", "every 24h"),
    ("1440m", "every 24h"),
])
def test_clean_interval_accepts_friendly_forms_within_bounds(raw, expected):
    assert schedules.clean_interval(raw) == expected
    assert schedules.interval_seconds(raw) == schedules.interval_seconds(expected)


@pytest.mark.parametrize("bad", ["4m", "every 1m", "0m", "25h", "every 25 hours", "1.5h", "daily", "once", ""])
def test_clean_interval_rejects_out_of_bounds_or_invalid_forms(bad):
    assert schedules.interval_seconds(bad) is None
    with pytest.raises(ToolError):
        schedules.clean_interval(bad)


def test_interval_next_run_and_when_text():
    assert schedules.next_run("every 15m", "", "", "Europe/Brussels", WEDNESDAY) == WEDNESDAY + 900
    assert schedules.next_run("every 2 hours", "00:00", "", "UTC", WEDNESDAY) == WEDNESDAY + 7200
    with pytest.raises(ToolError, match="cannot be used"):
        schedules.next_run("every 15m", "00:00", "", "Nowhere", WEDNESDAY)

    assert own_settings.when_text({"repeat": "every 15m", "at": "00:00", "day": ""}) == "Every 15 minutes"
    assert own_settings.when_text({"repeat": "every 1h", "at": "00:00", "day": ""}) == "Every hour"
    assert own_settings.when_text({"repeat": "every 2h", "at": "00:00", "day": ""}) == "Every 2 hours"
    assert own_settings.when_text({"repeat": "daily", "at": "08:00", "day": ""}) == "Every day at 08:00"
    assert own_settings.when_text({"repeat": "weekdays", "at": "09:00", "day": ""}) == "Every weekday at 09:00"
    assert own_settings.when_text({"repeat": "0", "at": "08:00", "day": ""}) == "Every Monday at 08:00"
    assert own_settings.when_text({"repeat": "once", "at": "09:00", "day": "2026-12-25"}) == "Friday 25 December at 09:00, once"


@pytest.mark.asyncio
async def test_interval_schedules_can_be_created_listed_updated_cancelled_and_undone(app):
    runner, project, fake = app
    main = main_of(runner, project)
    fake.script["main"] = [
        [call("schedule_task", task="Check queue", repeat="every 30 minutes")],
        [call("read_settings")],
        [call("schedule_task", task="Ping", repeat="daily")],
        said("Done.")]
    await ask(runner, main)
    created, listed, missing_time = tools_of(runner, main)
    schedule, = runner.store.list_schedules(project["id"])
    assert (schedule["repeat"], schedule["at"], schedule["day"], schedule["target"]) == ("every 30m", "00:00", "", "thread")
    assert schedule["next_at"] == WEDNESDAY + 1800
    assert created["meta"]["changed"]["text"] == "Every 30 minutes, as a new thread."
    assert "Every 30 minutes" in listed["content"]
    assert not missing_time["meta"]["ok"]

    fake.script["main"] = [
        [call("schedule_task", id=schedule["id"], task="Check queue", repeat="hourly")],
        [call("cancel_schedule", id=schedule["id"])],
        said("Updated.")]
    await ask(runner, main)
    _, _, _, updated, cancelled = tools_of(runner, main)
    assert updated["meta"]["changed"]["text"] == "Every hour, as a new thread."
    assert cancelled["meta"]["changed"]["text"] == "Was every hour."
    assert runner.store.list_schedules(project["id"]) == []

    runner.settings.undo(project, main, cancelled["id"])
    restored, = runner.store.list_schedules(project["id"])
    assert (restored["repeat"], restored["is_on"], restored["next_at"]) == ("every 1h", 1, WEDNESDAY + 3600)

    fake.script["main"] = [[call("schedule_task", task="Fresh interval", repeat="15m")], said("Created.")]
    await ask(runner, main)
    fresh = tools_of(runner, main)[-1]
    assert len(runner.store.list_schedules(project["id"])) == 2
    runner.settings.undo(project, main, fresh["id"])
    assert [item["id"] for item in runner.store.list_schedules(project["id"])] == [restored["id"]]


def test_dashboard_schedules_and_no_change_setting(app):
    runner, project, _ = app
    desk = runner.dashboard.open(project["owner"])
    runner.store.update_project(desk["id"], zone="Europe/Brussels")
    desk = runner.store.get_project(desk["id"])
    chat = main_of(runner, desk)

    schema_names = [item["function"]["name"] for item in own_settings.DASHBOARD_SCHEMAS]
    assert schema_names == ["list_schedules", "schedule_task", "cancel_schedule"]
    assert "list_schedules" in own_settings.OwnSettings.names
    plan_params = own_settings.DASHBOARD_SCHEMAS[1]["function"]["parameters"]
    assert "where" not in plan_params["properties"] and plan_params["required"] == ["task", "repeat"]

    runner.store.add_message(chat["id"], "user", "Schedule a check")
    with pytest.raises(ToolError, match="no project settings"):
        runner.settings.call(desk, chat, {"id": "c0", "function": {"name": "change_setting"}}, {"setting": "goal", "value": "x"})

    empty_text, _ = runner.settings.call(desk, chat, {"id": "c1", "function": {"name": "list_schedules"}}, {})
    assert "Wednesday 23 December 2026, 20:00" in empty_text and "Scheduled tasks: none" in empty_text

    result, extra = runner.settings.call(
        desk, chat, {"id": "c2", "function": {"name": "schedule_task"}},
        {"task": "Check all projects", "repeat": "every 2 hours", "where": "new thread"})
    assert "Every 2 hours, in the main chat." in result
    assert extra["changed"]["text"] == "Every 2 hours, in the main chat."
    saved, = runner.store.list_schedules(desk["id"])
    assert (saved["target"], saved["repeat"], saved["at"], saved["next_at"]) == ("main", "every 2h", "00:00", WEDNESDAY + 7200)

    listed_text, _ = runner.settings.call(desk, chat, {"id": "c3", "function": {"name": "list_schedules"}}, {})
    assert f"Scheduled task {saved['id']}: Check all projects. Every 2 hours" in listed_text
    assert "next run Wednesday 23 December 2026, 22:00" in listed_text

    cancel_text, cancel_extra = runner.settings.call(
        desk, chat, {"id": "c4", "function": {"name": "cancel_schedule"}}, {"id": saved["id"]})
    assert "Removed: Check all projects" in cancel_text and runner.store.list_schedules(desk["id"]) == []
    undo_msg = runner.store.add_message(chat["id"], "tool", cancel_text, meta={"changed": cancel_extra["changed"]})
    runner.settings.undo(desk, chat, undo_msg["id"])
    assert runner.store.list_schedules(desk["id"])[0]["repeat"] == "every 2h"


def test_schedule_api_model_accepts_and_canonicalizes_intervals():
    first = Schedule(task="Ping", repeat="30m", zone="Europe/Brussels", target="thread")
    assert (first.repeat, first.at) == ("every 30m", "00:00")
    second = Schedule(task="Ping", repeat="every 2 hours", at="", zone="UTC", target="main")
    assert (second.repeat, second.at) == ("every 2h", "00:00")
    for bad in ({"repeat": "daily", "at": ""}, {"repeat": "every 2m"}, {"repeat": "weekly"}):
        with pytest.raises(ValidationError):
            Schedule(**{"task": "Ping", "zone": "UTC", "target": "main", **bad})

