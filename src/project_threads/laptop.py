"""Tell Odysseus Companion on Windows when a thread needs the user and when one is working.

Companion (scripts/companion_projects.py) shows the notifications and keeps the laptop
awake. The two sides only share small files in the data folder, like the laptop meter.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from core.atomic_io import atomic_write_json

from .store import ACTIVE_STATUSES, ASKING, WAITING, Store

logger = logging.getLogger(__name__)

STATE_FILE = "laptop-projects.json"
SETTINGS_FILE = "laptop-projects-settings.json"
ANSWER_FILE = "laptop-projects-companion.json"
LOOK_SECONDS = 2
# Companion trusts the state only while it keeps changing.
BEAT_SECONDS = 10
# An open thread asks for its messages every 1 to 4 seconds.
ON_SCREEN_SECONDS = 6
KEEP_NEWS = 20
SETTINGS = {"notify": True, "keep_awake": True}

PULL_NEWS = {
    "green": "Tests are green, ready to merge",
    "held": "Look at this before it merges",
    "failed": "The tests stay red",
    "conflict": "In conflict with newer code, you have to choose",
    "blocked": "Could not be sent to GitHub",
}


def _has_changes(chat: dict) -> bool:
    return bool(chat["base_commit"]) and chat["head_commit"] != chat["base_commit"]


def _mark(chat: dict) -> list:
    """What makes news new. Not the text, else other words in a new version would tell everything again."""
    # A yes to a command is no new task, so the next command is known by its own number.
    command = json.loads(chat["asked"])["id"] if chat["asked"] else ""
    return [chat["status"], chat["pr_state"], _has_changes(chat), chat["turn"], command]


def news_of(chat: dict) -> str:
    """Why this thread needs the user, or '' when it does not. What the user did is no news."""
    if chat["status"] == "error":
        return "Stopped with an error"
    if chat["status"] == ASKING:
        return f"Asks you: {chat['summary']}" if chat["summary"] else "Has a question for you"
    if chat["status"] == WAITING:
        return chat["summary"] or "Wants to run a command"
    if chat["status"] == "stopped":
        return "Stopped, because Odysseus restarted" if chat["error"].startswith("Odysseus restarted") else ""
    if chat["status"] != "done":
        return ""
    if chat["pr_state"]:
        return PULL_NEWS.get(chat["pr_state"], "") if _has_changes(chat) else ""
    if _has_changes(chat):
        return "Ready to merge"
    return "" if chat["merged_commit"] else "Finished, read its answer"


def _read(path: Path) -> dict:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return content if isinstance(content, dict) else {}


class LaptopNews:
    def __init__(self, store: Callable[[], Optional[Store]], folder: Path, clock=time.monotonic) -> None:
        self._store = store
        self._state_path = Path(folder) / STATE_FILE
        self._settings_path = Path(folder) / SETTINGS_FILE
        self._answer_path = Path(folder) / ANSWER_FILE
        self._clock = clock
        self._lock = threading.Lock()
        self._looked_at: dict[str, float] = {}
        self._written_at: Optional[float] = None
        saved = _read(self._state_path)
        # Without an earlier state everything is old, so nothing is told the first time.
        self._seen: Optional[dict] = saved.get("seen") if isinstance(saved.get("seen"), dict) else None
        self._news: list = saved.get("news") if isinstance(saved.get("news"), list) else []
        self._working = 0
        self.also_busy: Callable[[], bool] = lambda: False

    def settings(self) -> dict:
        saved = _read(self._settings_path)
        return {key: saved[key] if isinstance(saved.get(key), bool) else default
                for key, default in SETTINGS.items()}

    def change_settings(self, **wanted: Optional[bool]) -> None:
        with self._lock:
            new = {key: value for key, value in wanted.items() if value is not None}
            atomic_write_json(str(self._settings_path), {**self.settings(), **new})
            self._written_at = None

    def looked_at(self, chat_id: str) -> None:
        """The page with this thread is on the screen."""
        self._looked_at[chat_id] = self._clock()

    def _on_screen(self, chat_id: str) -> bool:
        return self._clock() - self._looked_at.get(chat_id, float("-inf")) <= ON_SCREEN_SECONDS

    def _add(self, **item) -> None:
        last = max((old["id"] for old in self._news), default=0)
        self._news = [*self._news, {"id": max(last + 1, int(time.time() * 1000)), "at": time.time(), **item}][-KEEP_NEWS:]
        self._written_at = None

    def test(self) -> None:
        with self._lock:
            self._add(title="Test notification", why="Notifications from Odysseus work", project="",
                      project_id="", chat_id="")
            self._write()

    def tell_problem(self, problem: dict) -> None:
        """Something went wrong that the user has to solve, see src/problems.py."""
        with self._lock:
            if self.settings()["notify"]:
                self._add(title=problem["title"], why=problem["why"][:300], project="", project_id="", chat_id="", problem_id=problem["id"])
                self._write()

    def tell_alert(self, alert: dict) -> None:
        """Proactive alert from a project chat or the dashboard, see src/project_threads/alerts.py."""
        with self._lock:
            if self.settings()["notify"]:
                title = f"{alert['source']}: {alert['title']}"[:200]
                why = (alert.get("body") or alert["level"])[:300]
                self._add(title=title, why=why, project="", project_id="", chat_id="")
                self._write()

    def look(self) -> None:
        with self._lock:
            store = self._store()
            if store is None:
                return
            threads = store.list_threads_with_turn()
            seen = {chat["id"]: _mark(chat) for chat in threads}
            if self._seen is None:
                self._written_at = None
            elif seen != self._seen:
                self._written_at = None
                if self.settings()["notify"]:
                    for chat in threads:
                        why = news_of(chat)
                        changed = self._seen.get(chat["id"]) != seen[chat["id"]]
                        if why and changed and not self._on_screen(chat["id"]):
                            self._add(title=chat["title"], why=why, project=chat["project_name"],
                                      project_id=chat["project_id"], chat_id=chat["id"])
            self._seen = seen
            self._looked_at = {key: at for key, at in list(self._looked_at.items()) if self._on_screen(key)}
            working = sum(chat["status"] in ACTIVE_STATUSES for chat in threads) + self.also_busy()
            if working != self._working:
                self._working, self._written_at = working, None
            if self._written_at is None or self._clock() - self._written_at >= BEAT_SECONDS:
                self._write()

    def _write(self) -> None:
        atomic_write_json(str(self._state_path), {
            "beat": time.time(), "working": self._working,
            "keep_awake": self.settings()["keep_awake"], "news": self._news, "seen": self._seen})
        self._written_at = self._clock()

    def show(self, companion: bool) -> dict:
        answer = _read(self._answer_path)
        return {**self.settings(), "companion": companion, "working": self._working,
                "awake": answer.get("awake") is True, "plugged_in": answer.get("plugged_in") is not False}

    async def watch(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.look)
            except Exception:
                logger.warning("Could not look for news of the threads", exc_info=True)
            await asyncio.sleep(LOOK_SECONDS)
