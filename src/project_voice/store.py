"""What was said, per project. The main chat only gets the work that was handed over."""
from __future__ import annotations

import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Callable

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    after_message INTEGER NOT NULL,
    started_at REAL NOT NULL,
    ended_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS conversations_project ON conversations(project_id, started_at);
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS turns_conversation ON turns(conversation_id, id);
"""


class Store:
    def __init__(self, folder: str) -> None:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        self._path = os.path.join(folder, "voice.db")
        self._lock = threading.RLock()
        with self._db() as db:
            db.executescript(_SCHEMA)
        os.chmod(self._path, 0o600)

    @contextmanager
    def _db(self):
        with self._lock:
            db = sqlite3.connect(self._path, timeout=30)
            db.row_factory = sqlite3.Row
            try:
                with db:
                    yield db
            finally:
                db.close()

    def start(self, project_id: str, after_message: int) -> str:
        conversation_id, now = uuid.uuid4().hex, time.time()
        with self._db() as db:
            db.execute("INSERT INTO conversations VALUES (?, ?, ?, ?, ?)",
                       (conversation_id, project_id, after_message, now, now))
        return conversation_id

    def forget_deleted(self, exists: Callable[[str], object]) -> None:
        """Remove what was said in projects that are deleted."""
        with self._db() as db:
            for row in db.execute("SELECT DISTINCT project_id FROM conversations").fetchall():
                if not exists(row["project_id"]):
                    db.execute("DELETE FROM turns WHERE conversation_id IN "
                               "(SELECT id FROM conversations WHERE project_id = ?)", (row["project_id"],))
                    db.execute("DELETE FROM conversations WHERE project_id = ?", (row["project_id"],))

    def add(self, conversation_id: str, role: str, content: str) -> None:
        now = time.time()
        with self._db() as db:
            db.execute("INSERT INTO turns (conversation_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                       (conversation_id, role, content, now))
            db.execute("UPDATE conversations SET ended_at = ? WHERE id = ?", (now, conversation_id))

    def recent(self, project_id: str, count: int) -> list[dict]:
        """The last things that were said in this project, also in earlier conversations."""
        with self._db() as db:
            rows = db.execute(
                "SELECT role, content FROM turns JOIN conversations ON conversations.id = conversation_id "
                "WHERE project_id = ? ORDER BY turns.id DESC LIMIT ?", (project_id, count)).fetchall()
        return [dict(row) for row in reversed(rows)]

    def list(self, project_id: str) -> list[dict]:
        """The conversations in which something was said, with the place they have in the main chat."""
        with self._db() as db:
            found = {row["id"]: {**dict(row), "turns": []} for row in db.execute(
                "SELECT id, after_message, started_at, ended_at FROM conversations "
                "WHERE project_id = ? ORDER BY started_at", (project_id,))}
            for row in db.execute(
                    "SELECT conversation_id, role, content FROM turns JOIN conversations "
                    "ON conversations.id = conversation_id WHERE project_id = ? ORDER BY turns.id", (project_id,)):
                found[row["conversation_id"]]["turns"].append({"role": row["role"], "content": row["content"]})
        return [item for item in found.values() if item["turns"]]
