"""Read a normal chat of Odysseus, so it can go on as a thread of a project."""
from __future__ import annotations

import base64
import binascii
import io
import json
import logging
import os
import re
from datetime import timezone
from typing import Any, Iterator, Optional

logger = logging.getLogger(__name__)

MAX_PICTURE_BYTES = 5_000_000
_PNG, _JPEG = b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"
_LONGEST_SIDE = 2000
_MEDIA = ("image_url", "input_image", "audio", "input_audio")
# What Odysseus puts below the text of the user when files are added, see chat_handler.py and document_processor.py.
_ATTACHED = re.compile(r"\n*(?:=== File: |\[PDF content|\[Image: [^\]\n]+\]\n|\[Image attached: |\[Attached (?:document|non-text) file\])")
_IMAGE_LINE = re.compile(r"\n*\[Image attached: [^\]\n]+\]")
_THINKING = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>\s*", re.S)
_MADE = re.compile(r"/api/generated-image/([a-f0-9]{8,64}\.(?:png|jpe?g|webp|gif))")
_MADE_IN_TEXT = re.compile(r"!\[[^\]]*\]\([^)\s]*/api/generated-image/[^)\s]+\)")


def find(session_id: str, owner: str) -> Optional[str]:
    """The name of the chat, or nothing when this user has no such chat. Without sign-in there is no owner."""
    from core.database import Session, SessionLocal
    with SessionLocal() as db:
        row = db.query(Session.owner, Session.name).filter(Session.id == session_id).first()
    return None if row is None or (owner and row.owner != owner) else " ".join((row.name or "").split())


def read(session_id: str, owner: str, uploads: Any = None) -> Iterator[dict]:
    """The messages, oldest first, each with its pictures as (name, content)."""
    from core.database import ChatMessage, SessionLocal
    with SessionLocal() as db:
        rows = [(row.role, row.content, row.meta_data, row.timestamp) for row in db.query(ChatMessage).filter(
            ChatMessage.session_id == session_id).order_by(ChatMessage.timestamp)]
    for role, stored, about, at in rows:
        meta = _json(about, dict) or {}
        text, inline = _parts(stored)
        message = {"role": role, "content": text.strip(), "meta": {}, "pictures": [],
                   "created_at": at.replace(tzinfo=timezone.utc).timestamp() if at else None}
        if meta.get("hidden") or role == "system":
            # The summary of older messages. The user never saw it, the model needs it.
            message.update(role="user", content="", meta={"attached": message["content"]})
        elif role == "user":
            _split(message, meta, inline, owner, uploads)
        elif role == "assistant":
            _made(message, meta, session_id, owner)
        else:
            continue
        if message["content"] or message["pictures"] or message["meta"].get("attached"):
            yield message


def _json(text: Any, kind: type) -> Any:
    try:
        found = json.loads(text or "")
    except (TypeError, ValueError):
        return None
    return found if isinstance(found, kind) else None


def _parts(stored: str) -> tuple[str, list[bytes]]:
    """The text, and the pictures that older versions kept inside the message."""
    blocks = _json(stored, list) if stored.lstrip().startswith("[") else None
    if not blocks or not all(isinstance(block, dict) and block.get("type") in ("text", *_MEDIA) for block in blocks):
        return stored, []
    pictures = []
    for block in blocks:
        address = block.get("image_url")
        address = address.get("url") if isinstance(address, dict) else address
        if isinstance(address, str) and address.startswith("data:image/"):
            try:
                pictures.append(base64.b64decode(address.partition(",")[2], validate=True))
            except (binascii.Error, ValueError):
                logger.warning("A picture in a moved chat could not be read")
    return "\n".join(str(block.get("text") or "") for block in blocks if block["type"] == "text"), pictures


