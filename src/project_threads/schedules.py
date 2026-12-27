"""Tasks that start by themselves at a fixed time. The user makes them, or a chat when the user asks for it."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import date, datetime, timedelta
from datetime import time as clock
from typing import Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.model_reach import model_answers

from .git_ops import GitError
from .models import ModelUnavailable
from .pulls import Busy
from .store import ASKING, OPEN_STATUSES, WAITING, is_resolved
from .tools import ToolError

logger = logging.getLogger(__name__)

LOOK_SECONDS = 20
MAX_SCHEDULES = 30
_WEEKDAYS = {"daily": range(7), "weekdays": range(5), **{str(day): (day,) for day in range(7)}}
THREAD = "chat:"  # with the id of a thread behind it: go on with that thread
NEW_THREAD = {"kind": "thread", "endpoint_id": "", "model": ""}  # uses the model of the project
REPEATS = (*_WEEKDAYS, "once")
INTERVALS = ("every 15m", "every 30m", "every 1h", "every 2h", "every 4h", "every 6h", "every 12h")
MIN_INTERVAL_SECONDS = 5 * 60
MAX_INTERVAL_SECONDS = 24 * 60 * 60
_INTERVAL_RE = re.compile(r"^(?:every\s+)?(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours)$")
WAITS = "waits for the model server, then starts by itself"


def _parse_interval(value: str) -> Optional[tuple[str, int]]:
    if not isinstance(value, str):
        return None
    text = " ".join(value.strip().lower().split())
    if text in ("hourly", "every hour", "every 1 hour", "1 hour"):
        return "every 1h", 3600
    match = _INTERVAL_RE.match(text)
    if not match:
        return None
    amount, unit = int(match.group(1)), match.group(2)
    is_hour = unit.startswith("h")
    seconds = amount * (3600 if is_hour else 60)
    if not (MIN_INTERVAL_SECONDS <= seconds <= MAX_INTERVAL_SECONDS):
        return None
    if is_hour:
        return f"every {amount}h", seconds
    return (f"every {amount // 60}h" if amount % 60 == 0 else f"every {amount}m"), seconds


def clean_interval(value: str) -> str:
    """Canonicalize an interval repeat string, enforcing 5m to 24h in whole minutes or hours."""
    parsed = _parse_interval(value)
    if parsed is None:
        raise ToolError("Interval must be between 5 minutes and 24 hours, in whole minutes or hours (such as every 15m or every 2h)")
    return parsed[0]


def interval_seconds(repeat: str) -> Optional[int]:
    """Seconds between runs for an interval repeat, or None for clock-based repeats."""
    parsed = _parse_interval(repeat)
    return parsed[1] if parsed else None


def next_run(repeat: str, at: str, day: str, zone: str, after: float) -> Optional[float]:
    """The first moment after the given one, on the clock of the user. Nothing when a single moment is over."""
    try:
        where = ZoneInfo(zone)
        if (seconds := interval_seconds(repeat)) is not None:
            return after + seconds
        moment = clock.fromisoformat(at)
        if repeat == "once":
            found = datetime.combine(date.fromisoformat(day), moment, where).timestamp()
            return found if found > after else None
        today = datetime.fromtimestamp(after, where).date()
        for step in range(8):
            candidate = today + timedelta(days=step)
            if candidate.weekday() in _WEEKDAYS[repeat]:
                found = datetime.combine(candidate, moment, where).timestamp()
                if found > after:
                    return found
    except (ValueError, KeyError, ZoneInfoNotFoundError) as exc:
        raise ToolError("This time cannot be used") from exc
    return None


def is_zone(name: str) -> bool:
    try:
        return bool(ZoneInfo(name))
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False


def title_of(task: str) -> str:
    line = " ".join(task.strip().split("\n")[0].split())
    return line if len(line) <= 60 else line[:60].rsplit(" ", 1)[0] + "…"


class Schedules:
    def __init__(self, runner, now: Callable[[], float] = time.time) -> None:
        self._runner = runner
        self._store = runner.store
        self._now = now

    def save(self, project_id: str, schedule_id: int = 0, **fields) -> dict:
        upcoming = self.check(fields)
        if not schedule_id and len(self._store.list_schedules(project_id)) >= MAX_SCHEDULES:
            raise ToolError(f"A project can have {MAX_SCHEDULES} scheduled tasks at most")
        return self._store.save_schedule(project_id, schedule_id, {**fields, "next_at": upcoming, "is_on": 1, "note": ""})

    def now(self) -> float:
        return self._now()

    def check(self, fields: dict) -> float:
        """The first time that this task would start."""
        upcoming = next_run(fields["repeat"], fields["at"], fields["day"], fields["zone"], self._now())
        if upcoming is None:
            raise ToolError("This moment is already over")
        return upcoming

    def switch(self, schedule: dict, on: bool) -> dict:
        upcoming = next_run(*(schedule[key] for key in ("repeat", "at", "day", "zone")), self._now()) if on else None
        if on and upcoming is None:
            raise ToolError("This moment is already over. Change the time first.")
        self._store.update_schedule(schedule["id"], is_on=int(on), next_at=upcoming or 0, note="")
        return self._store.get_schedule(schedule["id"])

    def go_on(self, project_id: str) -> None:
        """The project comes back from the archive. What it missed there does not start."""
        for schedule in self._store.list_schedules(project_id):
            if not schedule["is_on"] or schedule["next_at"] > self._now():
                continue
            upcoming = next_run(*(schedule[key] for key in ("repeat", "at", "day", "zone")), self._now())
            self._store.update_schedule(schedule["id"], next_at=upcoming or 0, is_on=int(upcoming is not None), note=(
                "" if upcoming else "Did not start: the project was archived at that moment"))

    async def look(self) -> None:
        """Start what is due. Times that passed while the laptop was off or its model server was away count once."""
        servers: dict[str, bool] = {}
        for schedule in self._store.due_schedules(self._now()):
            away = await self._is_model_away(schedule, servers)
            if self._store.get_schedule(schedule["id"]) != schedule:
                continue  # changed or removed in the meantime, the next look sees that
            if away:
                if schedule["note"] != WAITS:
                    self._store.update_schedule(schedule["id"], note=WAITS)
                continue
            # Written down first, so a task that goes wrong is not tried again every few seconds.
            self._move_on(schedule)
            try:
                self.run(schedule)
            except (ToolError, Busy, GitError) as exc:
                self._store.update_schedule(schedule["id"], note=f"Did not start: {exc}")
                self._store.log(schedule["project_id"], "", "schedule", ok=False, text=title_of(schedule["task"]), error=str(exc))

    def _move_on(self, schedule: dict) -> None:
        upcoming = next_run(*(schedule[key] for key in ("repeat", "at", "day", "zone")), self._now())
        self._store.update_schedule(schedule["id"], next_at=upcoming or 0, is_on=int(upcoming is not None))

    async def _is_model_away(self, schedule: dict, servers: dict[str, bool]) -> bool:
        """Every server is asked once per look. What is wrong besides that, the start itself tells."""
        project, target = self._store.get_project(schedule["project_id"]), schedule["target"]
        chat = self._store.main_chat(project["id"]) if target == "main" else \
            self._store.get_chat(target[len(THREAD):]) if target.startswith(THREAD) else NEW_THREAD
        if chat is None:
            return False
        try:
            url = await asyncio.to_thread(self._runner.model_url, project, chat)
        except ModelUnavailable:
            return False
        if url not in servers:
            servers[url] = await model_answers(url)
        return not servers[url]

    def run_now(self, schedule: dict) -> str:
        """The user starts it. When it was still waiting, this was the missed time."""
        chat_id = self.run(schedule)
        if schedule["is_on"] and schedule["next_at"] <= self._now():
            self._move_on(schedule)
        return chat_id

    def run(self, schedule: dict) -> str:
        store, runner = self._store, self._runner
        project, meta = store.get_project(schedule["project_id"]), {"from": "schedule"}
        if schedule["target"] == "main":
            chat_id = store.main_chat(project["id"])["id"]
            runner.tell(chat_id, schedule["task"], meta)
        elif schedule["target"].startswith(THREAD):
            chat_id = schedule["target"][len(THREAD):]
            chat = store.get_chat(chat_id)
            if chat is None:
                raise ToolError("the thread does not exist any more")
            if chat["status"] in (ASKING, WAITING):
                raise ToolError("the thread waits for your answer")
            runner.tell(chat_id, schedule["task"], meta)
        else:
            last = store.get_chat(schedule["last_chat_id"]) if schedule["last_chat_id"] else None
            if last and last["status"] in OPEN_STATUSES and not is_resolved(last):
                raise ToolError("the thread of the last time is not finished yet")
            chat_id = runner.start_thread(project, title_of(schedule["task"]), schedule["task"], meta=meta)["id"]
            if last and last["head_commit"] == last["base_commit"]:
                store.mark_chat(last["id"], resolved_at=self._now())
        store.update_schedule(schedule["id"], last_at=self._now(), last_chat_id=chat_id, note="")
        store.log(project["id"], chat_id, "schedule", text=title_of(schedule["task"]))
        return chat_id


async def watch(runner: Callable[[], Optional[object]]) -> None:
    """Runs as long as Odysseus runs. The runner is missing while nobody has used projects."""
    while True:
        try:
            current = runner()
            if current is not None:
                current.go_on()
                await current.schedules.look()
                current.pictures.look()
                current.messages.look()
                current.news.look()
        except Exception:
            logger.warning("Could not look at the scheduled tasks", exc_info=True)
        await asyncio.sleep(LOOK_SECONDS)
