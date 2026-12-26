"""The only tools a project chat has. There is no mail or settings tool here.

Commands are in commands.py, the internet is in web.py."""
from __future__ import annotations

import copy
import io
import json
import os
import warnings
from typing import Any, Callable, Optional

from src.agent_runtime.path_policy import _is_sensitive_path
from src.path_confinement import confine

from .git_ops import Git

_MAX_READ_BYTES = 2_000_000
_MAX_WRITE_CHARS = 1_000_000
_MAX_OUTPUT_CHARS = 16_000
_MAX_LINES = 400
_MAX_ENTRIES = 500
_MAX_HITS = 100
_MAX_HITS_PER_FILE = 5
_MAX_NAMES = 30
SHOWN_KINDS = {".svg": "image", ".png": "image", ".jpg": "image", ".jpeg": "image", ".gif": "image",
               ".webp": "image", ".html": "page"}
_MAX_SHOWN_BYTES = 10_000_000
# What a model can look at, by the first bytes of the file. The limit is the one for a picture that the user sends.
_SEEN_KINDS = {b"\x89PNG\r\n\x1a\n": (".png",), b"\xff\xd8\xff": (".jpg", ".jpeg")}
_MAX_SEEN_BYTES = 5_000_000
# A small file can hold a picture that takes gigabytes to open. A screen of 5120 by 2880 is 15 million.
_MAX_SEEN_PIXELS = 20_000_000
_ENV_EXAMPLES = frozenset({".env.example", ".env.sample", ".env.template"})


_MAX_STEPS = 12
_MAX_STEP_CHARS = 120
_MAX_QUESTION_CHARS = 300
_MAX_LABEL_CHARS = 80
_MAX_DETAIL_CHARS = 200
MAX_SUGGESTIONS = 6
_STEP_STATES = {"done": "done", "completed": "done", "doing": "doing", "in_progress": "doing", "running": "doing"}


class ToolError(ValueError):
    pass


def _open_picture(name: str, content: bytes) -> None:
    """Refuse a picture that cannot be opened in full, or that is too large to open.

    The model server refuses a whole question when one picture in it is damaged. That picture stays in the chat, so
    every later step would fail on it."""
    from PIL import Image

    try:
        with warnings.catch_warnings():
            # Pillow warns from 89 million pixels. The limit here is lower, and it is checked before the picture is opened.
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as image:
                width, height = image.size
                if width * height > _MAX_SEEN_PIXELS:
                    raise ToolError(f"{name} is {width} by {height} pixels. That is too large to look at, make a smaller picture.")
                image.load()
    except ToolError:
        raise
    except Image.DecompressionBombError as exc:
        raise ToolError(f"{name} has too many pixels to look at. Make a smaller picture.") from exc
    except Exception as exc:  # Pillow has many errors for a damaged file, and each of them means the same here
        raise ToolError(f"{name} cannot be opened as a picture. It is damaged or not complete. Make it again.") from exc


def _schema(name: str, description: str, properties: dict, required: tuple[str, ...]) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": list(required)}}}


def _text(description: str) -> dict:
    return {"type": "string", "description": description}


READ_TOOLS = [
    _schema("list_files", "List files and folders inside the project.", {
        "path": _text("Folder relative to the project, empty for the top folder"),
        "recursive": {"type": "boolean", "description": "Also list files in subfolders"}}, ()),
    _schema("read_file", "Read a text file.", {
        "path": _text("File relative to the project"),
        "start_line": {"type": "integer", "description": "First line, starting at 1"},
        "line_count": {"type": "integer", "description": f"At most {_MAX_LINES}"}}, ("path",)),
    _schema("search_files", "Find files with a text in their name and lines that contain that text. "
            "The text is literal. Upper and lower case are the same.", {
        "text": _text("Text to find"),
        "path": _text("Only search in this file or folder")}, ("text",)),
]

