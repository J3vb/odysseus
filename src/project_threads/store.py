"""Storage for projects, their chats and the activity log."""
from __future__ import annotations

import base64
import functools
import json
import os
import re
import sqlite3
import threading
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from typing import Any, Iterable, Optional

LOG_KEEP_DAYS = 30
RESOLVE_AFTER_S = 7 * 86400
LOG_MAX_BYTES = 2 * 1024**3
_PRUNE_EVERY = 500

ACTIVE_STATUSES = ("queued", "running")
ASKING = "asking"
WAITING = "waiting"
# Kinds of shown files that are not made to show: a picture that the user sent, and one that a model looked at.
SENT, SEEN = "sent", "seen"
KEEP_SEEN = 12
# A thread that waits for an answer is not finished, so its work is not sent or merged yet. WAITING is for a command.
OPEN_STATUSES = (*ACTIVE_STATUSES, ASKING, WAITING)

# The start of the lists of commands that a project always and never allows.
ALWAYS = ("npm test", "node --check", "node --test", "pytest", "python -m pytest", "git status", "git diff")
NEVER = ("git push", "sudo")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    repo_path TEXT NOT NULL,
    base_branch TEXT NOT NULL,
    main_endpoint_id TEXT NOT NULL DEFAULT '',
    main_model TEXT NOT NULL DEFAULT '',
    thread_endpoint_id TEXT NOT NULL DEFAULT '',
    thread_model TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL DEFAULT '',
    overview TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'idle',
    error TEXT NOT NULL DEFAULT '',
    endpoint_id TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    base_commit TEXT NOT NULL DEFAULT '',
    head_commit TEXT NOT NULL DEFAULT '',
    merged_commit TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    change_count TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS chats_project ON chats(project_id, created_at);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL REFERENCES chats(id),
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id),
    chat_id TEXT NOT NULL REFERENCES chats(id),
    model TEXT NOT NULL,
    is_local INTEGER NOT NULL,
    step INTEGER NOT NULL,
    tokens_in INTEGER NOT NULL,
    tokens_out INTEGER NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_project ON usage(project_id, created_at);
CREATE TABLE IF NOT EXISTS timing (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id),
    chat_id TEXT NOT NULL REFERENCES chats(id),
    kind TEXT NOT NULL,
    step INTEGER NOT NULL,
    seconds REAL NOT NULL,
    model TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS timing_chat ON timing(chat_id, id);
CREATE TABLE IF NOT EXISTS shown_files (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    chat_id TEXT NOT NULL REFERENCES chats(id),
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    size INTEGER NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (chat_id, name)
);
CREATE TABLE IF NOT EXISTS web_addresses (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    address TEXT NOT NULL,
    url TEXT NOT NULL,
    PRIMARY KEY (project_id, address)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id),
    text TEXT NOT NULL,
    source TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS notes_project ON notes(project_id, id);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    size INTEGER NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (project_id, name)
);
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES projects(id),
    task TEXT NOT NULL,
    repeat TEXT NOT NULL,
    at TEXT NOT NULL,
    day TEXT NOT NULL,
    zone TEXT NOT NULL,
    target TEXT NOT NULL,
    is_on INTEGER NOT NULL DEFAULT 1,
    next_at REAL NOT NULL,
    last_at REAL NOT NULL DEFAULT 0,
    last_chat_id TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS schedules_project ON schedules(project_id, id);
