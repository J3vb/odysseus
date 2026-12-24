"""What goes wrong in Odysseus, in one list. The same error is one problem, with how often it came.

problem_watch.py looks for what is wrong and puts it here, routes/problem_routes.py shows it. States:
  needs    the user has to do something
  trying   Odysseus tries again by itself
  solved   it works again, or the user said so
  noted    an error in the log. Nobody can say if it matters, so it never gives a notification.
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
import time
import traceback
from collections import deque
from contextlib import contextmanager
from typing import Callable, Iterable, Optional

from src.project_threads.store import redact

NEEDS, TRYING, SOLVED, NOTED = "needs", "trying", "solved", "noted"
OPEN = (NEEDS, TRYING)
KEEP_DAYS = 30
KEEP_TIMES = 5_000
MOST_SHOWN = 30
MOST_WAITING = 500
SECRETS_SECONDS = 60
_TITLE, _WHY, _DETAIL = 200, 1_000, 8_000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS problems (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    title TEXT NOT NULL,
    why TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    muted INTEGER NOT NULL DEFAULT 0,
    told INTEGER NOT NULL DEFAULT 0,
    opened_at REAL NOT NULL,
    last_at REAL NOT NULL,
    solved_at REAL NOT NULL DEFAULT 0,
    solved_how TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS times (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    problem_id INTEGER NOT NULL REFERENCES problems(id) ON DELETE CASCADE,
    mark TEXT NOT NULL,
    at REAL NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    project_id TEXT NOT NULL DEFAULT '',
    chat_id TEXT NOT NULL DEFAULT '',
    UNIQUE (problem_id, mark)
);
CREATE INDEX IF NOT EXISTS times_problem ON times(problem_id, at);
"""


