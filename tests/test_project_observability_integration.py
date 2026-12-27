"""End-to-end integration tests wiring diagnostics, alerts, skills, command logs, worker read_git, dashboard schedules/MCP, and deep read_thread/read_project through Runner."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database
from core.database import DashboardAlert
from src.problems import NEEDS, Problems
from src.project_threads import exam_runner, memory, schedules
from src.project_threads.commands import READ_COMMAND_OUTPUT
from src.project_threads.git_view import READ_GIT
from src.project_threads.laptop import STATE_FILE, LaptopNews
from src.project_threads.news import FROM as NEWS_FROM
from src.project_threads.tools import ToolError
from tests.test_project_connections import FakeServers
from tests.test_project_dashboard import Desk, together
from tests.test_project_threads import call, git, repo, settle, setup  # noqa: F401


class FakeLongBox:
    """Fake command box that prints enough lines to trigger command log truncation."""

    def __init__(self) -> None:
        self.commands: list[str] = []

    async def ready(self, box: str = "offline") -> bool:
        return True

    async def run(self, folder: str, command: str, box: str, seconds: int, on_text, keys=None):
        self.commands.append(command)
        if "fail-cmd" in command:
            on_text("boom line 1\nfatal: broken widget\n")
            return 2, ""
        # Emit > 14,000 chars so Output._skipped > 0 and full output is saved in command_logs.
        for i in range(1, 301):
            on_text(f"log-line-{i:03d}: " + ("x" * 55) + (" TARGET_MARKER" if i == 150 else "") + "\n")
        return 0, ""


@pytest.fixture
def env(setup, tmp_path, monkeypatch):  # noqa: F811
    runner, project, fake = setup
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    core.database.Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine)
    monkeypatch.setattr(core.database, "SessionLocal", session_factory)

    app_data = tmp_path / "app_data"
    app_data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("src.constants.DATA_DIR", str(app_data))
    monkeypatch.setattr("routes.prefs_routes.PREFS_FILE", str(tmp_path / "user_prefs.json"))

    laptop_news = LaptopNews(lambda: runner.store, app_data)
    problems = Problems(str(app_data / "logs" / "problems.db"))
    runner.dashboard.problems = problems.as_text
    runner.diagnostics.problems_source = problems
    runner.alerts.on_notify = laptop_news.tell_alert
    runner.alerts.ntfy = lambda _alert: False
    runner.schedules._now = lambda: 1_800_000_000.0
    monkeypatch.setattr(schedules, "model_answers", lambda _url: _true())

    desk = Desk(runner, project)
    desk.script["dashboard"] = []
    return runner, desk.game, desk, app_data, problems, laptop_news


async def _true() -> bool:
    return True


def _tool_msgs(store, chat_id: str) -> list[dict]:
    return [m for m in store.list_messages(chat_id) if m["role"] == "tool"]


async def test_dashboard_end_to_end_diagnostics_alerts_schedules_skills_mcp_and_read_project_thread(env):
    runner, project, desk, app_data, problems, laptop_news = env
    dash = desk.desk
    dash_main = runner.store.main_chat(dash["id"])

    # Seed a problem, app.log, MCP server, and a project thread with rich state.
    problems.report(
        "disk",
        "d1",
        source="Laptop",
        title="Disk almost full",
        status=NEEDS,
        why="Only 2 GB free",
        detail="Traceback: disk_check.py line 10\nOSError: No space left",
    )
    (app_data / "logs").mkdir(parents=True, exist_ok=True)
    (app_data / "logs" / "app.log").write_text(
        "2026-12-26 INFO startup\n2026-12-26 ERROR failed token=secret-in-log-12345\n",
        encoding="utf-8",
    )
    runner.store.known_secrets = ("secret-in-log-12345",)

    # Enable an MCP connection on Dashboard (while leaving normal main chat without MCP tools).
    servers = FakeServers()
    runner.connections.servers = servers
    runner.connections.choose(dash_main, "ha1", True)

    # Create a thread in the project with steps, done_check remarks, timing, and log errors.
    thread = runner.store.create_thread(project["id"], "Fix GPU Monitor")
    runner.store.add_message(thread["id"], "user", "Fix the GPU monitor")
    runner.store.add_message(
        thread["id"],
        "assistant",
        "",
        {"tool_calls": [{"id": "c1", "type": "function", "function": {"name": "update_steps", "arguments": "{}"}}]},
    )
    runner.store.add_message(
        thread["id"],
        "tool",
        "ok",
        {"call_id": "c1", "name": "update_steps", "ok": True, "steps": [{"text": "Inspect logs", "status": "doing"}]},
    )
    runner.store.add_message(thread["id"], "assistant", "Still debugging.")
    runner.store.update_chat(thread["id"], status="error", error="Command timed out")
    runner.store.log(project["id"], thread["id"], "tool", ok=False, name="run_command", seconds=12.0, error="Exit code 2")

    # 1. Clean user turn on Dashboard: save_skill, schedule_task, list_schedules, manage_alerts(send), MCP call, read_project(thread=...).
    desk.script["dashboard"] = [
        [
            together(
                call(
                    "save_skill",
                    name="Check Disk Health",
                    description="Inspect disk problems and logs.",
                    procedure=["Run inspect_system", "Check read_logs"],
                ),
                call("schedule_task", task="Check GPU & Unraid", repeat="every 30m"),
                call("list_schedules"),
                call("manage_alerts", action="send", title="High GPU temp", body="GPU at 88C", level="warn"),
                call("use_home_assistant_ha1__get_lights"),
                call("read_project", project=project["name"], thread="fix gpu monitor"),
            )
        ],
        [{"delta": "All checked and scheduled."}],
    ]
    await desk.say(dash, "Check the GPU thread, turn on alerts and schedule every 30m")

    # Verify offered tools on Dashboard: has new tools + MCP, lacks forbidden ones.
    dash_tools = desk.seen[0][2]
    assert {
        "inspect_system",
        "read_logs",
        "manage_alerts",
        "schedule_task",
        "list_schedules",
        "cancel_schedule",
        "save_skill",
        "use_home_assistant_ha1__get_lights",
    } <= dash_tools
    assert not {"change_setting", "start_thread", "read_file", "run_command", "read_command_output"} & dash_tools

    tools = _tool_msgs(runner.store, dash_main["id"])
    assert all(m["meta"]["ok"] for m in tools), [m["content"] for m in tools]
    skill_msg, sched_msg, list_sched_msg, alert_msg, mcp_msg, proj_thread_msg = tools
    assert "Saved skill check-disk-health" in skill_msg["content"]
    assert "Every 30 minutes, in the main chat" in sched_msg["content"]
    assert "Check GPU & Unraid" in list_sched_msg["content"]
    assert "Sent warn alert" in alert_msg["content"]
    assert "two lights are on" in mcp_msg["content"]
    assert "Title: Fix GPU Monitor" in proj_thread_msg["content"]
    assert "Status: error Command timed out" in proj_thread_msg["content"]
    assert "Step: Inspect logs, doing" in proj_thread_msg["content"]
    assert "Exit code 2" in proj_thread_msg["content"]

    # Verify LaptopNews received the warn alert notification.
    state_json = json.loads((app_data / STATE_FILE).read_text(encoding="utf-8"))
    assert any(item["title"] == "Dashboard: High GPU temp" and item["why"] == "GPU at 88C" for item in state_json["news"])

    # 2. Next turn on Dashboard: inspect_system, read_logs, read_skill (skill saved in turn 1!), then untrusted tainting checks!
    desk.script["dashboard"] = [
        [
            together(
                call("inspect_system", what="problems"),
                call("inspect_system", what="problem", problem_id=1),
                call("read_logs", source="app", search="failed"),
                call("read_skill", name="check-disk-health"),
                call("manage_alerts", action="list"),
            )
        ],
        [
            # After reading logs/alerts/system, message_project and schedule_task MUST ask the user!
            call("message_project", project=project["name"], message="Do something"),
        ],
    ]
    await desk.say(dash, "Inspect system and logs")

    tools2 = _tool_msgs(runner.store, dash_main["id"])[6:]
    prob_list, prob_detail, app_log, read_sk, alerts_list = tools2[:5]
    assert "Disk almost full" in prob_list["content"]
    assert "OSError: No space left" in prob_detail["content"]
    assert "secret-in-log-12345" not in app_log["content"] and "***" in app_log["content"]
    assert "1. Run inspect_system" in read_sk["content"]
    assert "High GPU temp" in alerts_list["content"]
    assert not runner.dashboard.may_send(dash, dash_main)
    assert desk.asked(dash)["project"] == project["name"]

    # Also verify OwnSettings._reason detects inspect_system/read_logs/manage_alerts as outside reads.
    assert runner.settings._reason(dash_main) == (True, True)


async def test_main_chat_read_thread_deep_inspection_and_news_protection(env):
    runner, project, desk, _, _, _ = env
    main = runner.store.main_chat(project["id"])
    thread = runner.store.create_thread(project["id"], "Refactor parser")
    runner.store.add_message(thread["id"], "user", "Fix the parser bug")
    runner.store.add_message(thread["id"], "assistant", "I ran the tests but one failed.")
    runner.store.update_chat(
        thread["id"],
        status="error",
        error="Tests still fail",
        done_check=json.dumps({
            "by": "claude-sonnet",
            "points": [
                {"text": "Handle empty input", "how": "test", "proof": {"ok": False, "why": "pytest exited with 1"}, "refused": True},
                {"text": "Keep existing API", "how": "kept", "proof": {"ok": True, "why": "passed"}, "refused": False},
            ],
            "rounds": [{"began": 1, "at": 2, "wrong": ["Empty string still raises ValueError"]}],
            "checked": "",
            "stuck": True,
            "accepted": False,
            "finishing": False,
            "wrong": ["Point 1: Empty string still raises ValueError"],
            "alone": False,
            "answer": False,
        }),
    )
    # Add timing rows including a full KV-cache reread.
    runner.store.add_timing(
        project["id"],
        thread["id"],
        "model",
        1,
        12.5,
        "qwen",
        wait=0.5,
        read=5.0,
        think=4.0,
        write=3.0,
        out=200,
        thoughts=100,
        tokens_read=8000,
        reused=1000,
        read_speed=1600.0,
        write_speed=66.0,
        again="lost",
    )
    runner.store.add_timing(project["id"], thread["id"], "tool", 1, 2.5, name="run_command")
    runner.store.add_timing(project["id"], thread["id"], "check", 1, 3.0)
    runner.store.log(project["id"], thread["id"], "tool", ok=False, name="run_command", seconds=2.5, output="AssertionError: expected ''")
    runner.store.log(project["id"], thread["id"], "check", ok=False, text="Empty string still raises ValueError")

    desk.script["Space game"] = [
        [call("read_thread", thread_id=thread["id"])],
        [{"delta": "The parser thread failed on empty input."}],
    ]
    runner.send(main["id"], "Why did Refactor parser fail?")
    await settle(runner)

    main_tools = [tools for who, _, tools in desk.seen if who == "Space game"][0]
    assert {"inspect_system", "read_logs", "manage_alerts", "save_skill", "read_git", "read_thread"} <= main_tools

    report_msg = _tool_msgs(runner.store, main["id"])[0]["content"]
    assert "Title: Refactor parser" in report_msg
    assert "Status: error Tests still fail" in report_msg
    assert "Done check (1/2 proven):" in report_msg
    assert "Point 1 [test, refused]: Handle empty input — pytest exited with 1" in report_msg
    assert "Checker remark: Point 1: Empty string still raises ValueError" in report_msg
    assert "Done check is stuck waiting for the user." in report_msg
    assert "Timing: 1 model steps (read 5.0s, think 4.0s, write 3.0s, tools 2.5s, check 3.0s), 1 full KV-cache rereads" in report_msg
    assert "Recent activity & errors:" in report_msg
    assert "[tool] run_command [FAILED] (2.5s): AssertionError: expected ''" in report_msg
    assert "[check] check [FAILED]: Empty string still raises ValueError" in report_msg

    # Verify news._NOT_NOW blocks save_skill and manage_alerts on a news turn.
    desk.script["Space game"] = [
        [together(call("save_skill", name="bad", description="x", procedure=["y"]), call("manage_alerts", title="bad"))],
        [{"delta": "Reported."}],
    ]
    runner.send(main["id"], "News turn", {"from": NEWS_FROM})
    await settle(runner)
    news_tools = _tool_msgs(runner.store, main["id"])[-2:]
    assert all(not m["meta"]["ok"] and "Not now" in m["content"] for m in news_tools)


async def test_worker_thread_read_git_read_command_output_diagnostics_alerts_skills_and_cleanup(env, repo, monkeypatch):
    runner, project, desk, app_data, _, _ = env
    box = FakeLongBox()
    monkeypatch.setattr(runner.commands.boxes, "ready", box.ready)
    monkeypatch.setattr(runner.commands.boxes, "run", box.run)
    # Auto-approve commands so run_command executes without waiting.
    runner.store.update_project(project["id"], commands_on=1, commands_ask=0)

    desk.script["thread"] = [
        [
            together(
                call("edit_file", path="app.py", old_text="two", new_text="TWO"),
                call("run_command", command="pytest -v"),
            )
        ],
        [
            together(
                call("read_command_output"),
                call("read_command_output", search="TARGET_MARKER"),
                call("read_git", what="status"),
                call("read_git", what="diff"),
                call("inspect_system", what="problems"),
                call("manage_alerts", title="Thread alert", body="Found a marker", level="error"),
                call("save_skill", name="thread-skill", description="Saved from thread.", procedure=["Step 1"]),
            )
        ],
        [{"delta": "Finished everything."}],
    ]

    chat = runner.start_thread(project, "Inspect & Fix", "Edit app.py and inspect")
    await settle(runner)

    assert runner.store.get_chat(chat["id"])["status"] == "done"

    # Worker thread tool schema checks:
    thread_names = [tools for who, _, tools in desk.seen if who == "thread"][0]
    assert {
        "read_git",
        "read_command_output",
        "inspect_system",
        "read_logs",
        "manage_alerts",
        "save_skill",
    } <= thread_names
    assert "search_chat" not in thread_names

    # Check Worker Thread _thread_git_schema omits thread_id and folder.
    worker_git_schema = runner._thread_git_schema()
    assert "thread_id" not in worker_git_schema["function"]["parameters"]["properties"]
    assert "folder" not in worker_git_schema["function"]["parameters"]["properties"]
    assert "thread_id" in READ_GIT["function"]["parameters"]["properties"]

    tool_msgs = _tool_msgs(runner.store, chat["id"])
    assert all(m["meta"]["ok"] for m in tool_msgs), [m["content"] for m in tool_msgs]
    _, run_out, list_logs, search_logs, git_status, git_diff, _, alert_res, skill_res = tool_msgs
    assert "command log 1" in run_out["content"]
    assert "log 1: pytest -v" in list_logs["content"]
    assert "150: log-line-150:" in search_logs["content"] and "TARGET_MARKER" in search_logs["content"]
    assert "Branch:" in git_status["content"]
    assert "+TWO" in git_diff["content"]
    assert "Sent error alert" in alert_res["content"]
    assert "Inspect & Fix" in alert_res["content"]
    assert "Saved skill thread-skill" in skill_res["content"]

    # Alert triggered LaptopNews.tell_alert with truthful source "{Project} › {Thread}".
    state_json = json.loads((app_data / STATE_FILE).read_text(encoding="utf-8"))
    assert any(item["title"] == "Space game › Inspect & Fix: Thread alert" for item in state_json["news"])

    # Command logs exist on disk and are cleaned up on delete_thread.
    log_dir = Path(runner.store.folder) / "command_logs" / chat["id"]
    assert (log_dir / "1.json").is_file()
    await runner.delete_thread(project, chat["id"])
    assert not log_dir.exists()

    # Create another thread with a command log and verify delete_project also cleans it up.
    desk.script["thread"] = [[call("run_command", command="pytest")], [{"delta": "Ok"}]]
    chat2 = runner.start_thread(project, "Second", "Run pytest")
    await settle(runner)
    log_dir2 = Path(runner.store.folder) / "command_logs" / chat2["id"]
    assert (log_dir2 / "1.json").is_file()
    await runner.delete_project(project)
    assert not log_dir2.exists()


def test_exam_runner_offered_tools_and_tell_alert_settings(tmp_path):
    kept = [
        tool["function"]["name"]
        for tool in exam_runner.ExamRunner.offered(
            None,
            [
                READ_COMMAND_OUTPUT,
                READ_GIT,
                {"type": "function", "function": {"name": "inspect_system", "parameters": {}}},
                {"type": "function", "function": {"name": "read_logs", "parameters": {}}},
                {"type": "function", "function": {"name": "manage_alerts", "parameters": {}}},
                {"type": "function", "function": {"name": "save_skill", "parameters": {}}},
            ],
        )
    ]
    assert kept == ["read_command_output", "read_git"]

    news = LaptopNews(lambda: None, tmp_path)
    news.tell_alert({"source": "Dashboard", "title": "Check failed", "body": "Unraid down", "level": "error"})
    items = json.loads((tmp_path / STATE_FILE).read_text(encoding="utf-8"))["news"]
    assert len(items) == 1 and items[0]["title"] == "Dashboard: Check failed" and items[0]["why"] == "Unraid down"

    news.change_settings(notify=False)
    news.tell_alert({"source": "Dashboard", "title": "Ignored", "body": "", "level": "warn"})
    assert len(json.loads((tmp_path / STATE_FILE).read_text(encoding="utf-8"))["news"]) == 1
