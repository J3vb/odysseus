"""Show updates of Odysseus and pass on which button was clicked.

Odysseus Companion on Windows does the work (scripts/companion_updates.py and
scripts/odysseus_update.py). This side can only ask for one of ACTIONS by name.
"""

import asyncio
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from core.atomic_io import atomic_write_json
from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_USER, require_admin
from routes.laptop_meter_routes import LaptopMeter
from src.constants import DATA_DIR, PROJECT_THREADS_DIR

logger = logging.getLogger(__name__)

UNANSWERED_AFTER_SECONDS = 60
IDLE_LOOK_SECONDS = 10
IDLE_LOOKS_NEEDED = 3
LOG_CHARACTERS = 100_000
UNFINISHED = ("running", "recovery_needed")


class UpdateAction(BaseModel):
    action: Literal["check", "install", "install_when_idle", "cancel", "rollback", "rollback_data"]


class UpdateSettings(BaseModel):
    auto: bool


def read_json(path: Path) -> dict:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return content if isinstance(content, dict) else {}


def count_threads(database: Path) -> int:
    if not database.exists():
        return 0
    connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True, timeout=2)
    try:
        query = "SELECT COUNT(*) FROM chats WHERE status IN ('queued', 'running')"
        return connection.execute(query).fetchone()[0]
    finally:
        connection.close()


def count_working(research_handler=None) -> dict:
    """Count what a restart would stop."""
    from routes.chat_routes import _active_streams
    from src import agent_runs

    chats = {chat for chat, run in list(agent_runs._RUNS.items()) if run.status == "running"}
    chats.update(list(_active_streams))
    if research_handler is not None:
        for chat, task in list(research_handler._active_tasks.items()):
            if task.get("status") == "running":
                chats.add(chat)
    return {"chats": len(chats), "threads": count_threads(Path(PROJECT_THREADS_DIR) / "projects.db")}


