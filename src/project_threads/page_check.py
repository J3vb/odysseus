"""The page check of a thread: its model opens the page of the project in a real browser and sees it.

Everything happens in the box for commands without a network, see box_server.py: the page of the project starts there,
Chromium opens it there, and only the result comes back, as text. So nothing of the thread's code runs in Odysseus and
no file crosses the border. The script that does the work is page_probe.py. What it prints is read as untrusted text,
because the code of the thread runs next to it.

The user chooses how the page starts in the settings of the project, and only the user: a start command and the address
where it listens. With both empty the files of the copy are served as they are.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
import shlex
import time
import urllib.parse
from typing import Any, Optional

from . import page_probe
from .commands import OFFLINE, is_refused, rules_of
from .tools import _MAX_SEEN_BYTES, _SEEN_KINDS, ToolError, _open_picture, _schema, _text

TOOL = "check_page"
# The longest that every part of the check can take together, see the limits in page_probe.py.
MAX_SECONDS = 300
MAX_COMMAND_CHARS, MAX_ADDRESS_CHARS, MAX_PAGE_CHARS, MAX_CLICK_CHARS, MAX_FILL_TEXT_CHARS = 500, 300, 300, 200, 500
_MAX_OUTPUT_CHARS = 12_000_000
_MAX_SHOWN_ERRORS, _MAX_SHOWN_CHARS = 5, 200
_OWN_HOSTS = ("localhost", "127.0.0.1", "::1")
_SIZE = re.compile(r"\s*(\d{1,5})\s*x\s*(\d{1,5})\s*", re.IGNORECASE)
_STOPPED = {
    "time": f"It took longer than {MAX_SECONDS // 60} minutes, so it was stopped.",
    "space": "It was stopped, because the disk is almost full.",
    "output": "It was stopped, because it printed too much.",
    "stopped": "It was stopped.",
}

CHECK_PAGE = _schema(
    TOOL, "Open the page of this project in a real browser and look at it with your own eyes. It starts the page from your copy of "
    "the code, fills and clicks what you ask, and gives you what the console said and a screenshot. You see the screenshot right after "
    "this call. Use it after a change that can be seen, before you say that it works. The page has no internet.", {
        "page": _text("Which page, such as /settings or game/index.html. Leave it out for the first page"),
        "fill": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "selector": _text("CSS selector, placeholder, or label of the input"),
                "text": _text("Text to put in the input")},
            "required": ["selector", "text"]},
            "description": "Inputs to fill in this order before clicking, each with selector and text"},
        "click": {"type": "array", "items": {"type": "string"},
                  "description": "What to click, in this order: the text on a button, such as Start, or a CSS selector, such as #menu"},
        "wait": {"type": "integer", "description": f"Seconds to wait before the screenshot, at most {page_probe.MAX_WAIT_S}. "
                 f"Normally {page_probe.SETTLE_S}. More for a page that needs time, such as a game"},
        "size": _text("Width x height of the window. Normally 1280x800. 390x844 is a phone")}, ())


def clean_settings(command: Any, address: Any) -> tuple[str, str]:
    """The start command and the address as the user typed them. Raises ValueError with what is wrong."""
    command, address = str(command or "").strip(), str(address or "").strip()
    if not command and not address:
        return "", ""
    if not command or not address:
        raise ValueError("Fill in the start command and the address, or leave both empty")
    if len(command) > MAX_COMMAND_CHARS or any(mark in command for mark in "\n\r\0"):
        raise ValueError(f"The start command must be one line of {MAX_COMMAND_CHARS} characters at most")
    try:
        parts = urllib.parse.urlsplit(address)
        port = parts.port
    except ValueError:
        parts, port = None, None
    if (parts is None or len(address) > MAX_ADDRESS_CHARS or parts.scheme != "http" or parts.hostname not in _OWN_HOSTS
            or parts.username is not None or parts.password is not None or port == 0 or any(mark.isspace() for mark in address)):
        # The page runs in the box of the thread, which has no network. So it can only be on that computer itself.
        raise ValueError("The address must start with http://localhost, such as http://localhost:5173/")
    return command, urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))


def _words(value: Any, most: int) -> str:
    return " ".join(str(value if isinstance(value, (str, int, float)) else "").split())[:most]


def _list(value: Any, most: int) -> list:
    return value[:most] if isinstance(value, list) else []


def _lines_text(value: Any, most: int, collapse_spaces: bool = False) -> str:
    if not isinstance(value, str):
        return ""
    text = "".join(ch for ch in value.replace("\r\n", "\n").replace("\r", "\n") if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    lines = [" ".join(line.split()) for line in text.split("\n")] if collapse_spaces else [line.rstrip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line.strip())[:most]


def read_result(text: str) -> dict:
    """What page_probe.py printed, with every part brought back to what it should be. None of it is trusted."""
    _, mark, found = text.rpartition(page_probe.MARK)
    try:
        result = json.loads(found.strip().split("\n")[0]) if mark else None
    except ValueError:
        result = None
    if not isinstance(result, dict):
        raise ToolError("The page check gave no result. It printed:\n" + (text.strip()[-1_500:] or "[nothing]"))
    if result.get("ok") is not True:
        raise ToolError(str(result.get("why") or "The page could not be looked at.")[:4_000])
    errors = [{"text": _words(item.get("text"), page_probe.MAX_ERROR_CHARS), "place": _words(item.get("place"), 120)}
              for item in _list(result.get("errors"), page_probe.MAX_ERRORS) if isinstance(item, dict)]
    count, status, seconds = result.get("error_count"), result.get("status"), result.get("seconds")
    cleaned = {
        "address": _words(result.get("address"), MAX_ADDRESS_CHARS + MAX_PAGE_CHARS), "served": result.get("served") is True,
        "title": _words(result.get("title"), 200), "status": status if isinstance(status, int) and not isinstance(status, bool) else 0,
        "loaded": result.get("loaded") is not False,
        "clicked": [_words(item, 80) for item in _list(result.get("clicked"), page_probe.MAX_CLICKS)],
        "missed": _words(result.get("missed"), MAX_CLICK_CHARS), "errors": [item for item in errors if item["text"]],
        "count": max(len(errors), count if isinstance(count, int) and not isinstance(count, bool) else 0),
        "outside": result.get("outside") is True, "no_3d": result.get("no_3d") is True,
        "dialogs": [_words(item, 200) for item in _list(result.get("dialogs"), page_probe.MAX_DIALOGS)],
        "seconds": max(0, round(seconds)) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else 0,
        "picture": result.get("picture") if isinstance(result.get("picture"), str) else "",
    }
    filled = [item for item in (_words(entry, 80) for entry in _list(result.get("filled"), page_probe.MAX_FILLS)) if item]
    missed_fill = _words(result.get("missed_fill"), MAX_CLICK_CHARS)
    page_text = _lines_text(result.get("page_text"), page_probe.MAX_PAGE_TEXT_CHARS, collapse_spaces=True)
    server_errors = _lines_text(result.get("server_errors"), page_probe.MAX_SERVER_ERROR_CHARS)
    if filled:
        cleaned["filled"] = filled
    if missed_fill:
        cleaned["missed_fill"] = missed_fill
    if page_text:
        cleaned["page_text"] = page_text
    if server_errors:
        cleaned["server_errors"] = server_errors
    return cleaned


def read_picture(data: str) -> tuple[str, bytes]:
    """The name and the bytes of the screenshot, checked the same way as a picture that a model looks at."""
    try:
        content = base64.b64decode(data, validate=True) if data and len(data) <= _MAX_SEEN_BYTES * 4 // 3 + 4 else b""
    except (binascii.Error, ValueError):
        content = b""
    name = next((f"page{names[0]}" for start, names in _SEEN_KINDS.items() if content.startswith(start)), "")
    if not name or len(content) > _MAX_SEEN_BYTES:
        raise ToolError("The page check gave no screenshot that can be used. Try it once more.")
    _open_picture(name, content)
    return name, content


def where(found: dict) -> str:
    """The address as the user and the model know it. The files of the copy are served at a port that says nothing."""
    if not found["served"]:
        return found["address"]
    return urllib.parse.urlsplit(found["address"]).path.lstrip("/") or "index.html"


def tell(found: dict, sees: bool) -> str:
    """The result for the model."""
    count, errors = found["count"], found["errors"]
    lines = [f"[Checked the page in {found['seconds']} s: {where(found)}{', served from your copy of the code' if found['served'] else ''}]"]
    if found["status"] >= 400:
        lines.append(f"The server answered {found['status']} for this page.")
    if not found["loaded"]:
        lines.append(f"The page was still loading after {page_probe.LOAD_S} seconds.")
    if found["title"]:
        lines.append(f"Title: {found['title']}")
    lines += [f"The page showed a message and waited for OK: \"{text}\"" for text in found["dialogs"]]
    if found.get("filled"):
        lines.append("Filled: " + ", ".join(found["filled"]))
    if found.get("missed_fill"):
        lines.append(f"Not filled: \"{found['missed_fill']}\". Nothing visible has that placeholder, label, or selector.")
    if found["clicked"]:
        lines.append("Clicked: " + ", ".join(found["clicked"]))
    if found["missed"]:
        lines.append(f"Not clicked: \"{found['missed']}\". Nothing visible has that text or fits that selector, so the clicks stopped there.")
    if found.get("page_text"):
        text = found["page_text"]
        lines.append(f"Text on the page:\n{text}" if "\n" in text else f"Text on the page: {text}")
    lines.append("Console: no errors" if not count else f"Console: {count} error{'s' if count > 1 else ''}"
                 + (f", these are the first {len(errors)}" if count > len(errors) else ""))
    lines += [f"- {item['text']}{' (' + item['place'] + ')' if item['place'] else ''}" for item in errors]
    if found.get("server_errors"):
        lines.append(f"Server output:\n{found['server_errors']}")
    if found["outside"]:
        lines.append("Files of other sites did not load, because the page check has no internet. Put them in the project.")
    if found["no_3d"]:
        lines.append("The browser stopped the first time and was started again without its part for 3D. So a 3D scene (WebGL) can "
                     "be empty in the screenshot or give an error about WebGL in the console. That says nothing about your code.")
    lines.append("The screenshot follows right after this, as a picture. Look at it before you say that the page is right." if sees else
                 "You cannot see the screenshot now. Judge by the console, and say in your answer that you did not see the page.")
    return "\n".join(lines)


class PageCheck:
    names = frozenset({TOOL})

    def __init__(self, runner) -> None:
        self._runner = runner
        self._store = runner.store
        # All boxes share the network of their container. Two pages that start at the same address would get mixed up.
        self._one_at_a_time = asyncio.Lock()
        self._source: Optional[str] = None

    def schemas(self, kind: str, sees: bool, can_run: bool) -> list[dict]:
        return [CHECK_PAGE] if kind == "thread" and sees and can_run else []

    def _command(self, asked: dict) -> str:
        if self._source is None:
            with open(page_probe.__file__, encoding="utf-8") as file:
                self._source = file.read()
        return f"python3 -I -c {shlex.quote(self._source)} {shlex.quote(json.dumps(asked))}"

    @staticmethod
    def _clean_fills(raw_fill: Any) -> list[dict]:
        if raw_fill is None:
            return []
        if isinstance(raw_fill, str):
            stripped = raw_fill.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                try:
                    raw_fill = json.loads(stripped)
                except ValueError as exc:
                    raise ToolError(f"fill must be a list of at most {page_probe.MAX_FILLS} items with selector and text") from exc
            elif "=" in raw_fill:
                raw_fill = [raw_fill]
            else:
                raise ToolError(f"fill must be a list of at most {page_probe.MAX_FILLS} items with selector and text")
        if not isinstance(raw_fill, list) or len(raw_fill) > page_probe.MAX_FILLS:
            raise ToolError(f"fill must be a list of at most {page_probe.MAX_FILLS} items with selector and text")
        fills = []
        for item in raw_fill:
            if isinstance(item, dict):
                selector, value = item.get("selector"), item.get("text")
            elif isinstance(item, str) and "=" in item:
                selector, _, value = item.partition("=")
            else:
                raise ToolError(f"fill must be a list of at most {page_probe.MAX_FILLS} items with selector and text")
            if (not isinstance(selector, str) or not selector.strip() or len(selector) > MAX_CLICK_CHARS
                    or not isinstance(value, str) or len(value) > MAX_FILL_TEXT_CHARS):
                raise ToolError(f"fill must be a list of at most {page_probe.MAX_FILLS} items with selector and text")
            fills.append({"selector": selector.strip(), "text": value})
        return fills

    @staticmethod
    def _asked(project: dict, arguments: dict) -> dict:
        page, click, wait, size = (arguments.get(name) for name in ("page", "click", "wait", "size"))
        fills = PageCheck._clean_fills(arguments.get("fill"))
        click = [click] if isinstance(click, str) else click or []
        if not isinstance(click, list) or len(click) > page_probe.MAX_CLICKS or not all(
                isinstance(item, str) and item.strip() and len(item) <= MAX_CLICK_CHARS for item in click):
            raise ToolError(f"click must be a list of at most {page_probe.MAX_CLICKS} texts or CSS selectors")
        if page is not None and (not isinstance(page, str) or len(page) > MAX_PAGE_CHARS):
            raise ToolError("page must be a path, such as /settings or game/index.html")
        if wait is not None and (isinstance(wait, bool) or not isinstance(wait, (int, float)) or wait < 0):
            raise ToolError("wait must be a number of seconds")
        sides = _SIZE.fullmatch(size) if isinstance(size, str) else None
        if size not in (None, "") and not (sides and all(page_probe.MIN_SIDE <= int(side) <= page_probe.MAX_SIDE for side in sides.groups())):
            raise ToolError(f"size must be width x height, such as 1280x800, with sides from {page_probe.MIN_SIDE} to {page_probe.MAX_SIDE}")
        asked = {"command": project["page_command"], "address": project["page_address"], "page": (page or "").strip(),
                 "click": [item.strip() for item in click], "wait": min(wait, page_probe.MAX_WAIT_S) if wait is not None else None,
                 "size": f"{int(sides[1])}x{int(sides[2])}" if sides else ""}
        if fills:
            asked["fill"] = fills
        return asked

    async def call(self, project: dict, chat: dict, arguments: dict) -> tuple[str, list[dict], dict]:
        """Returns the text for the model, the screenshot that comes after it, and what the page shows about the check."""
        if chat["kind"] != "thread":
            raise ToolError("Only a thread can check the page of its copy of the code")
        project = self._store.get_project(project["id"])
        if not project["commands_on"]:
            raise ToolError("The user switched commands off in this project, and the page check needs them. Go on without it and say so.")
        rule = is_refused(project["page_command"], rules_of(project)[1])
        if rule:
            raise ToolError(f"The start command of the page check uses {rule}, which the user never allows in this project. "
                            "Go on without the page check and tell the user.")
        asked = self._asked(project, arguments)
        live = self._runner.live[chat["id"]]
        live.update(activity="waiting to check the page" if self._one_at_a_time.locked() else "checking the page", since=time.time())
        parts: list[str] = []
        room = [_MAX_OUTPUT_CHARS]

        def keep(text: str) -> None:
            if room[0] > 0:
                parts.append(text[:room[0]])
            room[0] -= len(text)

        async with self._one_at_a_time:
            live.update(activity="checking the page", since=time.time())
            _, why = await self._runner.commands.boxes.run(
                f"{chat['project_id']}/{chat['id']}", self._command(asked), OFFLINE, MAX_SECONDS, keep, {})
        if why:
            raise ToolError(f"The page check did not finish. {_STOPPED.get(why, 'It was stopped.')}")
        if room[0] < 0:
            raise ToolError("The page check printed too much to read. Try it once more.")
        found = await asyncio.to_thread(read_result, "".join(parts))
        name, content = await asyncio.to_thread(read_picture, found.pop("picture"))
        kept = await asyncio.to_thread(self._store.add_seen_picture, project["id"], chat["id"], name, content)
        sees = await asyncio.to_thread(self._runner.can_see, project, chat)
        # The model reads every error. The page shows the first ones, in short.
        errors = [{"text": item["text"][:_MAX_SHOWN_CHARS], "place": item["place"]} for item in found["errors"][:_MAX_SHOWN_ERRORS]]
        shown = {"address": where(found), "errors": errors, **{key: found[key] for key in ("clicked", "missed", "count")}}
        for key in ("filled", "missed_fill"):
            if key in found:
                shown[key] = found[key]
        return tell(found, sees), [{"id": kept["id"], "name": name}], {"page": shown}