class Problems:
    def __init__(self, path: str, tell: Callable[[dict], None] = lambda problem: None,
                 secrets: Callable[[], Iterable[str]] = tuple, clock: Callable[[], float] = time.time) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._path = path
        self._tell = tell
        self._secrets = secrets
        self._clock = clock
        self._lock = threading.RLock()
        self._known: tuple[float, tuple[str, ...]] = (float("-inf"), ())
        with self._db() as db:
            db.executescript(_SCHEMA)
        os.chmod(path, 0o600)

    @contextmanager
    def _db(self):
        with self._lock:
            db = sqlite3.connect(self._path, timeout=10)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            try:
                with db:
                    yield db
            finally:
                db.close()

    # Writing

    def report(self, key: str, mark: str, *, source: str, title: str, status: str = NEEDS, why: str = "", detail: str = "",
               text: str = "", action: str = "", target: str = "", project_id: str = "", chat_id: str = "",
               at: Optional[float] = None, quiet: bool = False) -> bool:
        """One time that something went wrong. The same mark counts once, so it stays solved when the user said so.

        quiet: the user already hears about it in another way.
        """
        known = self._known_secrets()
        title, why, detail, text = (redact(value or "", known)[:most] for value, most in
                                    ((title, _TITLE), (why, _WHY), (detail, _DETAIL), (text or title, _WHY)))
        at = self._clock() if at is None else at
        with self._db() as db:
            old = db.execute("SELECT * FROM problems WHERE key = ?", (key,)).fetchone()
            seen = old and db.execute("SELECT 1 FROM times WHERE problem_id = ? AND mark = ?", (old["id"], mark)).fetchone()
            if seen and (old["status"] not in OPEN or (old["status"], old["why"], old["detail"]) == (status, why, detail)):
                return False
            if old is None:
                problem_id = db.execute(
                    "INSERT INTO problems (key, source, status, title, opened_at, last_at) VALUES (?,?,?,?,?,?)",
                    (key, source, status, title, at, at)).lastrowid
            else:
                problem_id = old["id"]
                if old["status"] == SOLVED:
                    db.execute("UPDATE problems SET opened_at = ?, told = 0, solved_at = 0, solved_how = '' WHERE id = ?", (at, problem_id))
                elif old["status"] == NEEDS and status == TRYING:
                    status = NEEDS
            db.execute("UPDATE problems SET source = ?, status = ?, title = ?, why = ?, detail = ?, action = ?, target = ?, "
                       "last_at = MAX(last_at, ?) WHERE id = ?", (source, status, title, why, detail, action, target, at, problem_id))
            if not seen:
                self._add_time(db, problem_id, mark, at, "wrong", text, project_id, chat_id)
        self._tell_once(problem_id, quiet)
        return not seen

    def _known_secrets(self) -> tuple[str, ...]:
        if time.monotonic() - self._known[0] > SECRETS_SECONDS:
            self._known = (time.monotonic(), tuple(self._secrets()))
        return self._known[1]

    @staticmethod
    def _add_time(db, problem_id: int, mark: str, at: float, kind: str, text: str, project_id: str = "", chat_id: str = "") -> None:
        db.execute("INSERT OR IGNORE INTO times (problem_id, mark, at, kind, text, project_id, chat_id) VALUES (?,?,?,?,?,?,?)",
                   (problem_id, mark, at, kind, text, project_id, chat_id))

    def _tell_once(self, problem_id: int, quiet: bool) -> None:
        with self._db() as db:
            row = db.execute("SELECT * FROM problems WHERE id = ?", (problem_id,)).fetchone()
            if row["status"] != NEEDS or row["told"]:
                return
            db.execute("UPDATE problems SET told = 1 WHERE id = ?", (problem_id,))
            if row["muted"] or quiet:
                return
            self._add_time(db, problem_id, f"told {row['opened_at']}", self._clock(), "told", "You got a notification")
        self._tell(dict(row))

    def solve(self, key: str, how: str) -> None:
        with self._db() as db:
            row = db.execute(f"SELECT id FROM problems WHERE key = ? AND status IN {OPEN}", (key,)).fetchone()
            if row:
                self._solve(db, row["id"], how)

    def _solve(self, db, problem_id: int, how: str) -> None:
        now = self._clock()
        db.execute("UPDATE problems SET status = ?, solved_at = ?, solved_how = ? WHERE id = ?", (SOLVED, now, how, problem_id))
        self._add_time(db, problem_id, f"solved {now}", now, "solved", how)

    def mark_solved(self, problem_id: int) -> None:
        with self._db() as db:
            if db.execute("SELECT 1 FROM problems WHERE id = ? AND status != ?", (problem_id, SOLVED)).fetchone():
                self._solve(db, problem_id, "You marked it as solved")

    def mute(self, problem_id: int, muted: bool) -> None:
        with self._db() as db:
            db.execute("UPDATE problems SET muted = ? WHERE id = ?", (int(muted), problem_id))

    def prune(self) -> None:
        before = self._clock() - KEEP_DAYS * 86400
        with self._db() as db:
            # What is still wrong stays, however old it is. The rest is kept as long as the log of the threads.
            db.execute(f"DELETE FROM problems WHERE last_at < ? AND solved_at < ? AND status NOT IN {OPEN}", (before, before))
            db.execute("DELETE FROM times WHERE at < ?", (before,))
            db.execute("DELETE FROM times WHERE id <= (SELECT MAX(id) FROM times) - ?", (KEEP_TIMES,))

    # Reading

    def open_keys(self, start: str) -> list[str]:
        with self._db() as db:
            rows = db.execute(f"SELECT key FROM problems WHERE status IN {OPEN} AND substr(key, 1, ?) = ?", (len(start), start)).fetchall()
        return [row["key"] for row in rows]

    def chats_of(self, key: str) -> list[str]:
        return self._chats("p.key = ?", key)

    def chats_of_id(self, problem_id: int) -> list[str]:
        return self._chats("p.id = ?", problem_id)

    def _chats(self, which: str, value) -> list[str]:
        """The chats that this problem hit since it opened."""
        with self._db() as db:
            rows = db.execute("SELECT DISTINCT t.chat_id FROM times t JOIN problems p ON p.id = t.problem_id "
                              f"WHERE {which} AND t.at >= p.opened_at AND t.chat_id != ''", (value,)).fetchall()
        return [row["chat_id"] for row in rows]

    def count(self) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM problems WHERE status = ?", (NEEDS,)).fetchone()[0]

    _FULL = ("SELECT p.*, (SELECT COUNT(*) FROM times t WHERE t.problem_id = p.id AND t.kind = 'wrong' AND t.at >= p.opened_at) AS count "
             "FROM problems p ")

    def list(self) -> dict[str, list[dict]]:
        with self._db() as db:
            return {status: [self._show(row) for row in db.execute(
                self._FULL + "WHERE p.status = ? ORDER BY MAX(p.last_at, p.solved_at) DESC LIMIT ?", (status, MOST_SHOWN))]
                for status in (NEEDS, TRYING, NOTED, SOLVED)}

    def get(self, problem_id: int) -> Optional[dict]:
        with self._db() as db:
            row = db.execute(self._FULL + "WHERE p.id = ?", (problem_id,)).fetchone()
            if row is None:
                return None
            times = db.execute("SELECT at, kind, text, project_id, chat_id FROM times WHERE problem_id = ? AND at >= ? "
                               "ORDER BY at DESC, id DESC LIMIT 20", (problem_id, row["opened_at"])).fetchall()
        return {**self._show(row), "detail": row["detail"], "times": [dict(item) for item in reversed(times)]}

    @staticmethod
    def _show(row) -> dict:
        shown = {key: row[key] for key in ("id", "source", "status", "title", "why", "action", "target", "count", "opened_at",
                                           "last_at", "solved_at", "solved_how")}
        return {**shown, "muted": bool(row["muted"])}

    def as_text(self) -> str:
        """For a model that is asked what went wrong."""
        names = {NEEDS: "Needs the user", TRYING: "Odysseus is trying again", SOLVED: "Solved", NOTED: "Errors in the log, may not matter"}
        parts = []
        for status, items in self.list().items():
            lines = [f"- {time.strftime('%Y-%m-%d %H:%M', time.localtime(item['last_at']))}, {item['source']}: {item['title']}"
                     f" ({item['count']} times). {item['why']} {item['solved_how']}".rstrip() for item in items[:10]]
            if lines:
                parts.append("\n".join([names[status] + ":", *lines]))
        return "\n\n".join(parts) or "[nothing went wrong in the last 30 days]"