class OdysseusUpdates:
    """One lock for everything: clicks and watch() run in threads of their own and share the files."""

    def __init__(self, folder: Path, count=count_working, clock=time.monotonic):
        self._state_path = folder / "odysseus-update.json"
        self._request_path = folder / "odysseus-update-request.json"
        self._settings_path = folder / "odysseus-update-settings.json"
        self._log_path = folder / "odysseus-update.log"
        self._report_path = folder / "odysseus-update-companion.json"
        self._lock = threading.RLock()
        self._companion = LaptopMeter(folder / "laptop-meter.json", clock)
        self._count = count
        self._clock = clock
        self._request = None
        self._unanswered = None
        self._idle_looks = 0

    def _settings(self) -> dict:
        settings = read_json(self._settings_path)
        return {"auto": settings.get("auto") is True, "when_idle": settings.get("when_idle") is True}

    def _working(self) -> dict | None:
        try:
            return self._count()
        except Exception:
            logger.warning("Could not count what is still working", exc_info=True)
            return None

    @staticmethod
    def _progress(state: dict) -> tuple:
        return (state.get("run") or {}).get("started_at"), state.get("checked_at")

    def _waiting(self, state: dict) -> str | None:
        """Name the request that Odysseus Companion has not started on yet."""
        if not self._request:
            return None
        waited = self._clock() - self._request["at"]
        if self._request_path.exists():
            # A check that was already under way must not count as the answer.
            self._request["progress"] = self._progress(state)
        elif self._progress(state) != self._request["progress"]:
            self._request = None
            return None
        if waited <= UNANSWERED_AFTER_SECONDS:
            return self._request["action"]
        self._request_path.unlink(missing_ok=True)
        self._unanswered, self._request = self._request["action"], None
        return None

    def read(self) -> dict:
        with self._lock:
            state = read_json(self._state_path)
            settings = self._settings()
            meter = self._companion.read()
            update = state.get("available")
            return {
                "known": bool(state),
                "companion": meter["available"] and not meter["stale"],
                "checked_at": state.get("checked_at"),
                "error": state.get("error") or "",
                "current": state.get("current"),
                "update": update,
                "skipped": bool(update) and update["commit"] == state.get("skipped"),
                "can_go_back": bool(state.get("previous")),
                "can_go_back_data": bool(state.get("previous") and state.get("previous_backup")),
                "previous_at": state.get("previous_at"),
                "run": state.get("run"),
                "waiting": self._waiting(state),
                "unanswered": self._unanswered,
                "companion_problem": str(read_json(self._report_path).get("problem") or "")[:300],
                "when_idle": bool(update) and settings["when_idle"],
                "auto": settings["auto"],
                "working": self._working(),
            }

    def set_auto(self, auto: bool) -> None:
        with self._lock:
            atomic_write_json(str(self._settings_path), {**self._settings(), "auto": auto})

    def _set_when_idle(self, wanted: bool) -> None:
        atomic_write_json(str(self._settings_path), {**self._settings(), "when_idle": wanted})

    def act(self, action: str) -> None:
        with self._lock:
            self._act(action)

    def _act(self, action: str) -> None:
        if action == "cancel":
            self._set_when_idle(False)
            return
        now = self.read()
        if not now["companion"]:
            raise HTTPException(409, "Odysseus Companion is not running on the laptop.")
        if now["waiting"] or (now["run"] or {}).get("status") == "running":
            raise HTTPException(409, "Odysseus is already being updated or checked.")
        if action.startswith("install") and not now["update"]:
            raise HTTPException(409, "There is no update.")
        if action == "rollback" and not now["can_go_back"]:
            raise HTTPException(409, "There is no previous version.")
        if action == "rollback_data" and not now["can_go_back_data"]:
            raise HTTPException(409, "There is no backup from before the update.")
        if action == "install_when_idle":
            self._idle_looks = 0
            self._set_when_idle(True)
            return
        if action != "check":
            self._set_when_idle(False)
        self._unanswered = None
        progress = self._progress(read_json(self._state_path))
        self._request = {"action": action, "at": self._clock(), "progress": progress}
        atomic_write_json(str(self._request_path), {"action": action})

    def log(self) -> str:
        try:
            return self._log_path.read_text(encoding="utf-8", errors="replace")[-LOG_CHARACTERS:]
        except OSError:
            return ""

    def install_when_idle(self) -> None:
        """Start a waiting update once nothing has been working for a while."""
        with self._lock:
            self._install_when_idle()

    def _install_when_idle(self) -> None:
        now = self.read()
        run = now["run"] or {}
        wanted = now["when_idle"] or (now["auto"] and not now["skipped"])
        tried = now["update"] and run.get("status") == "failed" and run["to"] == now["update"]["commit"]
        ready = (
            wanted
            and now["update"]
            and now["companion"]
            and not now["error"]
            and not now["waiting"]
            and run.get("status") not in UNFINISHED
            and (now["when_idle"] or not tried)
        )
        if not ready or now["working"] is None or any(now["working"].values()):
            self._idle_looks = 0
            return
        self._idle_looks += 1
        if self._idle_looks >= IDLE_LOOKS_NEEDED:
            self._idle_looks = 0
            self.act("install")

    async def watch(self) -> None:
        while True:
            await asyncio.sleep(IDLE_LOOK_SECONDS)
            try:
                await asyncio.to_thread(self.install_when_idle)
            except Exception:
                logger.warning("Could not look for a waiting update", exc_info=True)


def require_person(request: Request) -> None:
    """A model may use other admin routes through its tools, but not replace Odysseus."""
    user = getattr(request.state, "current_user", None)
    if request.headers.get(INTERNAL_TOOL_HEADER) or user == INTERNAL_TOOL_USER:
        raise HTTPException(403, "Only a person can do this")


def setup_odysseus_update_routes(updates: OdysseusUpdates) -> APIRouter:
    router = APIRouter(
        prefix="/api/odysseus-update",
        tags=["odysseus-update"],
        dependencies=[Depends(require_admin), Depends(require_person)],
    )

    @router.get("")
    def get_update() -> dict:
        return updates.read()

    @router.post("")
    def post_update(body: UpdateAction) -> dict:
        updates.act(body.action)
        return updates.read()

    @router.put("/settings")
    def put_settings(body: UpdateSettings) -> dict:
        updates.set_auto(body.auto)
        return updates.read()

    @router.get("/log", response_class=PlainTextResponse)
    def get_log() -> str:
        return updates.log()

    return router


def default_updates(research_handler=None) -> OdysseusUpdates:
    return OdysseusUpdates(Path(DATA_DIR), lambda: count_working(research_handler))