CREATE TABLE IF NOT EXISTS github_logins (
    owner TEXT PRIMARY KEY,
    login TEXT NOT NULL,
    secret TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS folders (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    repo_path TEXT NOT NULL,
    base_branch TEXT NOT NULL,
    github_repo TEXT NOT NULL DEFAULT '',
    github_public INTEGER NOT NULL DEFAULT 0,
    github_note TEXT NOT NULL DEFAULT '',
    github_problem TEXT NOT NULL DEFAULT '',
    auto_merge INTEGER NOT NULL DEFAULT 0,
    known_checks TEXT NOT NULL DEFAULT '[]',
    ignored_checks TEXT NOT NULL DEFAULT '[]',
    removed_at REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS home_addresses (
    address TEXT PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_keys (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    secret TEXT NOT NULL,
    PRIMARY KEY (project_id, name)
);
"""

# Columns that came later. A database from before gets them when it is opened.
_ADDED_COLUMNS = (
    ("projects", "github_repo", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "github_public", "INTEGER NOT NULL DEFAULT 0"),
    ("projects", "github_note", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "github_problem", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "auto_merge", "INTEGER NOT NULL DEFAULT 0"),
    ("projects", "known_checks", "TEXT NOT NULL DEFAULT '[]'"),
    ("projects", "ignored_checks", "TEXT NOT NULL DEFAULT '[]'"),
    ("projects", "commands_on", "INTEGER NOT NULL DEFAULT 1"),
    ("projects", "commands_ask", "INTEGER NOT NULL DEFAULT 1"),
    ("projects", "commands_always", f"TEXT NOT NULL DEFAULT '{json.dumps(ALWAYS)}'"),
    ("projects", "commands_never", f"TEXT NOT NULL DEFAULT '{json.dumps(NEVER)}'"),
    ("projects", "commands_home", "INTEGER NOT NULL DEFAULT 0"),
    # The user marked this project: its threads use the home network and the keys without a question.
    ("projects", "commands_home_always", "INTEGER NOT NULL DEFAULT 0"),
    ("chats", "asked", "TEXT NOT NULL DEFAULT ''"),
    ("chats", "inbox", "TEXT NOT NULL DEFAULT '[]'"),
    ("chats", "resolved_at", "REAL NOT NULL DEFAULT 0"),
    ("projects", "position", "INTEGER NOT NULL DEFAULT 0"),
    ("projects", "skills", "TEXT NOT NULL DEFAULT '[]'"),
    ("projects", "archived_at", "REAL NOT NULL DEFAULT 0"),
    ("projects", "connections", "TEXT NOT NULL DEFAULT '[]'"),
    ("projects", "connections_always", "TEXT NOT NULL DEFAULT '[]'"),
    ("chats", "news_at", "REAL NOT NULL DEFAULT 0"),
    ("projects", "zone", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "goal", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "main_thinking", "TEXT NOT NULL DEFAULT 'on'"),
    ("projects", "thread_thinking", "TEXT NOT NULL DEFAULT 'on'"),
    ("projects", "messages_on", "INTEGER NOT NULL DEFAULT 1"),
    ("projects", "messages_always", "TEXT NOT NULL DEFAULT '[]'"),
    ("projects", "is_dashboard", "INTEGER NOT NULL DEFAULT 0"),
    ("chats", "thinking", "TEXT NOT NULL DEFAULT 'on'"),
    ("chats", "answer_for", "TEXT NOT NULL DEFAULT '[]'"),
    ("chats", "folder", "TEXT NOT NULL DEFAULT ''"),
    ("chats", "restarts", "INTEGER NOT NULL DEFAULT 0"),
    ("chats", "code_note", "TEXT NOT NULL DEFAULT ''"),
    ("chats", "connections", "TEXT NOT NULL DEFAULT '[]'"),
    ("chats", "recap", "TEXT NOT NULL DEFAULT ''"),
    ("chats", "recap_until", "INTEGER NOT NULL DEFAULT 0"),
    ("chats", "short_until", "INTEGER NOT NULL DEFAULT 0"),
    ("projects", "checker_endpoint_id", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "checker_model", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "checker_thinking", "TEXT NOT NULL DEFAULT ''"),
    ("chats", "done_check", "TEXT NOT NULL DEFAULT ''"),
    ("chats", "pr_number", "INTEGER NOT NULL DEFAULT 0"),
    ("chats", "pr_state", "TEXT NOT NULL DEFAULT ''"),
    ("chats", "pr_note", "TEXT NOT NULL DEFAULT ''"),
    ("chats", "pr_problem", "TEXT NOT NULL DEFAULT ''"),
    ("chats", "pr_head", "TEXT NOT NULL DEFAULT ''"),
    ("chats", "pr_since", "REAL NOT NULL DEFAULT 0"),
    ("chats", "pr_checks", "TEXT NOT NULL DEFAULT '[]'"),
    ("chats", "pr_failure", "TEXT NOT NULL DEFAULT ''"),
    ("chats", "pr_tries", "INTEGER NOT NULL DEFAULT 0"),
    ("chats", "pr_turn", "INTEGER NOT NULL DEFAULT 0"),
    ("chats", "pr_approved", "INTEGER NOT NULL DEFAULT 0"),
    ("chats", "pr_heard", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "page_command", "TEXT NOT NULL DEFAULT ''"),
    ("projects", "page_address", "TEXT NOT NULL DEFAULT ''"),
    # When this thread first used the home network and the keys of the user. From then on it has no way out.
    ("chats", "home_since", "REAL NOT NULL DEFAULT 0"),
    # The user marked this thread: it uses the home network and the keys without a question.
    ("chats", "home_always", "INTEGER NOT NULL DEFAULT 0"),
)

# Until this column came, every command without internet of a project with the home network on got the network and the
# keys. Those threads can know a key too.
_USED_HOME_BEFORE = """
UPDATE chats SET home_since = ? WHERE kind = 'thread'
    AND (project_id IN (SELECT id FROM projects WHERE commands_home = 1) OR project_id IN (SELECT project_id FROM project_keys))
    AND EXISTS (SELECT 1 FROM messages WHERE chat_id = chats.id AND (meta LIKE '%"run_command"%' OR meta LIKE '%"prove_point"%'))
"""

# What belongs to a code folder. A project holds this for its first folder, the table folders for the others.
CODE_FIELDS = ("repo_path", "base_branch", "github_repo", "github_public", "github_note", "github_problem", "auto_merge",
               "known_checks", "ignored_checks")

# States of a pull request in which Odysseus keeps looking at GitHub.
WATCHED = ("testing", "green", "landing", "held", "failed", "conflict")

_LOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    ok INTEGER NOT NULL DEFAULT 1,
    data TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS events_project ON events(project_id, id);
CREATE INDEX IF NOT EXISTS events_time ON events(created_at);
"""

_PROJECT_FIELDS = frozenset({
    "name", "main_endpoint_id", "main_model", "thread_endpoint_id",
    "thread_model", "instructions", "overview",
    *(column for table, column, _ in _ADDED_COLUMNS if table == "projects"),
})
_CHAT_FIELDS = frozenset({
    "title", "status", "error", "endpoint_id", "model", "branch",
    "base_commit", "head_commit", "merged_commit", "summary", "change_count",
    *(column for table, column, _ in _ADDED_COLUMNS if table == "chats"),
})

_SCHEDULE_FIELDS = frozenset({
    "task", "repeat", "at", "day", "zone", "target", "is_on", "next_at", "last_at", "last_chat_id", "note"})


def is_resolved(chat: dict) -> bool:
    """The user is done with this thread. A quiet one without open work gets there by itself after a week."""
    if chat["resolved_at"]:
        return True
    return (chat["kind"] == "thread" and chat["status"] not in OPEN_STATUSES and chat["head_commit"] == chat["base_commit"]
            and time.time() - chat["updated_at"] > RESOLVE_AFTER_S)


_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
    re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}|\bglpat-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b|\bAIza[0-9A-Za-z_-]{30,}|\bxox[abprs]-[A-Za-z0-9-]{10,}|\btvly-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"(?<=://)[^/\s:@\"']+:[^/\s@\"']+(?=@)"),
)
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)((?:password|passwd|wachtwoord|secret|api[_-]?key|access[_-]?key|token)[\w-]{0,64}"
    r"[\"']?\s*[:=]\s*[\"']?|bearer\s+)([^\s\"',;]{6,})"
)


@functools.lru_cache(maxsize=512)
def forms_of(secret: str) -> tuple[str, ...]:
    """A key as it is, and in the forms that a program often gives it: base64, hex, percent signs and backwards. Longest first.
    A model can always think of another form, so this only stops what is common."""
    if len(secret) < 6:
        return ()
    forms = {secret}
    if len(secret) >= 8:
        data = secret.encode("utf-8", "replace")
        # Base64 takes three bytes at a time, so a key looks different after one or two other bytes. Only the characters
        # that belong to the key alone count, not the ones that it shares with what stands around it.
        for before, skip in enumerate((0, 2, 3)):
            whole = (before + len(data)) * 8 // 6
            for encode in (base64.b64encode, base64.urlsafe_b64encode):
                forms.add(encode(b"\0" * before + data).decode()[skip:whole])
        hexed, percent = data.hex(), urllib.parse.quote(secret, safe="")
        every = "".join(f"%{byte:02x}" for byte in data)
        forms |= {hexed, hexed.upper(), every, every.upper(), percent, re.sub(r"%..", lambda code: code[0].lower(), percent), secret[::-1]}
    return tuple(sorted(forms, key=lambda form: (-len(form), form)))


