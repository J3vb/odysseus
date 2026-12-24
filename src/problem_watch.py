"""Looks every few seconds for what went wrong, and every minute whether everything still runs.

It only reads what the parts of Odysseus write down themselves. What it finds goes to problems.py.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from datetime import timezone
from pathlib import Path
from typing import Callable, Optional

from src.problems import NEEDS, TRYING, LogProblems, Problems

logger = logging.getLogger(__name__)

LOOK_SECONDS = 5
CHECK_SECONDS = 60
PRUNE_SECONDS = 3600
# One missed answer is no problem yet. After the third minute the user has to know.
TRYING_AFTER, NEEDS_AFTER = 2, 3
FRESH_SECONDS = 86_400
ON, WRONG, OFF = "on", "wrong", "off"
LOCAL, CLOUD = "Local model", "Cloud models"

_LOOPED = re.compile(r"repeat", re.I)
_SLOW = re.compile(r"time[d ]*out|too long to answer|timeout", re.I)
_MEMORY = re.compile(r"out of memory|not enough (free )?memory|allocate|insufficient memory", re.I)
_LIMIT = re.compile(r"rate.?limit|usage limit|\b429\b|quota|credit", re.I)
_LOGIN = re.compile(r"\b40[13]\b|api key|unauthorized|authentication", re.I)
_AWAY = re.compile(r"network error|connect|unreachable|refused|\b50[234]\b|\b529\b|upstream", re.I)
_LOAD = re.compile(r"did not start|did not load|failed to load", re.I)
_NOT_MODEL = "chat"


def kind_of(error: str) -> tuple[str, str, str]:
    """What went wrong with a model: its kind, how to call it after the name of the model, and what it means."""
    for pattern, *found in (
        (_LOOPED, "loop", "repeated itself", "The model got stuck in the same words."),
        (_MEMORY, "memory", "does not have enough memory", "There is not enough free memory for this model."),
        (_LOAD, "start", "does not start", "The model did not start."),
        (_LIMIT, "limit", "reached a limit", "The limit of this model or subscription is reached for now."),
        (_LOGIN, "login", "does not accept the login", "Look at its key or login under Settings."),
        (_SLOW, "slow", "took too long to answer", "The model did not answer in time."),
        (_AWAY, "away", "does not answer", "The model server cannot be reached."),
    ):
        if pattern.search(error):
            return tuple(found)
    return _NOT_MODEL, "gave an error", ""


def _seconds(moment) -> float:
    return moment.replace(tzinfo=timezone.utc).timestamp() if moment else 0.0


def failed_tasks() -> list[dict]:
    """The last run of every Task that is not in the bin."""
    from core.database import ScheduledTask, SessionLocal, TaskRun
    from sqlalchemy import func

    with SessionLocal() as db:
        newest = (db.query(TaskRun.task_id, func.max(TaskRun.started_at).label("at"))
                  .filter(TaskRun.status.in_(("success", "error"))).group_by(TaskRun.task_id).subquery())
        rows = (db.query(TaskRun.id, TaskRun.task_id, TaskRun.status, TaskRun.error, TaskRun.started_at, TaskRun.finished_at, ScheduledTask.name).join(ScheduledTask, ScheduledTask.id == TaskRun.task_id)
                .join(newest, (newest.c.task_id == TaskRun.task_id) & (newest.c.at == TaskRun.started_at)).all())
        return [{"id": row.task_id, "run": row.id, "name": row.name or "Untitled", "ok": row.status == "success",
                 "error": row.error or "", "at": _seconds(row.finished_at or row.started_at)} for row in rows]


def look_for_search() -> str:
    from src.service_health import searxng_health
    from src.settings import load_settings

    return {"ok": ON, "disabled": OFF}.get(searxng_health(load_settings())["status"], WRONG)


def has_cloud() -> bool:
    from core.database import ModelEndpoint, SessionLocal
    from src.project_threads.models import is_cloud

    with SessionLocal() as db:
        found = [row.id for row in db.query(ModelEndpoint.id, ModelEndpoint.is_enabled).all() if row.is_enabled]
    return any(is_cloud(endpoint_id) for endpoint_id in found)


def where_is(endpoint_id: str) -> str:
    from src.project_threads.models import is_cloud

    return CLOUD if is_cloud(endpoint_id) else LOCAL


class ProblemWatch:
    """store: gives the projects, or None while nobody uses them. updates: gives the state of the updates."""

    def __init__(self, problems: Problems, log: LogProblems, data: Path, store: Callable, updates: Callable[[], dict],
                 tasks: Callable[[], list[dict]] = failed_tasks, search: Callable[[], str] = look_for_search,
                 where: Callable[[str], str] = where_is, cloud: Callable[[], bool] = has_cloud,
                 clock: Callable[[], float] = time.monotonic) -> None:
        from routes.laptop_meter_routes import LaptopMeter

        self.problems = problems
        self._log = log
        self._store = store
        self._updates = updates
        self._tasks = tasks
        self._search = search
        self._where = where
        self._cloud = cloud
        self._clock = clock
        self._meter = LaptopMeter(data / "laptop-meter.json", clock)
        self._models = LaptopMeter(data / "laptop-models" / "state.json", clock)
        self._programs = LaptopMeter(data / "laptop-programs.json", clock)
        self._last_event: Optional[int] = None
        self._missed: dict[str, int] = {}
        self._since: dict[str, float] = {}
        self._checks: dict[str, str] = {}
        self._checked_at = 0.0
        self._next_check = self._next_prune = 0.0

    # Work with models, by threads and main chats

    def _memory_hint(self) -> str:
        """Who has the memory of the graphics card, when a local model does not fit."""
        meter, programs = self._meter.read(), self._programs.read()
        gpu = meter.get("gpu") if meter["available"] and not meter["stale"] else None
        if not gpu or not programs["available"] or programs["stale"]:
            return ""
        hint = f" {max(0, gpu['total_mb'] - gpu['used_mb']) / 1024:.0f} GB of GPU memory is free."
        others = [program for group in programs.get("groups", []) if group["id"] not in ("odysseus", "windows")
                  for program in group.get("programs", [])]
        most = max(others, key=lambda program: program.get("gpu_memory") or 0, default=None)
        if most and most.get("gpu_memory", 0) >= 1024 ** 3:
            hint += f" {most['name']} uses {most['gpu_memory'] / 1024 ** 3:.0f} GB."
        return hint

    def _model_failed(self, chat: dict, project: str, model: str, error: str, mark: str, at: float, status: str) -> None:
        kind, words, meaning = kind_of(error)
        where = self._where(chat["endpoint_id"])
        name = model.rsplit("/", 1)[-1] or "The model"
        # An error that nobody knows says nothing about other chats.
        key = f"model:{kind}:{model}" if kind != _NOT_MODEL else f"model:{kind}:{chat['id']}"
        if kind in ("memory", "start") and where == LOCAL:
            meaning += self._memory_hint()
        title = chat["title"] if chat["kind"] == "thread" else f"Main chat of {project}"
        self.problems.report(
            key, mark, source=where, title=f"{name} {words}", status=status, why=meaning or error, detail=error, at=at,
            text=f"{title}: {error}"[:300], project_id=chat["project_id"], chat_id=chat["id"], quiet=chat["kind"] == "thread",
            action="laptop" if where == LOCAL and kind in ("memory", "start", "away") else "chat", target=self._target(chat))

    @staticmethod
    def _target(chat: dict) -> str:
        return "dashboard" if chat["is_dashboard"] else f"{chat['project_id']}/{chat['id'] if chat['kind'] == 'thread' else ''}"

    def _look_at_chats(self, store) -> None:
        chats = {chat["id"]: chat for chat in store.all_chats()}
        if self._last_event is None:
            self._last_event = store.last_event_id()
        events = store.model_events(self._last_event)
        self._last_event = max((event["id"] for event in events), default=self._last_event)
        latest: dict[str, dict] = {}
        for event in events:
            chat = chats.get(event["chat_id"])
            if chat is None or event["data"].get("error") == "stopped":
                continue
            latest[chat["id"]] = event
            if not event["ok"]:
                self._model_failed(chat, chat["project_name"], event["data"].get("model") or chat["model"], event["data"].get("error") or "",
                                   f"event {event['id']}", event["created_at"], TRYING)
        now = time.time()
        for chat in chats.values():
            if chat["status"] != "error" or chat["resolved_at"] or now - chat["updated_at"] > FRESH_SECONDS:
                continue
            failed = store.last_model_event(chat)
            if failed and not failed["ok"]:
                self._model_failed(chat, chat["project_name"], failed["data"].get("model") or chat["model"],
                                   failed["data"].get("error") or chat["error"], f"event {failed['id']}", chat["updated_at"], NEEDS)
            else:
                title = chat["title"] if chat["kind"] == "thread" else f"The main chat of {chat['project_name']}"
                self.problems.report(f"chat:{chat['id']}", f"stop {chat['updated_at']}", source="Projects", title=f"{title} stopped with an error",
                                     why=chat["error"], detail=chat["error"], action="chat", target=self._target(chat),
                                     project_id=chat["project_id"], chat_id=chat["id"], at=chat["updated_at"], quiet=chat["kind"] == "thread")
        self._look_for_solved(chats, latest)

    def _look_for_solved(self, chats: dict[str, dict], latest: dict[str, dict]) -> None:
        def stuck(chat_id: str) -> bool:
            chat = chats.get(chat_id)
            return bool(chat) and chat["status"] == "error" and not chat["resolved_at"]

        for start in ("model:", "chat:"):
            for key in self.problems.open_keys(start):
                hit = self.problems.chats_of(key)
                if any(stuck(chat_id) for chat_id in hit):
                    continue
                worked = any(latest[chat_id]["ok"] for chat_id in hit if chat_id in latest)
                busy = any(chats[chat_id]["status"] in ("queued", "running") for chat_id in hit if chat_id in chats)
                if worked:
                    self.problems.solve(key, "It worked the next time")
                elif not busy:
                    self.problems.solve(key, "The chat went on, or you closed it")

    def _look_at_projects(self, store) -> None:
        self._checks["GitHub"] = ON if store.github_secrets() else OFF
        seen = set()
        for schedule in store.all_schedules():
            note = schedule["note"]
            if note.startswith("Did not start"):
                key = f"schedule:{schedule['id']}"
                seen.add(key)
                self.problems.report(key, f"{schedule['next_at']} {note}", source="Schedules", title=f"{schedule['task'][:80]} did not run",
                                     why=note, action="schedule", target=f"{schedule['project_id']}/{schedule['id']}",
                                     project_id=schedule["project_id"])
        for code in store.github_notes():
            key = f"github:{code['project_id']}:{code['repo_path']}"
            seen.add(key)
            self.problems.report(key, code["github_note"], source="GitHub", title=f"{code['name']} has a problem with GitHub",
                                 why=code["github_note"], action="project", target=code["project_id"], project_id=code["project_id"])
        for start in ("schedule:", "github:"):
            for key in self.problems.open_keys(start):
                if key not in seen:
                    self.problems.solve(key, "It works again")

    def _look_at_tasks(self) -> None:
        for task in self._tasks():
            key = f"task:{task['id']}"
            if task["ok"]:
                self.problems.solve(key, "It ran again without an error")
            elif time.time() - task["at"] < FRESH_SECONDS:
                self.problems.report(key, task["run"], source="Schedules", title=f"The task {task['name']} went wrong",
                                     why=task["error"][:300], detail=task["error"], action="task", target=task["id"], at=task["at"])

    def _look_at_update(self) -> None:
        run = self._updates().get("run") or {}
        if run.get("status") in ("failed", "recovery_needed"):
            said = str(run.get("message") or "")
            self.problems.report("update", str(run.get("started_at")), source="Updates", title="The update of Odysseus did not work",
                                 why="Odysseus runs the version from before again." if said in ("", "restored") else said, action="updates")
        elif run:
            self.problems.solve("update", "The next update worked")

    # Does everything still run

    def _look_at_models(self) -> str:
        """The models server of the laptop. What is written there about a click of the user is no problem."""
        state = self._models.read()
        if not state["available"] or state["stale"]:
            return OFF
        wrong = {}
        if "did not start" in str(state.get("error") or ""):
            wrong["laptop:server"] = ("The local models do not start", state["error"])
        for model in state.get("models", []):
            if model.get("error"):
                word = "was not downloaded" if model.get("status") == "failed" else "does not start"
                wrong[f"laptop:{model['id']}"] = (f"{model['id']} {word}", model["error"])
        for key, (title, error) in wrong.items():
            since = self._since.setdefault(key, time.time())
            hint = self._memory_hint() if _MEMORY.search(error) else ""
            self.problems.report(key, str(since), source=LOCAL, title=title, why=error + hint, detail=error, action="laptop")
        for key in self.problems.open_keys("laptop:"):
            if key not in wrong:
                self._since.pop(key, None)
                self.problems.solve(key, "It works again")
        for key in [key for key in self._since if key.startswith("laptop:") and key not in wrong]:
            del self._since[key]
        return WRONG if wrong else ON if state.get("server") == "running" else OFF

    def _check(self, name: str, state: str, title: str, why: str, action: str = "") -> None:
        """A part that has to answer every minute."""
        key = f"check:{name}"
        if state != WRONG:
            self._missed.pop(key, None)
            self._since.pop(key, None)
            self.problems.solve(key, "It works again" if state == ON else "It is switched off")
        else:
            missed = self._missed[key] = self._missed.get(key, 0) + 1
            since = self._since.setdefault(key, time.time())
            if missed < TRYING_AFTER:
                # One missed answer says nothing yet, so the page keeps what it showed.
                state = self._checks.get(name, OFF)
            else:
                self.problems.report(key, str(since), source=name, title=title, why=why, action=action, at=since,
                                     status=NEEDS if missed >= NEEDS_AFTER else TRYING)
        self._checks[name] = state

    def check(self) -> None:
        meter = self._meter.read()
        companion = OFF if not meter["available"] else WRONG if meter["stale"] else ON
        self._check("Odysseus Companion", companion, "Odysseus Companion is not running",
                    "Without it there are no local models, updates and notifications. Start it again on the laptop, or restart the laptop.")
        self._checks[LOCAL] = self._look_at_models()
        self._check("Web search", self._search(), "Web search does not answer", "Chats and threads cannot search the web now.")
        self._checks[CLOUD] = ON if self._cloud() else OFF
        self._checked_at = time.time()

    def state(self) -> dict:
        """What the page shows above the list."""
        groups = self.problems.list()
        for item in groups[NEEDS]:
            item["stuck"] = self.stuck_chats(item["id"])
        wrong = {item["source"] for status in (NEEDS, TRYING) for item in groups[status]}
        names = [LOCAL, "Odysseus Companion", "Web search", CLOUD, "Schedules", "GitHub", "Updates"]
        parts = [{"name": name, "state": WRONG if name in wrong else self._checks.get(name, ON)} for name in names]
        return {"groups": groups, "parts": parts, "checked_at": self._checked_at}

    def stuck_chats(self, problem_id: int) -> list[str]:
        """The chats that stopped by this problem and still wait."""
        store, hit = self._store(), self.problems.chats_of_id(problem_id)
        chats = [store.get_chat(chat_id) for chat_id in hit] if store else []
        return [chat["id"] for chat in chats if chat and chat["status"] == "error" and not chat["resolved_at"]]

    # The rounds

    def look(self) -> None:
        """Each part has its own try, so one that fails does not hide the others."""
        self._attempt("the log", lambda: self._log.flush_to(self.problems))
        store = self._store()
        if store is not None:
            self._attempt("the chats", lambda: self._look_at_chats(store))
        if self._clock() < self._next_check:
            return
        self._next_check = self._clock() + CHECK_SECONDS
        if store is not None:
            self._attempt("the projects", lambda: self._look_at_projects(store))
        for name, work in (("the tasks", self._look_at_tasks), ("the update", self._look_at_update), ("what runs", self.check)):
            self._attempt(name, work)
        if self._clock() >= self._next_prune:
            self._next_prune = self._clock() + PRUNE_SECONDS
            self._attempt("old problems", self.problems.prune)

    @staticmethod
    def _attempt(name: str, work: Callable[[], None]) -> None:
        try:
            work()
        except Exception:
            # A warning and not an error, or it would report itself every few seconds.
            logger.warning("Could not look for problems in %s", name, exc_info=True)

    async def watch(self) -> None:
        while True:
            await asyncio.to_thread(self.look)
            await asyncio.sleep(LOOK_SECONDS)


def start_log(log: LogProblems) -> None:
    """Listen to everything. The web server keeps its errors out of the root logger."""
    root, server = logging.getLogger(), logging.getLogger("uvicorn.error")
    root.addHandler(log)
    if not _reaches_root(server):
        server.addHandler(log)


def _reaches_root(log: logging.Logger) -> bool:
    while log and log.parent:
        if not log.propagate:
            return False
        log = log.parent
    return True


def problems_path(data: str) -> str:
    return os.path.join(data, "logs", "problems.db")
