"""Find projects and chats that use the same model from another server on the laptop, and move them.

Hermes and Odysseus can both have a model on the laptop. A question to the one from Hermes
loads it a second time, and there is no memory for that.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from urllib.parse import urlparse

from sqlalchemy import func, or_

from core.database import ModelEndpoint, SessionLocal
from core.database import Session as ChatSession
from src.constants import PROJECT_THREADS_DIR
from src.endpoint_resolver import build_chat_url, build_headers

LAPTOP_HOSTS = ("host.docker.internal", "localhost", "127.0.0.1")
HERMES_PORT = 18434
# Every place in the database of Projects that holds a model.
PROJECT_PLACES = (
    ("projects", "main_endpoint_id", "main_model"),
    ("projects", "thread_endpoint_id", "thread_model"),
    ("chats", "endpoint_id", "model"),
)


def _names(cached: str | None) -> set[str]:
    try:
        found = json.loads(cached or "[]")
    except ValueError:
        return set()
    return {name for name in found if isinstance(name, str)} if isinstance(found, list) else set()


def _others(db, ours: ModelEndpoint, models: list[str]) -> list[tuple[ModelEndpoint, list[str]]]:
    """Other servers on this laptop, with the models that ours has too."""
    found = []
    for row in db.query(ModelEndpoint).filter(ModelEndpoint.id != ours.id).all():
        same = sorted(_names(row.cached_models) & set(models))
        if same and urlparse(row.base_url or "").hostname in LAPTOP_HOSTS:
            found.append((row, same))
    return found


def _marks(values: list[str]) -> str:
    return ", ".join("?" * len(values))


def _chats(db, row: ModelEndpoint, same: list[str]):
    return db.query(ChatSession).filter(
        ChatSession.model.in_(same),
        or_(
            ChatSession.endpoint_id == row.id,
            ChatSession.endpoint_id.is_(None) & (ChatSession.endpoint_url == build_chat_url(row.base_url)),
        ),
    )


def _projects_db(path: str | None) -> str | None:
    path = path or os.path.join(PROJECT_THREADS_DIR, "projects.db")
    return path if os.path.exists(path) else None


def _ours(db, base_url: str) -> ModelEndpoint | None:
    return db.query(ModelEndpoint).filter(ModelEndpoint.base_url == base_url).first()


def count_elsewhere(base_url: str, models: list[str], projects_db: str | None = None) -> dict | None:
    """Say how many projects and chats use one of these models from another server, or None."""
    with SessionLocal() as db:
        ours = _ours(db, base_url)
        others = _others(db, ours, models) if ours else []
        if not others:
            return None
        chats = sum(_chats(db, row, same).with_entities(func.count()).scalar() for row, same in others)
        projects = set()
        if path := _projects_db(projects_db):
            with closing(sqlite3.connect(path, timeout=5)) as store:
                for row, same in others:
                    for table, server, model in PROJECT_PLACES:
                        key = "id" if table == "projects" else "project_id"
                        projects.update(
                            item[0]
                            for item in store.execute(
                                f"SELECT {key} FROM {table} WHERE {server} = ? AND {model} IN ({_marks(same)})",
                                [row.id, *same],
                            )
                        )
        if not chats and not projects:
            return None
        hermes = any(urlparse(row.base_url).port == HERMES_PORT for row, _ in others)
        return {
            "server": "Hermes" if hermes else others[0][0].name,
            "models": sorted({name for _, same in others for name in same}),
            "projects": len(projects),
            "chats": chats,
        }


def move_here(base_url: str, models: list[str], projects_db: str | None = None) -> None:
    """Let those projects and chats use our server. The model stays the same."""
    with SessionLocal() as db:
        ours = _ours(db, base_url)
        others = _others(db, ours, models) if ours else []
        if not others:
            return
        for row, same in others:
            _chats(db, row, same).update(
                {
                    ChatSession.endpoint_id: ours.id,
                    ChatSession.endpoint_url: build_chat_url(ours.base_url),
                    ChatSession.headers: build_headers(ours.api_key, ours.base_url),
                    # Moving a chat is no reason to put it on top of the list.
                    ChatSession.updated_at: ChatSession.updated_at,
                },
                synchronize_session=False,
            )
        if path := _projects_db(projects_db):
            with closing(sqlite3.connect(path, timeout=30)) as store, store:
                for row, same in others:
                    for table, server, model in PROJECT_PLACES:
                        store.execute(
                            f"UPDATE {table} SET {server} = ? WHERE {server} = ? AND {model} IN ({_marks(same)})",
                            [ours.id, row.id, *same],
                        )
        db.commit()
