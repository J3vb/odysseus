"""A task whose time passed while the laptop or the model server was away starts once, as soon as the server answers."""
import asyncio
import contextlib
import json
import socket
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

import core.database as database
import src.llm_core as llm_core
import src.task_scheduler as task_scheduler
from src.agent_runtime.authority import seal_task_authority
from src.model_reach import model_answers
from src.task_scheduler import TaskScheduler, _utcnow
from tests.helpers.database import disposable_database


@contextlib.asynccontextmanager
async def server(port, answer="HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"):
    async def reply(reader, writer):
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(answer.encode())
            await writer.drain()
        writer.close()

    running = await asyncio.start_server(reply, "127.0.0.1", port)
    try:
        yield
    finally:
        running.close()
        await running.wait_closed()


@pytest.fixture
def port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture(autouse=True)
def own_client(monkeypatch):
    """The shared client belongs to the event loop of one test."""
    monkeypatch.setattr(llm_core, "_http_client", None)


def error(status):
    return f'event: error\ndata: {json.dumps({"error": "Cannot reach the server", "status": status})}\n\n'


@pytest.fixture
def tasks(tmp_path, monkeypatch, port):
    with disposable_database(tmp_path) as factory:
        monkeypatch.setattr(database, "SessionLocal", factory)
        monkeypatch.setattr("src.interactive_gate.has_foreground_activity", lambda *_: False)
        monkeypatch.setattr("src.interactive_gate.wait_for_interactive_quiet", AsyncMock())
        monkeypatch.setattr("src.task_endpoint.resolve_task_candidates", lambda **_: [])
        monkeypatch.setattr("src.task_endpoint.task_llm_call_async", AsyncMock(side_effect=RuntimeError("Cannot reach the server")))
        monkeypatch.setattr("src.tool_index.get_tool_index", lambda: None)
        monkeypatch.setattr(TaskScheduler, "_deliver_task_result", AsyncMock())
        monkeypatch.setattr(TaskScheduler, "_log_to_assistant", lambda *_: None)
        script = []

        async def stream(**_):
            for event in script.pop(0):
                yield event

        monkeypatch.setattr("src.agent_loop.stream_agent_loop", stream)

        def add(**fields):
            with factory() as db:
                db.add(database.ScheduledTask(**{
                    "id": "task", "owner": "alice", "name": "Morning", "prompt": "Look", "task_type": "llm", "status": "active",
                    "schedule": "daily", "scheduled_time": "08:00", "trigger_type": "schedule", "model": "m",
                    "endpoint_url": f"http://127.0.0.1:{port}/v1", "next_run": _utcnow() - timedelta(days=3),
                    "request_authority_json": seal_task_authority("Look", "llm", None, owner="alice"), **fields}))
                db.commit()

        def read():
            with factory() as db:
                return db.get(database.ScheduledTask, "task"), db.query(database.TaskRun).order_by(database.TaskRun.started_at).all()

        def make_due():
            with factory() as db:
                db.get(database.ScheduledTask, "task").next_run = _utcnow() - timedelta(seconds=1)
                db.commit()

        yield add, read, make_due, script


async def look(scheduler):
    await scheduler._check_due_tasks()
    while others := asyncio.all_tasks() - {asyncio.current_task()}:
        await asyncio.wait(others)


@pytest.mark.parametrize("fields", [{}, {"schedule": "once", "scheduled_time": None, "scheduled_date": _utcnow() - timedelta(days=3)}])
async def test_a_missed_task_runs_once_when_the_server_is_back(tasks, port, fields):
    add, read, make_due, script = tasks
    add(**fields)
    scheduler = TaskScheduler(None)
    for _ in range(3):
        make_due()
        await look(scheduler)
        task, runs = read()
        assert runs == [] and task.status == "active" and not scheduler._executing
        assert timedelta(seconds=50) < task.next_run - _utcnow() <= timedelta(seconds=60)
        assert scheduler.waits_for_model(task)

    make_due()
    script.append(['data: {"delta": "Done"}\n\n'])
    async with server(port):
        scheduler = TaskScheduler(None)  # after a restart
        await look(scheduler)
        await look(scheduler)
    task, (run,) = read()
    assert (run.status, run.result) == ("success", "Done")
    assert not scheduler.waits_for_model(task)
    assert task.status == "completed" if fields else task.next_run > _utcnow()


async def test_a_server_that_still_loads_its_model_gets_another_try(tasks, port):
    add, read, make_due, script = tasks
    add()
    scheduler = TaskScheduler(None)
    async with server(port):
        script.append([error(503)])
        await look(scheduler)
        task, runs = read()
        assert runs == [] and scheduler.waits_for_model(task)
        make_due()
        script.append(['data: {"delta": "Done"}\n\n'])
        await look(scheduler)
    assert [run.status for run in read()[1]] == ["success"] and scheduler._task_defer_counts == {}


async def test_a_server_that_never_gets_ready_ends_in_an_error(tasks, port, monkeypatch):
    add, read, make_due, script = tasks
    monkeypatch.setattr(task_scheduler, "_MODEL_START_TRIES", 2)
    add()
    scheduler = TaskScheduler(None)
    async with server(port):
        for _ in range(3):
            make_due()
            script.append([error(503)])
            await look(scheduler)
    task, (run,) = read()
    assert run.status == "error" and "Cannot reach" in run.error and scheduler._task_defer_counts == {}
    assert task.next_run > _utcnow() and not scheduler.waits_for_model(task)


async def test_work_that_was_half_done_is_not_done_twice(tasks, port):
    add, read, _, script = tasks
    add()
    scheduler = TaskScheduler(None)
    script.append(['data: {"type": "tool_start", "tool": "send_email"}\n\n', error(503)])
    async with server(port):
        await look(scheduler)
    task, runs = read()
    assert len(runs) == 1 and not scheduler.waits_for_model(task)


async def test_a_task_without_a_model_does_not_wait(tasks, monkeypatch):
    add, read, _, _ = tasks
    add(task_type="action", action="tidy_sessions", endpoint_url=None, model=None)
    monkeypatch.setattr(TaskScheduler, "_execute_action", AsyncMock(return_value=("Tidy", True)))
    await look(TaskScheduler(None))
    assert [run.status for run in read()[1]] == ["success"]


@pytest.mark.parametrize("answer, there", [
    ("HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", True),
    ("HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", True),
    ("HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", False),
    ("", False),  # Docker accepts the connection and then hangs up when nothing listens on Windows
])
async def test_what_counts_as_a_server_that_is_there(port, answer, there):
    assert await model_answers(f"http://127.0.0.1:{port}/v1/chat/completions") is False
    async with server(port, answer):
        assert await model_answers(f"http://127.0.0.1:{port}/v1/chat/completions") is there