def _split(message: dict, meta: dict, inline: list[bytes], owner: str, uploads: Any) -> None:
    """Take apart what the user typed and what Odysseus added to it."""
    added = [item for item in meta.get("attachments") or [] if isinstance(item, dict)]
    names, lost = [], []
    for item in added:
        name = str(item.get("name") or "file")
        if not str(item.get("mime") or "").startswith("image/"):
            names.append(name)
            continue
        content = _uploaded(str(item.get("id") or ""), owner, uploads) or (inline.pop(0) if inline else None)
        picture = content and as_picture(name, content)
        message["pictures"].append(picture) if picture else lost.append(name)
    for content in inline if not added else []:
        picture = as_picture("picture", content)
        if picture:
            message["pictures"].append(picture)
    if added or inline:
        start = _ATTACHED.search(message["content"])
        if start:
            attached = _IMAGE_LINE.sub("", message["content"][start.start():]).strip()
            message["content"] = message["content"][:start.start()].strip()
            if attached:
                message["meta"]["attached"] = attached
    if lost:
        note = "\n".join(f"[Picture that is gone: {name}]" for name in lost)
        message["meta"]["attached"] = f"{message['meta'].get('attached', '')}\n{note}".strip()
    if names or lost:
        message["meta"]["files"] = names + lost


def _uploaded(upload_id: str, owner: str, uploads: Any) -> Optional[bytes]:
    try:
        found = uploads.resolve_upload(upload_id, owner=owner or None) if uploads else None
        if not found:
            return None
        with open(found["path"], "rb") as handle:
            return handle.read()
    except (OSError, KeyError, ValueError):
        logger.warning("An added file of a moved chat could not be read", exc_info=True)
        return None


def _made(message: dict, meta: dict, session_id: str, owner: str) -> None:
    """The pictures that the model made. They stay in the gallery too."""
    from fastapi import HTTPException
    from src.generated_images import resolve_generated_image_path
    message["content"] = _THINKING.sub("", message["content"]).strip()
    for name in dict.fromkeys(_MADE.findall(message["content"] + json.dumps(meta))):
        if not _may_read(name, session_id, owner):
            continue
        try:
            picture = as_picture("picture", resolve_generated_image_path(name).read_bytes())
        except (HTTPException, OSError):
            continue
        if picture:
            message["pictures"].append(picture)
    if message["pictures"]:
        message["content"] = _MADE_IN_TEXT.sub("", message["content"]).strip()


def _may_read(name: str, session_id: str, owner: str) -> bool:
    if not owner:
        return True
    from core.database import GalleryImage, SessionLocal
    from src.generated_images import get_registered_image_owner
    if get_registered_image_owner(name) == owner:
        return True
    with SessionLocal() as db:
        row = db.query(GalleryImage.owner, GalleryImage.session_id).filter(GalleryImage.filename == name).first()
    return bool(row and (row.owner == owner or (not row.owner and row.session_id == session_id)))


def as_picture(name: str, content: bytes) -> Optional[tuple[str, bytes]]:
    """A thread knows .png and .jpg. Other kinds and very large ones are made again."""
    stem = os.path.splitext(os.path.basename(name.replace("\\", "/")))[0].strip()[:60] or "picture"
    known = ".png" if content.startswith(_PNG) else ".jpg" if content.startswith(_JPEG) else ""
    if known and len(content) <= MAX_PICTURE_BYTES:
        return stem + known, content
    from PIL import Image
    try:
        with Image.open(io.BytesIO(content)) as image:
            image.thumbnail((_LONGEST_SIDE, _LONGEST_SIDE))
            small = io.BytesIO()
            if image.mode in ("RGBA", "LA", "P"):
                image.convert("RGBA").save(small, "PNG")
            else:
                image.convert("RGB").save(small, "JPEG", quality=90)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        logger.warning("A picture of a moved chat could not be read")
        return None
    result = small.getvalue()
    return (stem + (".png" if result.startswith(_PNG) else ".jpg"), result) if len(result) <= MAX_PICTURE_BYTES else None
