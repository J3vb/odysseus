"""Pictures that a chat makes with the picture model on the laptop.

Odysseus Companion does the work (scripts/companion_pictures.py). This side leaves a request
as a file and waits for the pictures. A thread waits with it when there is no free memory."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from .commands import WaitForUser
from .git_ops import GitError
from .pulls import Busy
from .store import WAITING
from .tools import FileTools, ToolError, _schema, _text

KIND = "pictures"
GB = 1024**3
MAX_PICTURES = 4
_MAX_PROMPT = 2_000
_MAX_BYTES = 20_000_000
_LOOK_S = 0.5
_WAIT_S = 45 * 60
_PNG = b"\x89PNG\r\n\x1a\n"

MAKE_PICTURES = _schema(
    "make_pictures", "Make new pictures from a description with a picture model on this computer: photos, drawings, icons, "
    "backgrounds. The user sees them in the chat right away, so do not show them again. This takes about 5 to 30 seconds. "
    "The model often makes mistakes in written text. For a simple icon, diagram or a picture with text, an .svg file is better.", {
        "description": _text("What must be in the picture, the style, the light and the colours. Write it in English, "
                             "in full sentences. Describe only what must be there."),
        "name": _text("Short file name without extension, such as city-evening"),
        "count": {"type": "integer", "description": f"How many different ones, 1 to {MAX_PICTURES}. Normally 1."},
        "shape": {"type": "string", "enum": ["square", "wide", "tall"]}}, ("description", "name"))
SAVE_PICTURE = _schema(
    "save_picture", "Put a picture that this chat made in the project, so the code can use it.", {
        "name": _text("File name of the picture, such as city-evening.png"),
        "path": _text("New .png file relative to the project")}, ("name", "path"))


class Laptop:
    """The folder that is shared with Odysseus Companion."""

    def __init__(self, folder: Path, read_state: Callable[[], dict]) -> None:
        self._folder = folder
        self._read_state = read_state

    def state(self) -> dict:
        state = self._read_state()
        working = bool(state["available"] and not state["stale"])
        return {"companion": working, "status": state["status"] if working else "absent",
                "progress": state.get("progress"), "error": state.get("error", ""),
                "free": state.get("free", 0), "need": state.get("need", 0),
                "waiting": any(self._folder.glob("requests/*.json"))}

    def ask(self, action: str, **content) -> None:
        from core.atomic_io import atomic_write_json

        name = f"{time.time_ns()}-{uuid.uuid4().hex[:8]}.json"
        atomic_write_json(str(self._folder / "requests" / name), {"action": action, **content})

    async def make(self, description: str, count: int, shape: str) -> dict:
        """Ask for pictures and wait for them. Returns the bytes, or that there was no memory."""
        job = uuid.uuid4().hex
        place = self._folder / "made" / job
        await asyncio.to_thread(self.ask, "make", id=job, prompt=description, count=count, shape=shape)
        until, done = time.monotonic() + _WAIT_S, False
        try:
            while not (place / "result.json").exists():
                if time.monotonic() > until or not self.state()["companion"]:
                    raise ToolError("The picture model on the laptop does not answer. Go on without pictures and say so.")
                await asyncio.sleep(_LOOK_S)
            done = True
            return await asyncio.to_thread(self._collect, place, count)
        finally:
            if not done:
                self.ask("cancel", id=job)

    @staticmethod
    def _collect(place: Path, count: int) -> dict:
        try:
            result = json.loads((place / "result.json").read_text(encoding="utf-8"))
            if result["ok"]:
                result["pictures"] = []
                for number in range(1, count + 1):
                    path = place / f"{number}.png"
                    if path.stat().st_size > _MAX_BYTES:
                        raise ValueError("too large")
                    content = path.read_bytes()
                    if not content.startswith(_PNG):
                        raise ValueError("not a picture")
                    result["pictures"].append(content)
            return result
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ToolError("The pictures did not arrive in one piece. Try it once more.") from exc
        finally:
            shutil.rmtree(place, ignore_errors=True)


class Pictures:
    names = frozenset({"make_pictures", "save_picture"})

    def __init__(self, runner) -> None:
        self._runner = runner
        self._store = runner.store
        self.laptop: Optional[Laptop] = None

    def schemas(self, kind: str) -> list[dict]:
        if self.laptop is None or self.laptop.state()["status"] not in ("ready", "making"):
            return []
        return [MAKE_PICTURES, SAVE_PICTURE] if kind == "thread" else [MAKE_PICTURES]

    async def call(self, project: dict, chat: dict, files: FileTools, call: dict, arguments: dict) -> tuple[str, list[dict]]:
        """Returns the text for the model and the pictures that belong to it."""
        if call["function"]["name"] == "save_picture":
            if chat["kind"] != "thread":
                raise ToolError("Only a thread can change files")
            return await asyncio.to_thread(self._save, chat, files, arguments), []
        description, name, count, shape = self._read(arguments)
        asked = self._asked(self._store.get_chat(chat["id"]))
        answer = asked.get("answer") if asked.get("call_id") == call["id"] else None
        if answer:
            self._store.update_chat(chat["id"], asked="")
        if answer == "without":
            raise ToolError("The user wants you to go on without pictures. Do not try it again.")
        state = self.laptop.state() if self.laptop else {"companion": False, "status": "absent"}
        if state["status"] not in ("ready", "making"):
            raise ToolError("Pictures cannot be made on this computer right now. Go on without them and say so.")
        if state["status"] == "ready" and state["free"] < state["need"]:
            self._no_room(chat, call["id"], state["need"])
        self._runner.live[chat["id"]].update(activity="making pictures", since=time.time())
        result = await self.laptop.make(description, count, shape)
        if not result["ok"]:
            if result.get("why") == "memory":
                self._no_room(chat, call["id"], state["need"])
            raise ToolError(str(result.get("error") or "The pictures could not be made"))
        kept = await asyncio.to_thread(self._keep, project, chat, name, result["pictures"])
        names = ", ".join(item["name"] for item in kept)
        return f"Made {names}. The user sees {'it' if count == 1 else 'them'} in the chat.", kept

    @staticmethod
    def _read(arguments: dict) -> tuple[str, str, int, str]:
        description, name = arguments.get("description"), arguments.get("name")
        count, shape = arguments.get("count", 1), arguments.get("shape") or "square"
        if not isinstance(description, str) or not description.strip():
            raise ToolError("description is required")
        if len(description) > _MAX_PROMPT:
            raise ToolError(f"The description can have {_MAX_PROMPT} characters at most")
        if isinstance(count, str) and count.isdigit():
            count = int(count)
        if type(count) is not int or not 1 <= count <= MAX_PICTURES:
            raise ToolError(f"count must be 1 to {MAX_PICTURES}")
        if shape not in ("square", "wide", "tall"):
            raise ToolError("shape must be square, wide or tall")
        stem = os.path.splitext(os.path.basename(str(name or "").replace("\\", "/")))[0]
        stem = re.sub(r"[^\w -]+", "", stem).strip()[:60] or "picture"
        return description.strip(), stem, count, shape

    def _no_room(self, chat: dict, call_id: str, need: int) -> None:
        if chat["kind"] != "thread":
            raise ToolError(f"There is not enough free memory for pictures: {need / GB:.0f} GB must be free. Tell the user to "
                            "close a large program, such as a game, and to ask again.")
        self._store.update_chat(chat["id"], asked=json.dumps({
            "id": uuid.uuid4().hex, "kind": KIND, "name": "make_pictures", "call_id": call_id, "command": "",
            "since": time.time()}))
        self._store.log(chat["project_id"], chat["id"], "pictures", text="Waits for free memory")
        raise WaitForUser()

    def _keep(self, project: dict, chat: dict, name: str, pictures: list[bytes]) -> list[dict]:
        kept = []
        for content in pictures:
            kept.append(self._store.add_picture(project["id"], chat["id"], f"{name}.png", content, "image"))
        return kept

    def _save(self, chat: dict, files: FileTools, arguments: dict) -> str:
        name, path = arguments.get("name"), arguments.get("path")
        if not isinstance(name, str) or not isinstance(path, str) or not path.lower().endswith(".png"):
            raise ToolError("Give the name of the picture and a path that ends in .png")
        found = next((item for item in self._store.list_shown_files(chat["project_id"])
                      if item["chat_id"] == chat["id"] and item["kind"] == "image" and item["name"] == name.strip()), None)
        if found is None:
            raise ToolError(f"This chat has no picture with the name {name}")
        with open(self._store.shown_path(found["id"]), "rb") as handle:
            return files.put(path, handle.read())

    # Waiting for memory

    @staticmethod
    def _asked(chat: dict) -> dict:
        asked = json.loads(chat["asked"]) if chat["asked"] else {}
        return asked if asked.get("kind") == KIND else {}

    def shown(self, chat: dict) -> Optional[dict]:
        """What the page tells about a thread that waits for memory."""
        asked = self._asked(chat)
        if not asked or chat["status"] != WAITING:
            return None
        state = self.laptop.state() if self.laptop else {}
        return {"id": asked["id"], "since": asked["since"], "free": state.get("free", 0), "need": state.get("need", 0)}

    def _go_on(self, chat: dict, asked: dict, answer: str) -> None:
        self._store.update_chat(chat["id"], asked=json.dumps({**asked, "answer": answer}))
        self._runner.resume(chat)

    def go_on_without(self, chat_id: str, question: str) -> None:
        chat = self._store.get_chat(chat_id)
        asked = self._asked(chat)
        if chat["status"] != WAITING or asked.get("id") != question or asked.get("answer"):
            raise GitError("This thread does not wait for memory any more")
        if self._runner.is_working(chat_id):
            raise Busy("This thread is still busy. Try again.")
        self._store.log(chat["project_id"], chat_id, "pictures", text="The user goes on without pictures")
        self._go_on(chat, asked, "without")

    def look(self) -> None:
        """Let one waiting thread go on when there is room again. The next one follows at the next look."""
        waiting = [chat for chat in self._store.waiting_chats() if self._asked(chat) and not self._runner.is_working(chat["id"])]
        if not waiting or self.laptop is None:
            return
        state = self.laptop.state()
        if state["status"] == "ready" and state["free"] >= state["need"]:
            chat = min(waiting, key=lambda item: self._asked(item)["since"])
            self._go_on(chat, self._asked(chat), "room")