WRITE_TOOLS = [
    _schema("write_file", "Create a file or replace its full content.", {
        "path": _text("File relative to the project"),
        "content": _text("The full new content")}, ("path", "content")),
    _schema("edit_file", "Replace one piece of text in a file. old_text must occur exactly once.", {
        "path": _text("File relative to the project"),
        "old_text": _text("Exact text that is in the file now"),
        "new_text": _text("Text to put in its place")}, ("path", "old_text", "new_text")),
    _schema("delete_file", "Delete one file.", {
        "path": _text("File relative to the project")}, ("path",)),
]

SHOW_TOOLS = [
    _schema("show_file", "Show a picture or a page to the user next to the chat. This is not part of the code. "
            "Give the content of a new .svg or .html file, or the path of an existing picture or page in the project. "
            "A page must be one file with its styles and scripts inside. The small preview stands still, the scripts run "
            "when the user opens the page. It has no internet.", {
        "name": _text("File name with extension, such as sketch.svg"),
        "content": _text("The full content of a new .svg or .html file"),
        "path": _text("Or a file in the project to show")}, ("name",)),
]

STEP_TOOLS = [
    _schema("update_steps", "Show the user your plan as a short list that is ticked off. Send the full list every time.", {
        "steps": {"type": "array", "items": {
            "type": "object", "required": ["text", "status"], "properties": {
                "text": _text("A few plain words, in the language of the task, without names of tools"),
                "status": {"type": "string", "enum": ["done", "doing", "todo"]}}}}}, ("steps",)),
]

ASK_TOOLS = [
    _schema("ask_user", "Ask the user one question with two to four answers to choose from, shown as buttons. "
            "Your work stops until the user answers, so call no other tool after it. The user can also type an own answer.", {
        "question": _text("One short question, in the language of the user"),
        "options": {"type": "array", "items": {
            "type": "object", "required": ["label"], "properties": {
                "label": _text("The answer in a few words"),
                "detail": _text("One short sentence: what happens with this choice"),
                "recommended": {"type": "boolean", "description": "true for the one answer that you advise"}}}}},
            ("question", "options")),
]

_WORKER = "Start a worker thread that changes files in its own copy of the code"

MAIN_TOOLS = [
    _schema("suggest_threads", "Show the user a list of threads that you propose. Nothing starts: the user presses a "
            "button for the ones that may start. Use it when you came up with the work yourself, or when the user asks what "
            "could be done.", {
        "threads": {"type": "array", "items": {
            "type": "object", "required": ["title", "why", "task"], "properties": {
                "title": _text("Short title, in the language of the user"),
                "why": _text("One short sentence for the user: what it brings"),
                "task": _text("Complete task for the thread, with the files, the wanted result and any limits. "
                              "It sees only this text.")}}}}, ("threads",)),
    _schema("start_thread", f"{_WORKER}. The thread sees only the task text, so write everything it needs in there.", {
        "title": _text("Short title"),
        "task": _text("Complete task, with the files, the wanted result and any limits")}, ("title", "task")),
    _schema("message_thread", "Send a message to a thread that already exists: more work on the same task, a correction or an answer. "
            "The thread knows its own work, but not this chat. It reads the message at its next step when it is working.", {
        "thread_id": _text("Id from list_threads"),
        "message": _text("Everything the thread needs to know, written for the thread")}, ("thread_id", "message")),
    _schema("stop_thread", "Stop a thread that is working. Its work so far is kept. Only when the user asks for it.", {
        "thread_id": _text("Id from list_threads")}, ("thread_id",)),
    _schema("read_thread", "Read the task, the last answer and the changed files of one thread.", {
        "thread_id": _text("Id from list_threads")}, ("thread_id",)),
    _schema("update_overview", "Replace the project overview. Every chat of the project reads it.", {
        "overview": _text("One page with the decisions and the current state")}, ("overview",)),
]