def find_secret(text: str, known: Iterable[str] = ()) -> bool:
    """Only the sure cases. Code is full of names like token = value."""
    return any(form in text for value in known if value for form in forms_of(value)) or \
        any(pattern.search(text) for pattern in _SECRET_PATTERNS)


def hide_keys(text: str, known: Iterable[str] = ()) -> str:
    """Only the sure cases, so code stays readable."""
    for value in known:
        for form in forms_of(value or ""):
            text = text.replace(form, "***")
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("***", text)
    return text


def redact(text: str, known: Iterable[str] = ()) -> str:
    text = hide_keys(text, known)
    return _SECRET_ASSIGNMENT.sub(lambda match: match.group(1) + "***", text)


def _redact_tree(value: Any, known: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        return redact(value, known)
    if isinstance(value, dict):
        return {key: _redact_tree(item, known) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_tree(item, known) for item in value]
    return value


class Store:
    def __init__(self, folder: str, prefix: str = "") -> None:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        self.folder = folder
        self._db_path = os.path.join(folder, f"{prefix}projects.db")
        self._log_path = os.path.join(folder, f"{prefix}log.db")
        self._lock = threading.RLock()
        self._log_writes = 0
        self.known_secrets: tuple[str, ...] = ()
        with self._db() as db:
            db.executescript(_SCHEMA)
            for table, column, kind in _ADDED_COLUMNS:
                if column not in {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
                    if column == "home_since":
                        db.execute(_USED_HOME_BEFORE, (time.time(),))
        with self._log_db() as db:
            if not db.execute("PRAGMA page_count").fetchone()[0]:
                db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            db.executescript(_LOG_SCHEMA)
        for path in (self._db_path, self._log_path):
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass

    @contextmanager
    def _connect(self, path: str):
        with self._lock:
            db = sqlite3.connect(path, timeout=30)
            db.row_factory = sqlite3.Row
            try:
                db.execute("PRAGMA foreign_keys=ON")
                with db:
                    yield db
            finally:
                db.close()

    def _db(self):
        return self._connect(self._db_path)

    def _log_db(self):
        return self._connect(self._log_path)

    # Projects

    def create_project(self, owner: str, name: str, repo_path: str, base_branch: str,
                       project_id: Optional[str] = None, **fields: str) -> dict:
        project_id = project_id or uuid.uuid4().hex
        now = time.time()
        extra = {key: str(value) for key, value in fields.items() if key in _PROJECT_FIELDS}
        columns = ["id", "owner", "name", "repo_path", "base_branch", "created_at", "updated_at", *extra]
        values = [project_id, owner, name, repo_path, base_branch, now, now, *extra.values()]
        with self._db() as db:
            db.execute(
                f"INSERT INTO projects ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})", values)
            db.execute(
                "INSERT INTO chats (id, project_id, kind, title, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                (uuid.uuid4().hex, project_id, "main", "Main chat", now, now))
        return self.get_project(project_id, owner)

    def dashboard_of(self, owner: str) -> Optional[dict]:
        """The hidden project behind the chat on the dashboard, see dashboard.py."""
        with self._db() as db:
            row = db.execute("SELECT * FROM projects WHERE owner = ? AND is_dashboard = 1", (owner,)).fetchone()
        return dict(row) if row else None

    def list_projects(self, owner: str) -> list[dict]:
        """Projects of one user, in the order that they chose, with the number of busy and finished chats.

        A project that was never moved has position 0: those come first, the last used one on top.
        """
        with self._db() as db:
            rows = db.execute(
                "SELECT p.*, COALESCE(SUM(c.status IN ('queued', 'running')), 0) AS active, "
                "COALESCE(SUM(c.kind = 'thread' AND (c.status IN ('queued', 'running') OR c.resolved_at = 0 AND ("
                "c.status IN ('done', 'stopped') AND c.pr_state IN ('testing', 'landing') OR c.status = 'done' AND c.pr_state = 'red'))), 0) AS working, "
                "COALESCE(SUM((c.status IN ('asking', 'waiting') "
                "OR c.kind = 'thread' AND c.status = 'error' AND (c.head_commit != c.base_commit OR c.updated_at >= ?) "
                "OR c.status = 'done' AND c.base_commit != '' AND c.head_commit != c.base_commit "
                "AND c.pr_state NOT IN ('testing', 'landing', 'red', 'closed')) AND c.resolved_at = 0), 0) AS ready "
                "FROM projects p LEFT JOIN chats c ON c.project_id = p.id WHERE p.owner = ? AND p.is_dashboard = 0 GROUP BY p.id "
                "ORDER BY p.position, MAX(p.updated_at, COALESCE(MAX(c.updated_at), 0)) DESC, p.name COLLATE NOCASE",
                (time.time() - RESOLVE_AFTER_S, owner)).fetchall()
        return [dict(row) for row in rows]

    def all_projects(self) -> list[dict]:
        """The projects of every user, the last used one first."""
        with self._db() as db:
            rows = db.execute(
                "SELECT p.* FROM projects p LEFT JOIN chats c ON c.project_id = p.id WHERE p.is_dashboard = 0 AND p.archived_at = 0 "
                "GROUP BY p.id ORDER BY MAX(p.updated_at, COALESCE(MAX(c.updated_at), 0)) DESC").fetchall()
        return [dict(row) for row in rows]

    def get_project(self, project_id: str, owner: Optional[str] = None) -> Optional[dict]:
        with self._db() as db:
            row = db.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if row is None or (owner is not None and row["owner"] != owner):
            return None
        return dict(row)

    def update_project(self, project_id: str, **fields: Any) -> None:
        self._update("projects", _PROJECT_FIELDS, project_id, fields)

    # The code folders of a project

    def in_folder(self, project: dict, folder: str) -> Optional[dict]:
        """The project as a thread in this folder sees it: with the code, branch and GitHub repository of that folder."""
        if not folder:
            first = self.get_project(project["id"]) if project.get("folder") else project
            return first and {**first, "folder": "", "removed_at": 0}
        with self._db() as db:
            row = db.execute("SELECT * FROM folders WHERE id = ? AND project_id = ?", (folder, project["id"])).fetchone()
        return {**project, **{key: row[key] for key in CODE_FIELDS}, "folder": folder, "removed_at": row["removed_at"]} if row else None

    def code_of(self, chat: dict) -> Optional[dict]:
        project = self.get_project(chat["project_id"])
        return self.in_folder(project, chat["folder"]) if project else None

    def fresh(self, project: dict) -> Optional[dict]:
        """The same project and folder, as they are now."""
        current = self.get_project(project["id"])
        return self.in_folder(current, project.get("folder", "")) if current else None

    def code_folders(self, project: dict, also_removed: bool = False) -> list[dict]:
        """The project once for every code folder, the first choice in front."""
        with self._db() as db:
            rows = db.execute("SELECT id, removed_at FROM folders WHERE project_id = ? ORDER BY created_at", (project["id"],)).fetchall()
        return [self.in_folder(project, folder) for folder in ("", *(row["id"] for row in rows if also_removed or not row["removed_at"]))]

    def add_folder(self, project: dict, repo_path: str, base_branch: str) -> dict:
        """A folder that was there before comes back with what belonged to it."""
        old = next((item for item in self.code_folders(project, also_removed=True)
                    if item["folder"] and item["repo_path"] == repo_path and item["base_branch"] == base_branch), None)
        folder = old["folder"] if old else uuid.uuid4().hex
        with self._db() as db:
            if old:
                db.execute("UPDATE folders SET removed_at = 0 WHERE id = ?", (folder,))
            else:
                db.execute("INSERT INTO folders (id, project_id, repo_path, base_branch, created_at) VALUES (?,?,?,?,?)",
                           (folder, project["id"], repo_path, base_branch, time.time()))
        return self.in_folder(project, folder)

    def take_folder_out(self, folder: str) -> None:
        """No new threads in this folder. The threads that are there can still finish."""
        with self._db() as db:
            db.execute("UPDATE folders SET removed_at = ? WHERE id = ?", (time.time(), folder))

    def update_code(self, project: dict, **fields: Any) -> None:
        """Change what belongs to the code folder of this project."""
        if not project.get("folder"):
            self.update_project(project["id"], **fields)
            return
        unknown = set(fields) - set(CODE_FIELDS)
        if unknown:
            raise ValueError(f"unknown fields: {sorted(unknown)}")
        with self._db() as db:
            db.execute(f"UPDATE folders SET {', '.join(f'{key} = ?' for key in fields)} WHERE id = ?",
                       [*fields.values(), project["folder"]])

    def move_project(self, project_id: str, repo_path: str, base_branch: str) -> None:
        """Give a project that has no code yet the folder and branch of a repository."""
        self._update("projects", frozenset({"repo_path", "base_branch"}), project_id,
                     {"repo_path": repo_path, "base_branch": base_branch})

    def order_projects(self, owner: str, ids: list[str]) -> None:
        known = [project["id"] for project in self.list_projects(owner)]
        first = [project_id for project_id in dict.fromkeys(ids) if project_id in known]
        with self._db() as db:
            db.executemany("UPDATE projects SET position = ? WHERE id = ?", [
                (place, project_id) for place, project_id in
                enumerate(first + [item for item in known if item not in first], 1)])

    def delete_project(self, project_id: str) -> None:
        """Forget a project with everything that belongs to it, also its log."""
        shown = [item["id"] for item in self.list_shown_files(project_id)]
        documents = [item["id"] for item in self.list_documents(project_id)]
        with self._db() as db:
            db.execute("DELETE FROM usage WHERE project_id = ?", (project_id,))
            db.execute("DELETE FROM timing WHERE project_id = ?", (project_id,))
            db.execute("DELETE FROM project_keys WHERE project_id = ?", (project_id,))
            db.execute("DELETE FROM notes WHERE project_id = ?", (project_id,))
            db.execute("DELETE FROM shown_files WHERE project_id = ?", (project_id,))
            db.execute("DELETE FROM documents WHERE project_id = ?", (project_id,))
            db.execute("DELETE FROM schedules WHERE project_id = ?", (project_id,))
            db.execute("DELETE FROM messages WHERE chat_id IN (SELECT id FROM chats WHERE project_id = ?)", (project_id,))
            db.execute("DELETE FROM chats WHERE project_id = ?", (project_id,))
            db.execute("DELETE FROM folders WHERE project_id = ?", (project_id,))
            db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        with self._log_db() as db:
            db.execute("DELETE FROM events WHERE project_id = ?", (project_id,))
        self._remove_files([self.shown_path(file_id) for file_id in shown]
                           + [self.document_path(item, text) for item in documents for text in (False, True)])

    @staticmethod
    def _remove_files(paths: Iterable[str]) -> None:
        for path in paths:
            try:
                os.remove(path)
            except OSError:
                pass

    # Chats

    def create_thread(self, project_id: str, title: str, endpoint_id: str = "", model: str = "", folder: str = "") -> dict:
        chat_id = uuid.uuid4().hex
        now = time.time()
        with self._db() as db:
            db.execute(
                "INSERT INTO chats (id, project_id, kind, title, endpoint_id, model, folder, connections, thinking, created_at, updated_at) "
                "SELECT ?, id, 'thread', ?, ?, ?, ?, connections, '', ?, ? FROM projects WHERE id = ?",
                (chat_id, title, endpoint_id, model, folder, now, now, project_id))
        return self.get_chat(chat_id)

    def list_chats(self, project_id: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM chats WHERE project_id = ? ORDER BY kind = 'thread', created_at",
                (project_id,)).fetchall()
        return [dict(row) for row in rows]

    def get_chat(self, chat_id: str) -> Optional[dict]:
        with self._db() as db:
            row = db.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        return dict(row) if row else None

    def list_threads_with_turn(self) -> list[dict]:
        """All threads with the name of their project and the number of the last task they got."""
        with self._db() as db:
            rows = db.execute(
                "SELECT c.*, p.name AS project_name, COALESCE((SELECT m.id FROM messages m WHERE m.chat_id = c.id "
                "AND m.role = 'user' ORDER BY m.id DESC LIMIT 1), 0) AS turn "
                "FROM chats c JOIN projects p ON p.id = c.project_id WHERE c.kind = 'thread' AND p.archived_at = 0").fetchall()
        return [dict(row) for row in rows]

    # For src/problem_watch.py, over all projects

    def all_chats(self) -> list[dict]:
        """Every chat with the name of its project. The model of a main chat stands with the project."""
        with self._db() as db:
            rows = db.execute(
                "SELECT c.id, c.project_id, c.kind, c.title, c.status, c.error, c.updated_at, c.resolved_at, p.is_dashboard, "
                "p.name AS project_name, CASE c.kind WHEN 'main' THEN p.main_endpoint_id ELSE c.endpoint_id END AS endpoint_id, "
                "CASE c.kind WHEN 'main' THEN p.main_model ELSE c.model END AS model "
                "FROM chats c JOIN projects p ON p.id = c.project_id WHERE p.archived_at = 0").fetchall()
        return [dict(row) for row in rows]

    def all_schedules(self) -> list[dict]:
        with self._db() as db:
            return [dict(row) for row in db.execute(
                "SELECT s.* FROM schedules s JOIN projects p ON p.id = s.project_id WHERE p.archived_at = 0")]

    def github_notes(self) -> list[dict]:
        """The code folders that have a problem with GitHub."""
        with self._db() as db:
            return [dict(row) for row in db.execute(
                "SELECT id AS project_id, name, repo_path, github_note FROM projects WHERE github_note != '' AND archived_at = 0 "
                "UNION ALL SELECT p.id, p.name, f.repo_path, f.github_note FROM folders f JOIN projects p ON p.id = f.project_id "
                "WHERE f.github_note != '' AND f.removed_at = 0 AND p.archived_at = 0")]

    def last_event_id(self) -> int:
        with self._log_db() as db:
            return db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]

    def model_events(self, after: int) -> list[dict]:
        with self._log_db() as db:
            rows = db.execute("SELECT * FROM events WHERE id > ? AND kind = 'model' ORDER BY id LIMIT 1000", (after,)).fetchall()
        return [{**dict(row), "data": json.loads(row["data"])} for row in rows]

    def last_model_event(self, chat: dict) -> Optional[dict]:
        with self._log_db() as db:
            row = db.execute("SELECT * FROM events WHERE project_id = ? AND chat_id = ? AND kind = 'model' ORDER BY id DESC LIMIT 1",
                             (chat["project_id"], chat["id"])).fetchone()
        return {**dict(row), "data": json.loads(row["data"])} if row else None

    def waiting_chats(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT c.* FROM chats c JOIN projects p ON p.id = c.project_id "
                              "WHERE c.status = ? AND p.archived_at = 0", (WAITING,)).fetchall()
        return [dict(row) for row in rows]

    def chats_with_inbox(self) -> list[str]:
        with self._db() as db:
            return [row["id"] for row in db.execute("SELECT id FROM chats WHERE inbox != '[]' AND kind = 'main'")]

    def chats_with_news(self, before: float) -> list[dict]:
        with self._db() as db:
            return [dict(row) for row in db.execute(
                "SELECT c.* FROM chats c JOIN projects p ON p.id = c.project_id "
                "WHERE c.news_at > 0 AND c.news_at <= ? AND p.archived_at = 0", (before,))]

    def main_chat(self, project_id: str) -> dict:
        return next(chat for chat in self.list_chats(project_id) if chat["kind"] == "main")

    def update_chat(self, chat_id: str, **fields: Any) -> None:
        self._update("chats", _CHAT_FIELDS, chat_id, fields)

    def mark_chat(self, chat_id: str, **fields: Any) -> None:
        """Like update_chat, but this is no news: the chat keeps its place and its time."""
        self._update("chats", _CHAT_FIELDS, chat_id, fields, news=False)

    def delete_thread(self, chat_id: str) -> None:
        """Forget a thread with its messages, pictures and log. What it used stays counted, under the main chat."""
        chat = self.get_chat(chat_id)
        main = self.main_chat(chat["project_id"])["id"]
        with self._db() as db:
            shown = [row["id"] for row in db.execute("SELECT id FROM shown_files WHERE chat_id = ?", (chat_id,))]
            db.execute("UPDATE usage SET chat_id = ? WHERE chat_id = ?", (main, chat_id))
            db.execute("DELETE FROM timing WHERE chat_id = ?", (chat_id,))
            db.execute("UPDATE schedules SET last_chat_id = '' WHERE last_chat_id = ?", (chat_id,))
            db.execute("DELETE FROM shown_files WHERE chat_id = ?", (chat_id,))
            db.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
            db.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
            db.execute("DELETE FROM schedules WHERE target = ?", (f"chat:{chat_id}",))
        with self._log_db() as db:
            db.execute("DELETE FROM events WHERE chat_id = ?", (chat_id,))
        self._remove_files(self.shown_path(file_id) for file_id in shown)

    def _update(self, table: str, allowed: frozenset[str], row_id: str, fields: dict, news: bool = True) -> None:
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unknown fields: {sorted(unknown)}")
        if not fields:
            return
        if news:
            fields = {**fields, "updated_at": time.time()}
        assignments = ", ".join(f"{key} = ?" for key in fields)
        with self._db() as db:
            db.execute(f"UPDATE {table} SET {assignments} WHERE id = ?", [*fields.values(), row_id])

    def mark_interrupted_chats(self, max_restarts: int) -> list[dict]:
        """Mark work that was busy when the server went down. A thread waits to go on, the rest is stopped.

        A thread that was busy at each of the last restarts can be their cause, so that one is stopped too."""
        found = []
        with self._db() as db:
            for chat in db.execute("SELECT * FROM chats WHERE status IN ('queued', 'running')").fetchall():
                goes_on = chat["kind"] == "thread" and chat["restarts"] < max_restarts
                if goes_on:
                    db.execute("UPDATE chats SET status = 'queued', restarts = restarts + 1 WHERE id = ?", (chat["id"],))
                else:
                    db.execute("UPDATE chats SET status = 'stopped', error = ? WHERE id = ?",
                               ("Odysseus restarted. Send a message to continue.", chat["id"]))
                found.append({**dict(chat), "goes_on": goes_on})
        return found

    # GitHub

    def save_github_login(self, owner: str, login: str, secret: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO github_logins (owner, login, secret, created_at) VALUES (?,?,?,?)",
                       (owner, login, secret, time.time()))
            db.execute("UPDATE projects SET github_note = '', github_problem = '' "
                       "WHERE owner = ? AND github_problem = 'login'", (owner,))
            db.execute("UPDATE folders SET github_note = '', github_problem = '' WHERE github_problem = 'login' "
                       "AND project_id IN (SELECT id FROM projects WHERE owner = ?)", (owner,))

    def github_login(self, owner: str) -> Optional[dict]:
        with self._db() as db:
            row = db.execute("SELECT * FROM github_logins WHERE owner = ?", (owner,)).fetchone()
        return dict(row) if row else None

    def forget_github_login(self, owner: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM github_logins WHERE owner = ?", (owner,))

    def github_secrets(self) -> list[str]:
        with self._db() as db:
            return [row["secret"] for row in db.execute("SELECT secret FROM github_logins")]

    # The network at home

    def home_addresses(self) -> list[dict]:
        with self._db() as db:
            return [dict(row) for row in db.execute("SELECT address, name FROM home_addresses ORDER BY rowid")]

    def set_home_addresses(self, items: list[dict]) -> None:
        with self._db() as db:
            db.execute("DELETE FROM home_addresses")
            db.executemany("INSERT INTO home_addresses (address, name) VALUES (:address, :name)", items)

    def project_keys(self, project_id: str) -> dict[str, str]:
        """The names with their encrypted values."""
        with self._db() as db:
            return {row["name"]: row["secret"] for row in db.execute(
                "SELECT name, secret FROM project_keys WHERE project_id = ? ORDER BY name", (project_id,))}

    def save_project_key(self, project_id: str, name: str, secret: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO project_keys (project_id, name, secret) VALUES (?,?,?)", (project_id, name, secret))

    def forget_project_key(self, project_id: str, name: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM project_keys WHERE project_id = ? AND name = ?", (project_id, name))

    def all_project_keys(self) -> list[str]:
        with self._db() as db:
            return [row["secret"] for row in db.execute("SELECT secret FROM project_keys")]

    def forget_pulls(self, project_id: str, folder: str = "") -> None:
        """The numbers mean nothing in another repository."""
        with self._db() as db:
            db.execute("UPDATE chats SET pr_number = 0, pr_state = '', pr_note = '', pr_problem = '', pr_head = '', pr_checks = '[]', "
                       "pr_failure = '', pr_tries = 0, pr_turn = 0, pr_approved = 0 WHERE project_id = ? AND folder = ?", (project_id, folder))

    def watched_pulls(self) -> list[dict]:
        """Threads with a pull request to look at, oldest first. One that someone else changed can be merged on GitHub."""
        with self._db() as db:
            rows = db.execute(
                "SELECT c.* FROM chats c JOIN projects p ON p.id = c.project_id LEFT JOIN folders f ON f.id = c.folder "
                "WHERE CASE c.folder WHEN '' THEN p.github_repo ELSE f.github_repo END != '' AND p.archived_at = 0 "
                f"AND c.pr_number > 0 AND (c.pr_state IN ({', '.join('?' * len(WATCHED))}) OR c.pr_problem = 'changed') "
                "ORDER BY c.pr_number",
                WATCHED).fetchall()
        return [dict(row) for row in rows]

    # Messages

    def add_message(self, chat_id: str, role: str, content: str, meta: Optional[dict] = None) -> dict:
        now = time.time()
        with self._db() as db:
            cursor = db.execute(
                "INSERT INTO messages (chat_id, role, content, meta, created_at) VALUES (?,?,?,?,?)",
                (chat_id, role, content, json.dumps(meta or {}), now))
        return {"id": cursor.lastrowid, "chat_id": chat_id, "role": role, "content": content,
                "meta": meta or {}, "created_at": now}

    def add_older_messages(self, chat_id: str, messages: list[dict]) -> None:
        """Messages that were written somewhere else, with their own time."""
        with self._db() as db:
            db.executemany(
                "INSERT INTO messages (chat_id, role, content, meta, created_at) VALUES (?,?,?,?,?)",
                [(chat_id, item["role"], item["content"], json.dumps(item["meta"]), item["created_at"]) for item in messages])

    def get_message(self, chat_id: str, message_id: int) -> Optional[dict]:
        with self._db() as db:
            row = db.execute("SELECT * FROM messages WHERE id = ? AND chat_id = ?", (message_id, chat_id)).fetchone()
        return {**dict(row), "meta": json.loads(row["meta"])} if row else None

    def change_message(self, message_id: int, content: str, meta: dict) -> None:
        with self._db() as db:
            db.execute("UPDATE messages SET content = ?, meta = ? WHERE id = ?", (content, json.dumps(meta), message_id))

    def open_question(self, chat_id: str) -> Optional[dict]:
        """The last message with a question to the user, when the user wrote nothing after it."""
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM messages WHERE chat_id = :chat AND meta LIKE '%\"ask\": %' AND id > COALESCE("
                "(SELECT MAX(id) FROM messages WHERE chat_id = :chat AND role = 'user'), 0) ORDER BY id DESC LIMIT 1", {"chat": chat_id}).fetchone()
        return {**dict(row), "meta": json.loads(row["meta"])} if row else None

    def list_messages(self, chat_id: str, after: int = 0) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM messages WHERE chat_id = ? AND id > ? ORDER BY id", (chat_id, after)).fetchall()
        return [{**dict(row), "meta": json.loads(row["meta"])} for row in rows]

    # Addresses on the internet that the chats of a project may open

    def add_web_addresses(self, project_id: str, addresses: dict[str, str]) -> None:
        with self._db() as db:
            db.executemany("INSERT OR IGNORE INTO web_addresses (project_id, address, url) VALUES (?,?,?)",
                           [(project_id, address, url) for address, url in addresses.items()])

    def web_address(self, project_id: str, address: str) -> str:
        with self._db() as db:
            row = db.execute("SELECT url FROM web_addresses WHERE project_id = ? AND address = ?",
                             (project_id, address)).fetchone()
        return row["url"] if row else ""

    def search(self, owner: str, text: str, limit: int = 20) -> list[dict]:
        """Projects, threads and messages of one user that contain the text, the newest first."""
        found = "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM ("
                "SELECT 'project' AS kind, p.id AS project_id, p.name AS project, '' AS chat_id, p.name AS text, "
                "p.updated_at AS at FROM projects p WHERE p.owner = :owner AND p.name LIKE :found ESCAPE '\\' UNION ALL "
                "SELECT 'thread', p.id, p.name, c.id, c.title, c.updated_at FROM chats c JOIN projects p ON p.id = c.project_id "
                "WHERE p.owner = :owner AND c.kind = 'thread' AND c.title LIKE :found ESCAPE '\\') ORDER BY at DESC LIMIT :names",
                {"owner": owner, "found": found, "names": limit // 2}).fetchall()
            rows += db.execute(
                "SELECT p.is_dashboard, CASE WHEN m.role = 'user' THEN 'user' WHEN c.kind = 'main' THEN 'main' ELSE 'assistant' END AS kind, "
                "p.id AS project_id, p.name AS project, CASE c.kind WHEN 'main' THEN '' ELSE c.id END AS chat_id, "
                "m.content AS text, m.created_at AS at FROM messages m JOIN chats c ON c.id = m.chat_id "
                "JOIN projects p ON p.id = c.project_id WHERE p.owner = :owner AND m.role IN ('user', 'assistant') "
                "AND m.meta NOT LIKE '%\"from\": \"github\"%' AND m.meta NOT LIKE '%\"from\": \"start\"%' AND m.content LIKE :found ESCAPE '\\' "
                "ORDER BY m.id DESC LIMIT :rest",
                {"owner": owner, "found": found, "rest": limit - len(rows)}).fetchall()
        return [dict(row) for row in rows]

    # Memory of a project

    def list_notes(self, project_id: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT id, text, source, created_at FROM notes WHERE project_id = ? ORDER BY id", (project_id,)).fetchall()
        return [dict(row) for row in rows]

    def add_note(self, project_id: str, text: str, source: str) -> dict:
        now = time.time()
        with self._db() as db:
            cursor = db.execute("INSERT INTO notes (project_id, text, source, created_at) VALUES (?,?,?,?)",
                                (project_id, text, source, now))
        return {"id": cursor.lastrowid, "text": text, "source": source, "created_at": now}

    def change_note(self, project_id: str, note_id: int, text: str, source: str) -> None:
        with self._db() as db:
            db.execute("UPDATE notes SET text = ?, source = ?, created_at = ? WHERE id = ? AND project_id = ?",
                       (text, source, time.time(), note_id, project_id))

    def delete_note(self, project_id: str, note_id: int) -> None:
        with self._db() as db:
            db.execute("DELETE FROM notes WHERE id = ? AND project_id = ?", (note_id, project_id))

    # Files that the user adds to a project

    def document_path(self, document_id: str, text: bool = False) -> str:
        """The file itself sits with the shown pictures, so a model can look at a picture in the same way."""
        return self.shown_path(document_id) + (".txt" if text else "")

    def add_document(self, project_id: str, name: str, kind: str, content: bytes, text: str = "") -> dict:
        """Keep a file. One with the same name takes the place of the old one."""
        document_id, now = uuid.uuid4().hex, time.time()
        os.makedirs(os.path.join(self.folder, "shown"), mode=0o700, exist_ok=True)
        with open(self.document_path(document_id), "wb") as handle:
            handle.write(content)
        if text:
            with open(self.document_path(document_id, text=True), "w", encoding="utf-8", errors="replace", newline="") as handle:
                handle.write(text)
        with self._db() as db:
            old = db.execute("SELECT id FROM documents WHERE project_id = ? AND name = ?", (project_id, name)).fetchone()
            db.execute("DELETE FROM documents WHERE project_id = ? AND name = ?", (project_id, name))
            db.execute("INSERT INTO documents (id, project_id, name, kind, size, created_at) VALUES (?,?,?,?,?,?)",
                       (document_id, project_id, name, kind, len(content), now))
        if old:
            self._remove_files(self.document_path(old["id"], text) for text in (False, True))
        return self.get_document(document_id)

    def list_documents(self, project_id: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM documents WHERE project_id = ? ORDER BY name COLLATE NOCASE", (project_id,)).fetchall()
        return [dict(row) for row in rows]

    def get_document(self, document_id: str) -> Optional[dict]:
        with self._db() as db:
            row = db.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
        return dict(row) if row else None

    def delete_documents(self, project_id: str, name: str) -> int:
        """Delete one file, or a folder with everything in it."""
        gone = [item["id"] for item in self.list_documents(project_id) if item["name"] == name or item["name"].startswith(f"{name}/")]
        with self._db() as db:
            db.executemany("DELETE FROM documents WHERE id = ?", [(document_id,) for document_id in gone])
        self._remove_files(self.document_path(document_id, text) for document_id in gone for text in (False, True))
        return len(gone)

    # Scheduled tasks

    def list_schedules(self, project_id: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM schedules WHERE project_id = ? ORDER BY id", (project_id,)).fetchall()
        return [dict(row) for row in rows]

    def due_schedules(self, now: float) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT s.* FROM schedules s JOIN projects p ON p.id = s.project_id "
                              "WHERE s.is_on = 1 AND s.next_at <= ? AND p.archived_at = 0 ORDER BY s.next_at", (now,)).fetchall()
        return [dict(row) for row in rows]

    def get_schedule(self, schedule_id: int) -> Optional[dict]:
        with self._db() as db:
            row = db.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
        return dict(row) if row else None

    def save_schedule(self, project_id: str, schedule_id: int, fields: dict) -> dict:
        if schedule_id:
            self.update_schedule(schedule_id, **fields)
            return self.get_schedule(schedule_id)
        columns = ["project_id", "created_at", *fields]
        with self._db() as db:
            cursor = db.execute(f"INSERT INTO schedules ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                                [project_id, time.time(), *fields.values()])
        return self.get_schedule(cursor.lastrowid)

    def update_schedule(self, schedule_id: int, **fields: Any) -> None:
        self._update("schedules", _SCHEDULE_FIELDS, schedule_id, fields, news=False)

    def delete_schedule(self, schedule_id: int) -> None:
        with self._db() as db:
            db.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))

    # Usage, kept when the log is cleaned up

    def add_usage(self, project_id: str, chat_id: str, model: str, is_local: bool, step: int,
                  tokens_in: int, tokens_out: int) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO usage (project_id, chat_id, model, is_local, step, tokens_in, tokens_out, created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (project_id, chat_id, model, int(is_local), step, tokens_in, tokens_out, time.time()))

    def add_timing(self, project_id: str, chat_id: str, kind: str, step: int, seconds: float, model: str = "", **data) -> None:
        with self._db() as db:
            db.execute("INSERT INTO timing (project_id, chat_id, kind, step, seconds, model, data, created_at) VALUES (?,?,?,?,?,?,?,?)",
                       (project_id, chat_id, kind, step, round(seconds, 2), model, json.dumps(data), time.time()))

    def timing(self, chat_id: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM timing WHERE chat_id = ? ORDER BY id", (chat_id,)).fetchall()
        return [{**dict(row), "data": json.loads(row["data"])} for row in rows]

    def last_answer(self, chat_id: str, model: str) -> Optional[dict]:
        """What was measured at the last answer of this model that came to its end."""
        with self._db() as db:
            row = db.execute("SELECT data FROM timing WHERE chat_id = ? AND kind = 'model' AND model = ? "
                             "AND json_extract(data, '$.tokens_read') IS NOT NULL ORDER BY id DESC LIMIT 1", (chat_id, model)).fetchone()
        return json.loads(row["data"]) if row else None

    def usage(self, project_id: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT chat_id, model, is_local, COUNT(*) AS calls, SUM(tokens_in) AS tokens_in, "
                "SUM(tokens_out) AS tokens_out FROM usage WHERE project_id = ? "
                "GROUP BY chat_id, model, is_local", (project_id,)).fetchall()
        return [{**dict(row), "is_local": bool(row["is_local"])} for row in rows]

    # Pictures and pages that a chat shows to the user

    def shown_path(self, file_id: str) -> str:
        return os.path.join(self.folder, "shown", file_id)

    @staticmethod
    def _free_name(db, chat_id: str, name: str) -> str:
        """This name, or the same with a number when the chat already has a file with it."""
        stem, extension = os.path.splitext(name)
        taken = {row["name"] for row in db.execute("SELECT name FROM shown_files WHERE chat_id = ?", (chat_id,))}
        count = 1
        while name in taken:
            count += 1
            name = f"{stem} {count}{extension}"
        return name

    def show_file(self, project_id: str, chat_id: str, name: str, kind: str, content: bytes) -> None:
        """A file that a chat shows takes the place of the one it showed before under that name.

        A picture with that name that the user sent or that the model looked at is another picture. It stays, with a number
        in its name, because a chat has one file per name."""
        with self._lock:
            with self._db() as db:
                same = db.execute("SELECT id, kind FROM shown_files WHERE chat_id = ? AND name = ?", (chat_id, name)).fetchone()
            stays = same is not None and same["kind"] in (SENT, SEEN)
            file_id = uuid.uuid4().hex
            os.makedirs(os.path.join(self.folder, "shown"), mode=0o700, exist_ok=True)
            with open(self.shown_path(file_id), "wb") as handle:
                handle.write(content)
            with self._db() as db:
                if stays:
                    db.execute("UPDATE shown_files SET name = ? WHERE id = ?", (self._free_name(db, chat_id, name), same["id"]))
                elif same:
                    db.execute("DELETE FROM shown_files WHERE id = ?", (same["id"],))
                db.execute(
                    "INSERT INTO shown_files (id, project_id, chat_id, name, kind, size, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (file_id, project_id, chat_id, name, kind, len(content), time.time()))
            if same and not stays:
                try:
                    os.remove(self.shown_path(same["id"]))
                except OSError:
                    pass

    def add_sent_picture(self, project_id: str, chat_id: str, name: str, content: bytes) -> dict:
        return self.add_picture(project_id, chat_id, name, content, SENT)

    def add_picture(self, project_id: str, chat_id: str, name: str, content: bytes, kind: str) -> dict:
        """Keep a picture next to the older ones. Pasted screenshots often have the same name, so it can get a number."""
        with self._lock:
            with self._db() as db:
                name = self._free_name(db, chat_id, name)
            self.show_file(project_id, chat_id, name, kind, content)
            with self._db() as db:
                row = db.execute("SELECT id FROM shown_files WHERE chat_id = ? AND name = ?", (chat_id, name)).fetchone()
        return {"id": row["id"], "name": name}

    def add_seen_picture(self, project_id: str, chat_id: str, name: str, content: bytes) -> dict:
        """Keep a picture that the model of a chat looked at. Every look is kept apart, so before and after a change stay
        next to each other. Only the newest ones stay, because a thread can look many times."""
        with self._lock:
            kept = self.add_picture(project_id, chat_id, name, content, SEEN)
            with self._db() as db:
                old = [row["id"] for row in db.execute(
                    "SELECT id FROM shown_files WHERE chat_id = ? AND kind = ? ORDER BY created_at DESC, rowid DESC "
                    "LIMIT -1 OFFSET ?", (chat_id, SEEN, KEEP_SEEN))]
                db.executemany("DELETE FROM shown_files WHERE id = ?", [(file_id,) for file_id in old])
            for file_id in old:
                try:
                    os.remove(self.shown_path(file_id))
                except OSError:
                    pass
        return kept

    def list_shown_files(self, project_id: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM shown_files WHERE project_id = ? ORDER BY created_at DESC", (project_id,)).fetchall()
        return [dict(row) for row in rows]

    def get_shown_file(self, file_id: str) -> Optional[dict]:
        with self._db() as db:
            row = db.execute("SELECT * FROM shown_files WHERE id = ?", (file_id,)).fetchone()
        return dict(row) if row else None

    # Log

    def log(self, project_id: str, chat_id: str, kind: str, ok: bool = True, **data: Any) -> None:
        safe = _redact_tree(data, self.known_secrets)
        with self._log_db() as db:
            db.execute(
                "INSERT INTO events (project_id, chat_id, kind, ok, data, created_at) VALUES (?,?,?,?,?,?)",
                (project_id, chat_id, kind, int(ok), json.dumps(safe, ensure_ascii=False), time.time()))
        self._log_writes += 1
        if self._log_writes % _PRUNE_EVERY == 0:
            self.prune_log()

    def list_log(self, project_id: str, chat_id: str = "", limit: int = 200) -> list[dict]:
        query, params = "SELECT * FROM events WHERE project_id = ?", [project_id]
        if chat_id:
            query += " AND chat_id = ?"
            params.append(chat_id)
        with self._log_db() as db:
            rows = db.execute(query + " ORDER BY id DESC LIMIT ?", [*params, limit]).fetchall()
        return [{**dict(row), "ok": bool(row["ok"]), "data": json.loads(row["data"])} for row in rows]

    def prune_log(self, keep_days: float = LOG_KEEP_DAYS, max_bytes: int = LOG_MAX_BYTES) -> None:
        with self._log_db() as db:
            db.execute("DELETE FROM events WHERE created_at < ?", (time.time() - keep_days * 86400,))
        for _ in range(20):
            with self._log_db() as db:
                pages, free, size = (db.execute(f"PRAGMA {name}").fetchone()[0]
                                     for name in ("page_count", "freelist_count", "page_size"))
                count = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                if not count or (pages - free) * size <= max_bytes:
                    break
                db.execute("DELETE FROM events WHERE id IN (SELECT id FROM events ORDER BY id LIMIT ?)",
                           (max(1, count // 5),))
        with self._log_db() as db:
            db.executescript("PRAGMA incremental_vacuum;")
