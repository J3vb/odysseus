"""What the local models did, and what the same work would have cost in the cloud.

The numbers are copied into an own small database, so that they stay when a chat or
project is deleted. In every step a thread sends its whole chat again, and a cloud API
charges little for text it has just seen. So each call is split in new and repeated text.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import sqlite3
import threading
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

SYNC_SECONDS = 300
CACHE_SECONDS = 300
LONG_PROMPT = 100_000
PERIODS = {"7": 7, "30": 30, "all": None}

# USD per million tokens, from https://platform.claude.com/docs/en/about-claude/pricing
PRICES_CHECKED = "2026-12-23"
PRICES = [
    {"id": "sonnet", "name": "Claude Sonnet 5.6", "input": 2.0, "new": 2.5, "repeated": 0.1, "written": 10.0},
    {"id": "opus", "name": "Claude Opus 5.6", "input": 4.0, "new": 5.0, "repeated": 0.2, "written": 20.0},
    {"id": "haiku", "name": "Claude Haiku 5.5", "input": 0.1, "new": 0.125, "repeated": 0.01, "written": 0.5,
     "long": 5},
]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    project_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    model TEXT NOT NULL,
    calls INTEGER NOT NULL,
    new INTEGER NOT NULL,
    repeated INTEGER NOT NULL,
    written INTEGER NOT NULL,
    prompt INTEGER NOT NULL,
    at REAL NOT NULL,
    PRIMARY KEY (source, source_id)
);
CREATE INDEX IF NOT EXISTS calls_chat ON calls(chat_id, at);
CREATE INDEX IF NOT EXISTS calls_owner ON calls(owner, at);
CREATE TABLE IF NOT EXISTS seen (source TEXT PRIMARY KEY, position REAL NOT NULL);
"""