def main_tools(can_run: bool) -> list[dict]:
    """The tools of the main chat, which have to say it when a thread can also run something."""
    result = copy.deepcopy(MAIN_TOOLS)
    for function in (schema["function"] for schema in result):
        if can_run and function["name"] == "start_thread":
            function["description"] = function["description"].replace(_WORKER, f"{_WORKER}, and that can run commands and tests there")
    return result


def clean_steps(steps: Any) -> list[dict]:
    """The plan of a thread. A local model does not always follow the form exactly."""
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except ValueError as exc:
            raise ToolError("steps must be a list") from exc
    if not isinstance(steps, list):
        raise ToolError("steps must be a list")
    result = []
    for step in steps:
        step = step if isinstance(step, dict) else {"text": step}
        text = " ".join(str(step.get("text") or "").split())[:_MAX_STEP_CHARS]
        status = str(step.get("status") or "").strip().lower().replace(" ", "_")
        if text:
            result.append({"text": text, "status": _STEP_STATES.get(status, "todo")})
    if not result:
        raise ToolError("Give at least one step with a text")
    if len(result) > _MAX_STEPS:
        raise ToolError(f"Use at most {_MAX_STEPS} steps")
    return result


def clean_question(question: Any, options: Any) -> dict:
    """A question with its buttons. A local model does not always follow the form exactly."""
    if isinstance(options, str):
        try:
            options = json.loads(options)
        except ValueError as exc:
            raise ToolError("options must be a list") from exc
    if not isinstance(question, str) or not question.strip():
        raise ToolError("question is required")
    if not isinstance(options, list):
        raise ToolError("options must be a list")
    result: list[dict] = []
    for option in options:
        option = option if isinstance(option, dict) else {"label": option}
        label = " ".join(str(option.get("label") or "").split())[:_MAX_LABEL_CHARS]
        if label and label not in [item["label"] for item in result]:
            advised = str(option.get("recommended")).lower() == "true" and not any(item["recommended"] for item in result)
            result.append({"label": label, "detail": " ".join(str(option.get("detail") or "").split())[:_MAX_DETAIL_CHARS],
                           "recommended": advised})
    if not 2 <= len(result) <= 4:
        raise ToolError("Give two to four different options, each with a label")
    return {"question": " ".join(question.split())[:_MAX_QUESTION_CHARS], "options": result}


def clean_suggestions(threads: Any) -> list[dict]:
    """Threads that the main chat proposes. A local model does not always follow the form exactly."""
    if isinstance(threads, str):
        try:
            threads = json.loads(threads)
        except ValueError as exc:
            raise ToolError("threads must be a list") from exc
    if not isinstance(threads, list) or not all(isinstance(item, dict) for item in threads):
        raise ToolError("threads must be a list of objects with a title, why and task")
    result: list[dict] = []
    for item in threads:
        title, why = (" ".join(str(item.get(key) or "").split()) for key in ("title", "why"))
        task = str(item.get("task") or "").strip()
        if not title or not task:
            raise ToolError("Every thread needs a title and a complete task")
        result.append({"title": title[:80], "why": why[:_MAX_DETAIL_CHARS], "task": task, "chat_id": "",
                       "folder": str(item.get("folder") or "")})
    if not 1 <= len(result) <= MAX_SUGGESTIONS:
        raise ToolError(f"Suggest one to {MAX_SUGGESTIONS} threads")
    return result


def suggestions_text(suggested: list[dict]) -> str:
    """What the model reads about its own list, also later when some of them were started."""
    lines = [f"- {item['title']}: " + (f"started by the user, id {item['chat_id']}" if item["chat_id"] else "not started")
             for item in suggested]
    return "\n".join(["The user sees this list and starts what may start. Do not start these threads yourself.", *lines])


def parse_arguments(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError) as exc:
        raise ToolError("The arguments are not valid JSON. Send the call again, in smaller parts if it was long.") from exc
    if not isinstance(value, dict):
        raise ToolError("The arguments must be a JSON object")
    return value


