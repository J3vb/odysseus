"""Brings the pictures of projects into the gallery, where they stay and can be searched.

A picture is on the disk once: the gallery gets a second name (hard link) for the same file. So it stays in the gallery
when its thread or project is deleted, and the other way around. That name sits in the folder of the projects, because
Docker can mount that folder apart from data/generated_images, and a hard link cannot go from one mount to another."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

from src.constants import PROJECT_THREADS_DIR

logger = logging.getLogger(__name__)

BY_USER = "project-upload"
BY_CHAT = "project"
_MAX_TEXT = 2_000
_LOOK_AGAIN = timedelta(days=1)
_MAX_IDS = 500
# The other pictures in the gallery have names of 12 characters.
_NAME = re.compile(r"[a-f0-9]{32}\.(png|jpg|gif|webp)")
_lock = threading.Lock()

_PICTURES = """
SELECT s.id, s.name, s.kind, s.created_at, s.project_id, p.name AS project_name, p.owner, s.chat_id,
       CASE c.kind WHEN 'thread' THEN c.title ELSE '' END AS thread_title
FROM shown_files s JOIN projects p ON p.id = s.project_id JOIN chats c ON c.id = s.chat_id
WHERE s.kind IN ('sent', 'image') AND s.name NOT LIKE '%.svg'
UNION ALL
SELECT d.id, d.name, 'sent', d.created_at, d.project_id, p.name, p.owner, '', ''
FROM documents d JOIN projects p ON p.id = d.project_id WHERE d.kind = 'picture'
ORDER BY 4
"""


def _images(folder: str) -> Path:
    return Path(folder) / "gallery"


def path_of(filename: object) -> Optional[Path]:
    """The file of a gallery picture that came from a project, or None for every other picture."""
    if not isinstance(filename, str) or not _NAME.fullmatch(filename):
        return None
    path = _images(PROJECT_THREADS_DIR) / filename
    return path if path.is_file() else None


def _extension(start: bytes) -> str:
    if start.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if start.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if start[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return ".webp" if start[:4] == b"RIFF" and start[8:12] == b"WEBP" else ""


def _texts(db: sqlite3.Connection, chat_ids: Iterable[str]) -> dict[str, str]:
    """The words that belong to a picture: the message it was sent with, or the description it was made from."""
    found: dict[str, str] = {}
    for chat_id in chat_ids:
        described: dict[str, str] = {}
        for row in db.execute("SELECT role, content, meta FROM messages WHERE chat_id = ? AND "
                              "(meta LIKE '%\"pictures\"%' OR meta LIKE '%make_pictures%') ORDER BY id", (chat_id,)):
            meta = json.loads(row["meta"])
            for call in meta.get("tool_calls") or []:
                if call["function"]["name"] == "make_pictures":
                    try:
                        described[call["id"]] = str(json.loads(call["function"]["arguments"]).get("description") or "")
                    except (ValueError, AttributeError):
                        pass
            text = row["content"] if row["role"] == "user" else described.get(meta.get("call_id"), "")
            for picture in meta.get("pictures") or []:
                if text:
                    found.setdefault(picture["id"], text[:_MAX_TEXT])
    return found


def _put(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def write_apart(path: Path, content: bytes) -> None:
    """Change a file in the gallery without changing the picture in the project that shares its bytes."""
    new = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        new.write_bytes(content)
        os.replace(new, path)
    finally:
        new.unlink(missing_ok=True)


def bring_in(folder: Optional[str] = None) -> None:
    """Add what is new in the projects. Never raises: the gallery also has to open when this fails."""
    folder = folder or PROJECT_THREADS_DIR
    path = os.path.join(folder, "projects.db")
    if not os.path.isfile(path):
        return
    try:
        with _lock, closing(sqlite3.connect(path, timeout=10)) as projects:
            projects.row_factory = sqlite3.Row
            _bring_in(projects, Path(folder) / "shown", _images(folder))
    except Exception:
        logger.warning("The pictures of the projects could not be put in the gallery", exc_info=True)


def _bring_in(projects: sqlite3.Connection, shown: Path, images: Path) -> None:
    from core.database import GalleryImage, SessionLocal

    pictures = {row["id"]: dict(row) for row in projects.execute(_PICTURES)}
    db = SessionLocal()
    try:
        known = {file_id for (file_id,) in db.query(GalleryImage.project_file_id).filter(GalleryImage.project_file_id.isnot(None))}
        new = [picture for file_id, picture in pictures.items() if file_id not in known]
        texts = _texts(projects, {picture["chat_id"] for picture in new if picture["chat_id"]}) if new else {}
        for picture in new:
            try:
                _add(db, picture, texts.get(picture["id"], ""), shown, images, pictures)
                db.commit()
            except Exception:
                db.rollback()
                logger.warning("Picture %s could not be put in the gallery", picture["id"], exc_info=True)
        _refresh_names(db, projects)
        _refresh_texts(db, projects)
        db.commit()
    finally:
        db.close()


def _add(db, picture: dict, text: str, shown: Path, images: Path, pictures: dict[str, dict]) -> None:
    from core.database import GalleryImage
    from routes.gallery.gallery_helpers import _extract_exif

    source = shown / picture["id"]
    if not source.is_file():
        return
    with open(source, "rb") as handle:
        extension = _extension(handle.read(12))
    if not extension:
        return
    content = source.read_bytes()
    file_hash = hashlib.sha256(content).hexdigest()
    filename, owner = picture["id"] + extension, picture["owner"] or None
    about = {"project_id": picture["project_id"], "project_name": picture["project_name"],
             "project_chat_id": picture["chat_id"], "project_thread": picture["thread_title"],
             "project_file_id": picture["id"], "project_text": text}
    mine = db.query(GalleryImage).filter(GalleryImage.owner == owner, GalleryImage.is_active.is_(True))

    if mine.filter(GalleryImage.file_hash == file_hash, GalleryImage.project_id == picture["project_id"]).first():
        # The main chat passes a picture on to its threads. Remember this one, but show it once.
        db.add(GalleryImage(id=str(uuid.uuid4()), filename=filename, prompt=picture["name"], owner=owner,
                            file_hash=file_hash, is_active=False, **about))
        return
    exif = _extract_exif(content)
    exif.pop("exif_error", None)
    fields = {**exif, **about, "file_hash": file_hash, "file_size": len(content), "filename": filename,
              "project_file_name": picture["name"],
              "created_at": datetime.fromtimestamp(picture["created_at"], timezone.utc).replace(tzinfo=None)}
    _put(source, images / filename)
    # A chat that shows a file again replaces the old one, so a new screenshot of the same page does so here too.
    old = mine.filter(GalleryImage.project_id == picture["project_id"], GalleryImage.project_chat_id == picture["chat_id"],
                      GalleryImage.project_file_name == picture["name"], GalleryImage.favorite.isnot(True),
                      GalleryImage.album_id.is_(None)).first()
    if old and old.project_file_id not in pictures:
        before = images / old.filename
        for key, value in fields.items():
            setattr(old, key, value)
        db.commit()
        before.unlink(missing_ok=True)
        return
    db.add(GalleryImage(id=str(uuid.uuid4()), prompt=picture["name"], owner=owner,
                        model=BY_USER if picture["kind"] == "sent" else BY_CHAT, **fields))


def _refresh_names(db, projects: sqlite3.Connection) -> None:
    """Names can change. Of a deleted project or thread the last name stays."""
    from core.database import GalleryImage

    names = {row["id"]: row["name"] for row in projects.execute("SELECT id, name FROM projects")}
    titles = {row["id"]: row["title"] for row in projects.execute("SELECT id, title FROM chats WHERE kind = 'thread'")}
    for column, name_column, live in ((GalleryImage.project_id, GalleryImage.project_name, names),
                                      (GalleryImage.project_chat_id, GalleryImage.project_thread, titles)):
        for key, name in db.query(column, name_column).filter(column.isnot(None)).distinct().all():
            if key in live and live[key] != name:
                db.query(GalleryImage).filter(column == key).update({name_column: live[key]}, synchronize_session=False)


def _refresh_texts(db, projects: sqlite3.Connection) -> None:
    """A picture is there a moment before the message that it belongs to."""
    from core.database import GalleryImage

    since = datetime.fromtimestamp(time.time(), timezone.utc).replace(tzinfo=None) - _LOOK_AGAIN
    waiting = db.query(GalleryImage).filter(
        GalleryImage.project_text == "", GalleryImage.project_chat_id != "", GalleryImage.is_active.is_(True),
        GalleryImage.created_at > since).limit(_MAX_IDS).all()
    texts = _texts(projects, {row.project_chat_id for row in waiting}) if waiting else {}
    for row in waiting:
        if texts.get(row.project_file_id):
            row.project_text = texts[row.project_file_id]


def forget_all(db) -> None:
    """Empty the gallery of project pictures. They stay in their projects, so remember them or they come back."""
    from core.database import GalleryImage

    rows = db.query(GalleryImage).filter(GalleryImage.project_file_id.isnot(None))
    for (filename,) in rows.filter(GalleryImage.is_active.is_(True)).with_entities(GalleryImage.filename).all():
        path = path_of(filename)
        if path:
            path.unlink(missing_ok=True)
    rows.update({"is_active": False, "album_id": None, "session_id": None, "favorite": False, "prompt": "", "caption": "",
                 "tags": "", "ai_tags": "", "project_text": "", "taken_at": None, "camera_make": None, "camera_model": None,
                 "gps_lat": None, "gps_lng": None}, synchronize_session=False)