def _count(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0
    return max(0, int(value))


def _seconds(text, fallback: datetime) -> float:
    try:
        moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        moment = fallback
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def chat_call(row: dict) -> Optional[dict]:
    """One answer in a normal chat. None when it says nothing about tokens."""
    try:
        meta = json.loads(row["metadata"] or "")
    except ValueError:
        return None
    if not isinstance(meta, dict):
        return None
    read, written = _count(meta.get("input_tokens")), _count(meta.get("output_tokens"))
    if not read and not written:
        return None
    at = _seconds(meta.get("timestamp"), row["timestamp"])
    model = str(meta.get("model") or row["model"] or "")
    rounds = meta.get("round_texts")
    return {
        # Rewriting a chat gives its messages new ids, and a copied chat has the same answers.
        "source_id": f"{at:.6f}:{model}:{read}:{written}", "owner": row["owner"] or "", "project_id": "",
        "chat_id": row["session_id"], "model": model, "calls": max(1, len(rounds) if isinstance(rounds, list) else 1),
        "read": read, "written": written, "prompt": min(read, _count(meta.get("request_context_tokens")) or read),
        "at": at, "follows": False,
    }


def _local_chat_rows(since: float) -> list[dict]:
    from core.database import ChatMessage, ModelEndpoint, Session, SessionLocal
    from src.project_threads.models import is_local

    after = datetime.fromtimestamp(since, timezone.utc).replace(tzinfo=None)
    with SessionLocal() as db:
        local = {row.id: is_local(row.base_url, row.endpoint_kind) for row in db.query(ModelEndpoint).all()}
        rows = (db.query(ChatMessage.session_id, ChatMessage.meta_data, ChatMessage.timestamp,
                         Session.owner, Session.model, Session.endpoint_id, Session.endpoint_url)
                .join(Session, Session.id == ChatMessage.session_id)
                .filter(ChatMessage.role == "assistant", ChatMessage.timestamp >= after,
                        ChatMessage.meta_data.like('%"output_tokens"%'))
                .order_by(ChatMessage.timestamp).all())
    found = []
    for row in rows:
        try:
            meta = json.loads(row.meta_data)
        except ValueError:
            continue
        used = (meta.get("endpoint_id") if isinstance(meta, dict) else None) or row.endpoint_id
        if local[used] if used in local else is_local(row.endpoint_url, None):
            found.append({"session_id": row.session_id, "metadata": row.meta_data, "timestamp": row.timestamp,
                          "owner": row.owner, "model": row.model})
    return found


class LocalUsage:
    def __init__(self, path: str, projects_db: str, chat_rows=_local_chat_rows) -> None:
        self._path = path
        self._projects_db = projects_db
        self._chat_rows = chat_rows
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with closing(self._open()) as db, db:
            db.executescript(_SCHEMA)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    # Copying new calls

    def sync(self) -> None:
        with self._lock, closing(self._open()) as db:
            for source, read in (("project", self._project_calls), ("chat", self._chat_calls)):
                try:
                    with db:
                        seen = db.execute("SELECT position FROM seen WHERE source = ?", (source,)).fetchone()
                        position, calls = read(seen["position"] if seen else 0)
                        for call in calls:
                            self._add(db, source, call)
                        db.execute("INSERT OR REPLACE INTO seen (source, position) VALUES (?, ?)", (source, position))
                except Exception:
                    logger.warning("Could not read the token use of source %s", source, exc_info=True)

    def _project_calls(self, position: float) -> tuple[float, list[dict]]:
        if not os.path.exists(self._projects_db):
            return position, []
        with closing(sqlite3.connect(self._projects_db, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT u.*, p.owner FROM usage u JOIN projects p ON p.id = u.project_id "
                "WHERE u.id > ? AND u.is_local = 1 ORDER BY u.id", (position,)).fetchall()
        calls = [{
            "source_id": str(row["id"]), "owner": row["owner"], "project_id": row["project_id"],
            "chat_id": row["chat_id"], "model": row["model"], "calls": 1, "read": row["tokens_in"],
            "written": row["tokens_out"], "prompt": row["tokens_in"], "at": row["created_at"], "follows": row["step"] > 1,
        } for row in rows]
        return (rows[-1]["id"] if rows else position), calls

    def _chat_calls(self, position: float) -> tuple[float, list[dict]]:
        # One day back, because a message can get its numbers after it was saved.
        rows = self._chat_rows(max(0.0, position - 86400))
        calls = sorted(filter(None, map(chat_call, rows)), key=lambda call: call["at"])
        return max([position, *(_seconds("", row["timestamp"]) for row in rows)]), calls

    @staticmethod
    def _add(db: sqlite3.Connection, source: str, call: dict) -> None:
        if db.execute("SELECT 1 FROM calls WHERE source = ? AND source_id = ?", (source, call["source_id"])).fetchone():
            return
        before = db.execute("SELECT prompt, at FROM calls WHERE chat_id = ? AND at <= ? ORDER BY at DESC, rowid DESC LIMIT 1",
                            (call["chat_id"], call["at"])).fetchone()
        known = before["prompt"] if before and (call["follows"] or call["at"] - before["at"] <= CACHE_SECONDS) else 0
        new = max(0, call["prompt"] - known)
        db.execute(
            "INSERT INTO calls (source, source_id, owner, project_id, chat_id, model, calls, new, repeated, written, prompt, at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (source, call["source_id"], call["owner"], call["project_id"], call["chat_id"], call["model"],
             call["calls"], new, call["read"] - new, call["written"], call["prompt"], call["at"]))

    async def watch(self) -> None:
        while True:
            await asyncio.to_thread(self.sync)
            await asyncio.sleep(SYNC_SECONDS)

    # The report

    def report(self, owner: str, period: str, zone: str = "", names: Optional[dict[str, str]] = None,
               now: Optional[float] = None) -> dict:
        tz = _zone(zone)
        today = datetime.fromtimestamp(now or time.time(), tz).date()
        days = PERIODS[period]
        start = datetime.combine(today - timedelta(days=days - 1), datetime.min.time(), tz).timestamp() if days else 0
        with closing(self._open()) as db:
            rows = db.execute(
                "SELECT source, project_id, model, prompt > ? AS long, CAST(at / 900 AS INTEGER) * 900 AS slot, "
                "SUM(calls) AS calls, SUM(new) AS new, SUM(repeated) AS repeated, SUM(written) AS written "
                "FROM calls WHERE owner IN (?, '') AND at >= ? GROUP BY source, project_id, model, long, slot",
                (LONG_PROMPT, owner, start)).fetchall()

        first = today - timedelta(days=days - 1) if days else \
            min((datetime.fromtimestamp(row["slot"], tz).date() for row in rows), default=today)
        span = (today - first).days + 1
        size = 1 if span <= 31 else 7 if span <= 366 else 28
        bars = math.ceil(span / size)
        groups, models, chart = defaultdict(list), defaultdict(list), defaultdict(list)
        names = names or {}
        for row in rows:
            project = row["project_id"]
            groups[("chats", "") if row["source"] == "chat" else
                   ("project", project) if project in names else ("deleted", "")].append(row)
            models[row["model"]].append(row)
            back = (today - datetime.fromtimestamp(row["slot"], tz).date()).days
            chart[bars - 1 - max(0, back) // size].append(row)

        def ranked(parts: Iterable[dict]) -> list[dict]:
            return sorted(parts, key=lambda part: (-part["read"] - part["written"], part.get("name", "")))

        return {
            "period": period, "prices": PRICES, "prices_checked": PRICES_CHECKED, "days_per_bar": size,
            "total": _add_up(rows),
            "where": ranked({"kind": kind, "id": key, "name": names.get(key, ""), **_add_up(part)}
                            for (kind, key), part in groups.items()),
            "models": ranked({"name": model, **_add_up(part)} for model, part in models.items()),
            "chart": [{"day": (today - timedelta(days=(bars - index) * size - 1)).isoformat(),
                       "saved": _add_up(chart[index])["saved"]} for index in range(bars)],
        }


def _zone(name: str) -> tzinfo:
    try:
        return ZoneInfo(name) if name else timezone.utc
    except (KeyError, ValueError, OSError):
        return timezone.utc


def _add_up(rows: Iterable) -> dict:
    rows = list(rows)

    def cost(price: dict, simple: bool) -> float:
        total = 0.0
        for row in rows:
            times = price.get("long", 1) if row["long"] else 1
            read = (row["new"] + row["repeated"]) * price["input"] if simple else \
                row["new"] * price["new"] + row["repeated"] * price["repeated"]
            total += times * (read + row["written"] * price["written"])
        return round(total / 1e6, 6)

    return {
        "calls": sum(row["calls"] for row in rows),
        "read": sum(row["new"] + row["repeated"] for row in rows),
        "written": sum(row["written"] for row in rows),
        "saved": {price["id"]: cost(price, False) for price in PRICES},
        "every_token": {price["id"]: cost(price, True) for price in PRICES},
    }