def _cut(text: str) -> str:
    if len(text) <= _MAX_OUTPUT_CHARS:
        return text
    return text[:_MAX_OUTPUT_CHARS] + f"\n[cut off, {len(text) - _MAX_OUTPUT_CHARS} more characters]"


def lines_part(name: str, lines: list[str], start_line: int, line_count: int) -> str:
    """The asked lines of a text, as far as whole lines fit in one answer. The first line says which lines these are.

    Cutting it like other output would stop in the middle of a line, while the first line still names all asked lines. A model
    that goes on after them then misses a part without knowing it."""
    first = max(1, int(start_line))
    asked = lines[first - 1:first - 1 + max(1, min(int(line_count), _MAX_LINES))]
    if not asked:
        return f"[{name} has {len(lines)} lines]\n"

    def header(last: int) -> str:
        return f"[{name}, lines {first}-{last} of {len(lines)}]"

    def go_on(last: int) -> str:
        return f"[This answer is full and stops after line {last}. Go on with start_line={last + 1}.]"

    end = first + len(asked) - 1
    if len(header(end)) + 1 + len("\n".join(asked)) <= _MAX_OUTPUT_CHARS:
        return header(end) + "\n" + "\n".join(asked)
    room, size, fit = _MAX_OUTPUT_CHARS - len(header(end)) - len(go_on(end)) - 2, -1, 0
    for line in asked:
        size += len(line) + 1
        if size > room:
            break
        fit += 1
    if not fit:
        def too_long(count: int) -> str:
            return (f"[Line {first} is too long for one answer: this is only the first {count} of its {len(asked[0])} characters. "
                    f"The next line is start_line={first + 1}.]")

        shown = asked[0][:_MAX_OUTPUT_CHARS - len(header(first)) - len(too_long(len(asked[0]))) - 2]
        return header(first) + "\n" + shown + "\n" + too_long(len(shown))
    last = first + fit - 1
    return header(last) + "\n" + "\n".join(asked[:fit]) + "\n" + go_on(last)


def _is_blocked_name(relative: str) -> bool:
    parts = [part.casefold().rstrip(". ") for part in relative.replace("\\", "/").split("/")]
    if any(part == ".git" or part.startswith("git~") for part in parts):
        return True
    if any(part.startswith(".env") and part not in _ENV_EXAMPLES for part in parts):
        return True
    return _is_sensitive_path(os.sep + relative)