class LogProblems(logging.Handler):
    """Collects the errors that the code writes in the log. They wait here for flush_to, so writing a log line stays quick."""

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self._waiting: deque[dict] = deque(maxlen=MOST_WAITING)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._waiting.append(self._read(record))
        except Exception:
            self.handleError(record)

    @staticmethod
    def _read(record: logging.LogRecord) -> dict:
        text, place = record.getMessage(), f"{record.name}:{record.lineno}"
        detail = f"{place}\n{text}"
        if record.exc_info and record.exc_info[1]:
            error = record.exc_info[1]
            frames = traceback.extract_tb(error.__traceback__)
            # Unexpected errors in a request all come from the same line of the web server.
            if frames:
                place = f"{type(error).__name__}:{os.path.basename(frames[-1].filename)}:{frames[-1].lineno}"
            detail = f"{text}\n{''.join(traceback.format_exception(error))[-_DETAIL + 500:]}"
            text = f"{type(error).__name__}: {error}" if text.startswith("Exception in ASGI") else text
        title = re.sub(r"\s+", " ", text).strip() or place
        return {"key": f"log:{place}", "title": title, "detail": detail, "at": record.created}

    def flush_to(self, problems: Problems) -> None:
        while self._waiting:
            item = self._waiting.popleft()
            problems.report(item["key"], str(item["at"]), source="Log", status=NOTED, title=item["title"],
                            detail=item["detail"], at=item["at"])