class FileTools:
    """File tools locked to one folder."""

    def __init__(self, root: str, git: Git, writable: bool, explain: Optional[Callable[[str, str, int], str]] = None) -> None:
        self.root = os.path.realpath(root)
        self._git = git
        self._explain = explain
        self._handlers: dict[str, Callable[..., str]] = {
            "list_files": self.list_files, "read_file": self.read_file, "search_files": self.search_files}
        if writable:
            self._handlers.update({
                "write_file": self.write_file, "edit_file": self.edit_file, "delete_file": self.delete_file})

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self._handlers)

    def call(self, name: str, arguments: dict) -> str:
        handler = self._handlers.get(name)
        if handler is None:
            raise ToolError(f"Tool {name} does not exist here")
        try:
            return _cut(handler(**arguments))
        except TypeError as exc:
            raise ToolError(f"Wrong arguments for {name}: {exc}") from exc
        except (ValueError, OSError) as exc:
            raise ToolError(str(exc)) from exc

    def _resolve(self, path: str, allow_root: bool = False) -> tuple[str, str]:
        if not isinstance(path, str):
            raise ToolError("path must be text")
        full = confine(self.root, path.strip() or ".", allow_root=allow_root)
        relative = os.path.relpath(full, self.root)
        if relative != "." and _is_blocked_name(relative):
            raise ToolError(f"{relative} is protected")
        return full, relative.replace(os.sep, "/")

    def list_files(self, path: str = "", recursive: bool = False) -> str:
        full, relative = self._resolve(path, allow_root=True)
        if not os.path.isdir(full):
            raise ToolError(f"{relative} is not a folder")
        if recursive:
            listing = self._git.out(
                self.root, "-c", "core.quotepath=false", "ls-files", "-co", "--exclude-standard", "--", relative)
            entries = sorted(name for name in listing.splitlines() if not _is_blocked_name(name))
        else:
            with os.scandir(full) as found:
                entries = sorted(
                    entry.name + ("/" if entry.is_dir(follow_symlinks=False) else "")
                    for entry in found if not _is_blocked_name(entry.name))
        extra = len(entries) - _MAX_ENTRIES
        lines = entries[:_MAX_ENTRIES] + ([f"[{extra} more]"] if extra > 0 else [])
        return "\n".join(lines) or "[empty]"

    def name_of(self, path: str) -> str:
        """The path of a file in the project, however the model wrote it."""
        return self._resolve(path)[1]

    def _read(self, full: str, relative: str) -> str:
        if not os.path.isfile(full):
            raise ToolError(f"{relative} does not exist")
        if os.path.getsize(full) > _MAX_READ_BYTES:
            raise ToolError(f"{relative} is too large to read")
        with open(full, "rb") as handle:
            raw = handle.read()
        if b"\0" in raw:
            raise ToolError(f"{relative} is not a text file")
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ToolError(f"{relative} is not UTF-8 text") from exc

    def read_file(self, path: str, start_line: int = 1, line_count: int = _MAX_LINES) -> str:
        full, relative = self._resolve(path)
        return lines_part(relative, self._read(full, relative).splitlines(), start_line, line_count)

    def search_files(self, text: str, path: str = "") -> str:
        if not isinstance(text, str) or not text.strip() or "\n" in text:
            raise ToolError("text must be one line")
        _, relative = self._resolve(path, allow_root=True)
        result = self._git.run(
            self.root, "-c", "core.quotepath=false", "grep", "-nIiF", "--untracked", "--no-color", "-e", text,
            "--", relative, ok_codes=(0, 1))
        hits = [line[:300] for line in result.stdout.splitlines() if not _is_blocked_name(line.split(":", 1)[0])]
        found = len(hits)
        if found > _MAX_HITS:
            per_file: dict[str, int] = {}
            kept = []
            for line in hits:
                name = line.split(":", 1)[0]
                per_file[name] = per_file.get(name, 0) + 1
                if per_file[name] <= _MAX_HITS_PER_FILE:
                    kept.append(line)
            hits = kept[:_MAX_HITS]
        listing = self._git.out(
            self.root, "-c", "core.quotepath=false", "ls-files", "-co", "--exclude-standard", "--", relative)
        names = sorted(name for name in listing.splitlines()
                       if text.strip().casefold() in name.casefold() and not _is_blocked_name(name))
        lines = [f"[file name] {name}" for name in names[:_MAX_NAMES]]
        if len(names) > _MAX_NAMES:
            lines.append(f"[{len(names) - _MAX_NAMES} more file names]")
        lines += hits
        if found > len(hits):
            lines.append(f"[{found - len(hits)} more lines, search in one folder to see them]")
        return "\n".join(lines) or "[nothing found]"

    def _write(self, full: str, content: str) -> None:
        if len(content) > _MAX_WRITE_CHARS:
            raise ToolError("The content is too long")
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)

    def _note(self, relative: str) -> str:
        return " Note: .gitignore excludes this file, so it will not be part of the result." \
            if self._git.is_ignored(self.root, relative) else ""

    def put(self, path: str, content: bytes) -> str:
        """Write a file that is not made by the model, such as a picture."""
        full, relative = self._resolve(path)
        if os.path.exists(full):
            raise ToolError(f"{relative} already exists")
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as handle:
            handle.write(content)
        return f"Copied to {relative}.{self._note(relative)}"

    def write_file(self, path: str, content: str) -> str:
        full, relative = self._resolve(path)
        if os.path.isdir(full):
            raise ToolError(f"{relative} is a folder")
        if not isinstance(content, str):
            raise ToolError("content must be text")
        self._write(full, content)
        return f"Wrote {relative}, {len(content.splitlines())} lines.{self._note(relative)}"

    def edit_file(self, path: str, old_text: str, new_text: str) -> str:
        full, relative = self._resolve(path)
        if not isinstance(old_text, str) or not isinstance(new_text, str) or not old_text:
            raise ToolError("old_text and new_text must be text, and old_text cannot be empty")
        content = self._read(full, relative)
        if "\r\n" in content and "\r\n" not in old_text:
            old_text, new_text = old_text.replace("\n", "\r\n"), new_text.replace("\r\n", "\n").replace("\n", "\r\n")
        found = content.count(old_text)
        if found != 1:
            help_text = self._explain(content, old_text, found) if self._explain else ""
            raise ToolError(f"old_text occurs {found} times in {relative}, it must be exactly once{help_text and '. ' + help_text}")
        self._write(full, content.replace(old_text, new_text))
        return f"Changed {relative}.{self._note(relative)}"

    def load_shown(self, name: str, content: str = "", path: str = "") -> tuple[str, str, bytes]:
        """Name, kind and bytes of a picture or page to show."""
        if not isinstance(name, str) or not isinstance(content, str) or not isinstance(path, str):
            raise ToolError("name, content and path must be text")
        name = os.path.basename(name.replace("\\", "/")).strip()[:80]
        extension = os.path.splitext(name)[1].lower()
        kind = SHOWN_KINDS.get(extension)
        if kind is None:
            raise ToolError(f"name must end in {', '.join(SHOWN_KINDS)}")
        if bool(content.strip()) == bool(path.strip()):
            raise ToolError("Give content or path, not both")
        if path.strip():
            full, relative = self._resolve(path)
            if os.path.splitext(relative)[1].lower() != extension:
                raise ToolError("name and path must have the same extension")
            if not os.path.isfile(full):
                raise ToolError(f"{relative} does not exist")
            if os.path.getsize(full) > _MAX_SHOWN_BYTES:
                raise ToolError(f"{relative} is too large to show")
            with open(full, "rb") as handle:
                return name, kind, handle.read()
        if extension not in (".svg", ".html"):
            raise ToolError("Only .svg and .html can be made from text")
        data = content.encode("utf-8")
        if len(data) > _MAX_SHOWN_BYTES:
            raise ToolError("The content is too long")
        return name, kind, data

    def load_picture(self, path: str) -> tuple[str, bytes]:
        """Name and bytes of a picture in the project that a model can look at."""
        full, relative = self._resolve(path)
        extension = os.path.splitext(relative)[1].lower()
        if extension in (".svg", ".html", ".htm"):
            raise ToolError(f"{relative} is text, not a picture. Read it with read_file, or make a screenshot of it and look at that.")
        if not any(extension in names for names in _SEEN_KINDS.values()):
            raise ToolError("Only .png and .jpg pictures can be looked at")
        if not os.path.isfile(full):
            raise ToolError(f"{relative} does not exist")
        with open(full, "rb") as handle:
            content = handle.read(_MAX_SEEN_BYTES + 1)
        if len(content) > _MAX_SEEN_BYTES:
            raise ToolError(f"{relative} is too large to look at, the most is {_MAX_SEEN_BYTES // 1_000_000} MB. Make a smaller picture.")
        if not any(content.startswith(start) for start in _SEEN_KINDS):
            raise ToolError(f"{relative} is not a .png or .jpg picture inside")
        _open_picture(relative, content)
        return relative, content

    def delete_file(self, path: str) -> str:
        full, relative = self._resolve(path)
        if not os.path.isfile(full):
            raise ToolError(f"{relative} is not a file")
        os.remove(full)
        return f"Deleted {relative}."
