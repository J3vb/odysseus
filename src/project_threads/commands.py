"""Commands of threads: which ones may run, which ones wait for the user, and running them.

The commands themselves run in a container of their own, see box_server.py.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import threading
import time
import uuid
from typing import Callable, Optional

from .box_server import KEY, MAX_SECONDS, SOCKET
from .git_ops import GitError
from .home import Home
from .pulls import Busy
from .store import WAITING, forms_of, redact
from .tools import ToolError

logger = logging.getLogger(__name__)

MAX_RULES = 100
MAX_COMMAND_CHARS = 8_000
_DEFAULT_MINUTES = 10
_HEAD_CHARS, _TAIL_CHARS = 3_000, 11_000
_MAX_FULL_CHARS = 1_000_000
_MAX_LOGS = 30
_MAX_READ_OUTPUT_CHARS = 14_000
_DEFAULT_LOG_LINES, _MAX_LOG_LINES = 120, 300
_CONNECT_S = 3
_NOT_THERE = (126, 127)  # what bash says when the program is missing or may not run
_LINE_LIMIT = 1024 * 1024
# With pipefail a line fails when any program in it does. This code means that the next program had read enough, such as head.
_READ_ENOUGH = 141
OFFLINE, AT_HOME, ONLINE = BOXES = ("offline", "home", "online")
# When the user gets a question, from strict to wide. The numbers are what projects.commands_ask holds: it began as
# a switch, so 1 still means asking, and a version of Odysseus from before "full" reads that as asking too.
ASK, APPROVE, FULL = MODES = ("ask", "approve", "full")
# Two more answers to a question about the home network and the keys: always for this thread, or for the whole project.
THREAD, PROJECT = "thread", "project"
MODE_NUMBERS = {ASK: 1, APPROVE: 0, FULL: 2}

# Looking around in its own copy is something a thread may always do.
LOOKING = frozenset({"cd", "ls", "cat", "head", "tail", "grep", "wc", "pwd", "echo", "true"})
# These do no more either, but they can still ask for a yes.
_ONLY_LOOKING = LOOKING | {"test", "[", "find", "diff", "cmp", "stat", "file", "sed", "awk", "sort", "egrep", "fgrep", "rg", "false"}
_BETWEEN = frozenset({"&&", "||", ";", "|"})
_RUNNERS = {"npm": 2, "pnpm": 2, "yarn": 2, "npx": 2, "git": 2, "cargo": 2, "go": 2, "make": 2, "dotnet": 2,
            "pytest": 1, "ruff": 1, "mypy": 1}
_NOT_INSTALLED = re.compile(r"(?:line \d+: |^)([\w.+-]+): command not found|python[\d.]*: No module named ([\w-]+)$", re.MULTILINE)
_COLORS = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_STOPPED = {
    "time": "It took longer than {minutes} minutes, so it was stopped.",
    "space": "It was stopped, because the disk is almost full.",
    "output": "It was stopped, because it printed too much.",
    "stopped": "It was stopped.",
}

RUN_COMMAND = {"type": "function", "function": {
    "name": "run_command",
    "description": "Run a command with bash in the top folder of your copy of the code, such as its tests. "
                   "It has no internet and no network. The user decides which commands may run, so some wait for a yes. "
                   "Everything it starts ends with the command. $TMPDIR is an empty folder with a short path, only for this "
                   "command. Programs cannot start in /tmp. With a | the command fails when any program in it fails, "
                   "so tests | tail tells the truth.",
    "parameters": {"type": "object", "required": ["command"], "properties": {
        "command": {"type": "string", "description": "The command, as simple as possible"},
        "internet": {"type": "boolean", "description": "Only for installing packages. The user mostly has to say yes first. "
                                    "It cannot reach the home network of the user."},
        "minutes": {"type": "integer",
                    "description": f"Time limit, at most {MAX_SECONDS // 60}. Normally {_DEFAULT_MINUTES}."}}}}}
_HOME = {"type": "boolean", "description": "Only when this command has to reach a device on the home network of the user, or needs one "
                                           "of their keys. The user mostly has to say yes first. After the first such command this "
                                           "thread has no internet any more, so install and look up what you need first."}
NO_INTERNET = ("This thread used the home network and the keys of the user, so it has no internet any more: a key could be "
               "sent away with it. Go on without, or tell the user what is missing. A new thread can get that first.")
READ_COMMAND_OUTPUT = {"type": "function", "function": {
    "name": "read_command_output",
    "description": "Read or search the full output of commands that ran in this thread, including middle lines that were left out or "
                   "older outputs that were shortened. Without arguments it lists the saved command logs of this thread.",
    "parameters": {"type": "object", "required": [], "properties": {
        "log": {"type": "integer", "description": "Command log number. Omit without search or start_line to list saved logs, "
                                                   "or omit with search or start_line to inspect the latest log."},
        "search": {"type": "string", "description": "Case-insensitive text to search for in the command output."},
        "start_line": {"type": "integer", "description": "First line to read, starting at 1."},
        "line_count": {"type": "integer",
                       "description": f"Number of lines to read, default {_DEFAULT_LOG_LINES}, at most {_MAX_LOG_LINES}."}}}}}


def with_home(schema: dict, is_open: bool) -> dict:
    """The tool with the choice for the home network, for a project where the user opened that."""
    if not is_open:
        return schema
    function = schema["function"]
    parameters = function["parameters"]
    return {**schema, "function": {**function, "parameters": {**parameters, "properties": {**parameters["properties"], "home": _HOME}}}}


class WaitForUser(Exception):
    """The thread stops here until the user answers."""


# The rules

def split_command(command: str) -> Optional[list[list[str]]]:
    """The programs that a line starts, or None when it does more than that."""
    if any(mark in command for mark in "`$\n\0"):
        return None
    lexer = shlex.shlex(re.sub(r"(?<=\s)2>&1(?=\s|$)", "", command), posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.commenters = True, ""
    parts: list[list[str]] = [[]]
    try:
        for word in lexer:
            if word in _BETWEEN:
                parts.append([])
            elif word and set(word) <= set("();<>|&"):
                return None
            else:
                parts[-1].append(word)
    except ValueError:
        return None
    if not parts[-1] and len(parts) > 1 and command.rstrip().endswith(";"):
        parts.pop()
    return parts if all(parts) else None


def _starts_with(words: list[str], rule: str) -> bool:
    wanted = rule.split()
    return words[:len(wanted)] == wanted


def _unknown(command: str, always: list[str]) -> Optional[list[list[str]]]:
    parts = split_command(command)
    return None if parts is None else [
        words for words in parts
        if words[0] not in LOOKING and not any(_starts_with(words, rule) for rule in always)]


def is_only_looking(command: str) -> bool:
    """If a command only looks at files, so it runs nothing of the project."""
    parts = split_command(command)
    return parts is not None and all(words[0] in _ONLY_LOOKING for words in parts)


def is_refused(command: str, never: list[str]) -> str:
    """The rule that forbids this command, or ''. Looks at the whole text, so also inside quotes."""
    words = " ".join(re.findall(r"[^\s;&|()<>\"'`]+", command))
    return next((rule for rule in never if f" {rule} " in f" {words} "), "")


def is_known(command: str, always: list[str]) -> bool:
    return _unknown(command, always) == []


def suggest(command: str, always: list[str]) -> list[str]:
    """What "Always allow" would add for this command."""
    rules = []
    for words in _unknown(command, always) or []:
        length = _RUNNERS.get(words[0], len(words))
        if words[0] in ("npm", "pnpm", "yarn") and words[1:2] == ["run"] or \
                words[0] in ("python", "python3") and words[1:2] == ["-m"]:
            length = 3
        if any(re.search(r"\s", word) or not word for word in words[:length]):
            return []
        rules.append(" ".join(words[:length]))
    return list(dict.fromkeys(rules))


def clean_rules(rules: list[str]) -> list[str]:
    """Rules as the user typed them. Raises ValueError with what is wrong."""
    result = []
    for rule in rules:
        rule = " ".join(str(rule).split())
        if not rule:
            continue
        if len(rule) > 200:
            raise ValueError("A command in the list can have 200 characters at most")
        parts = split_command(rule)
        if parts is None or len(parts) != 1 or parts[0] != rule.split():
            raise ValueError(f"Use one plain command, without quotes or signs such as | and &&: {rule}")
        result.append(rule)
    if len(result) > MAX_RULES:
        raise ValueError(f"A list can have {MAX_RULES} commands at most")
    return list(dict.fromkeys(result))


def rules_of(project: dict) -> tuple[list[str], list[str]]:
    return json.loads(project["commands_always"]), json.loads(project["commands_never"])


def mode_of(project: dict) -> str:
    return next((mode for mode, number in MODE_NUMBERS.items() if number == project["commands_ask"]), ASK)


def needs_yes(mode: str, box: str, known: bool, has_keys: bool, home_always: bool = False) -> bool:
    """If the user has to say yes first. Not a guess about the command, but about what its box can reach.
    home_always: the user marked the thread or the project, so the home network and the keys are no reason to ask any more."""
    if box == ONLINE:
        # A key can have come into the code another way, such as by a note, and this command could send it away.
        return mode != FULL or has_keys
    if box == AT_HOME and not home_always:
        # Every time, because no one can see in a command what its script does with a key.
        # A command from the list asks too: the thread writes the tests that such a command runs.
        return mode != FULL
    # Without a network, or at home where the user said always: only what this mode asks of any command.
    return mode == ASK and not known


def is_wider(project: dict, change: dict) -> bool:
    """If this change of on, mode, home, always or never lets commands do more. Then only the user can make it."""
    always, never = rules_of(project)
    return bool(
        (change.get("on") and not project["commands_on"])
        or (change.get("mode") is not None and MODES.index(change["mode"]) > MODES.index(mode_of(project)))
        or (change.get("home") and not project["commands_home"])
        or (change.get("home_always") and not project["commands_home_always"])
        or (change.get("always") is not None and set(clean_rules(change["always"])) - set(always))
        or (change.get("never") is not None and set(never) - set(clean_rules(change["never"]))))


# The output

class Output:
    """Keeps the start and the end of what a command prints, and a capped full copy for saved logs."""

    def __init__(self) -> None:
        self._head, self._tail, self._skipped = "", "", 0
        self._full: list[str] = []
        self._full_chars = 0

    def add(self, text: str) -> None:
        room = _HEAD_CHARS - len(self._head)
        self._head += text[:room]
        self._tail += text[room:] if room > 0 else text
        extra = len(self._tail) - _TAIL_CHARS
        if extra > 0:
            self._skipped += extra
            self._tail = self._tail[extra:]
        if self._full_chars < _MAX_FULL_CHARS:
            chunk = text[:_MAX_FULL_CHARS - self._full_chars]
            self._full.append(chunk)
            self._full_chars += len(chunk)

    @property
    def was_cut(self) -> bool:
        return self._skipped > 0

    @staticmethod
    def _clean(raw: str) -> str:
        text = _COLORS.sub("", raw).replace("\r\n", "\n")
        # A progress bar writes over its own line. Only the last version counts.
        return "\n".join(line.rstrip("\r").rpartition("\r")[2] for line in text.split("\n")).strip()

    def text(self) -> str:
        middle = f"\n[{self._skipped} characters left out]\n" if self._skipped else ""
        return self._clean(self._head + middle + self._tail)

    def full_text(self) -> str:
        return self._clean("".join(self._full))


# The connection with the containers

class Boxes:
    def __init__(self, folder: str) -> None:
        self._folder = os.path.join(folder, "run")
        for name in BOXES:
            os.makedirs(os.path.join(self._folder, name), mode=0o700, exist_ok=True)

    async def _open(self, box: str, request: dict):
        folder = os.path.join(self._folder, box)
        with open(os.path.join(folder, KEY), encoding="ascii") as handle:
            key = handle.read()
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(os.path.join(folder, SOCKET), limit=_LINE_LIMIT), _CONNECT_S)
        writer.write(json.dumps({"key": key, **request}).encode() + b"\n")
        await writer.drain()
        return reader, writer

    async def ready(self, box: str = OFFLINE) -> bool:
        try:
            reader, writer = await self._open(box, {})
            try:
                return bool(json.loads(await asyncio.wait_for(reader.readline(), _CONNECT_S)).get("ready"))
            finally:
                writer.close()
        except (OSError, ValueError, AttributeError, asyncio.TimeoutError):
            return False

    async def run(self, folder: str, command: str, box: str, seconds: int, on_text: Callable[[str], None],
                  keys: Optional[dict[str, str]] = None) -> tuple[Optional[int], str]:
        """Returns the exit code, and why the command was stopped if it was."""
        try:
            reader, writer = await self._open(
                box, {"folder": folder, "command": command, "seconds": seconds, "keys": keys or {}})
        except (OSError, AttributeError, asyncio.TimeoutError) as exc:
            raise ToolError("Commands cannot run on this computer right now. Go on without them and say so.") from exc

        async def follow() -> tuple[Optional[int], str]:
            while line := await reader.readline():
                message = json.loads(line)
                if "error" in message:
                    raise ToolError(f"The command could not run: {message['error']}")
                if "why" in message:
                    return message["code"], message["why"]
                on_text(message["out"])
            raise ToolError("The connection with the command was lost")

        try:
            return await follow()
        except asyncio.CancelledError:
            # Wait until the command is really gone, because its files are saved next.
            writer.write_eof()
            try:
                await asyncio.wait_for(asyncio.shield(follow()), 15)
            except (OSError, ToolError, asyncio.TimeoutError):
                pass
            raise
        except ToolError:
            raise
        except (OSError, ValueError) as exc:
            raise ToolError("The connection with the command was lost") from exc
        finally:
            writer.close()


# What a thread can do

class Commands:
    def __init__(self, runner) -> None:
        self._runner = runner
        self._store = runner.store
        self.boxes = Boxes(runner.store.folder)
        self.home = Home(runner.store)
        self._log_lock = threading.Lock()

    async def available(self, project: dict) -> bool:
        return bool(project["commands_on"]) and await self.boxes.ready()

    async def call(self, project: dict, chat: dict, call: dict, arguments: dict, again: bool = False) -> tuple[str, bool]:
        """Run the command of a tool call, or raise WaitForUser when the user has to say yes first.
        again: Odysseus runs this command again later by itself, as with a proof. A yes for one time is not enough then."""
        command, box, minutes = self._read(arguments)
        project = self._store.get_project(project["id"])
        # Read again, because the chat that the run holds is from its start: an answer that was used up would come back.
        chat = self._store.get_chat(chat["id"])
        if not project["commands_on"]:
            raise ToolError("The user switched commands off in this project")
        always, never = rules_of(project)
        rule = is_refused(command, never)
        if rule:
            raise ToolError(f"The user never allows {rule} in this project. Do not try it another way.")
        # A yes counts only for the command that the user saw.
        asked = self.asked(chat)
        is_this = (not asked.get("kind") and asked.get("call_id") == call["id"]
                   and (asked.get("command"), asked.get("box", ONLINE if asked.get("internet") else OFFLINE)) == (command, box))
        answer = asked.get("answer") if is_this else None
        if answer:
            # Used up before it runs, so a yes never counts twice.
            self._store.update_chat(chat["id"], asked="")
        if answer == "no":
            raise ToolError("The user does not want this command to run. Go on without it, or say why you need it.")
        # What the user closed in the meantime stays closed, also after a yes.
        if box == AT_HOME and not self.home.places(project):
            raise ToolError("The user did not open the home network for this project. Go on without it and say so.")
        if box == ONLINE and chat["home_since"]:
            raise ToolError(NO_INTERNET)
        if not answer and self._needs_yes(project, chat, command, box):
            self._ask(project, chat, call["id"], command, box, always, again)
            raise WaitForUser()
        if box == AT_HOME and not chat["home_since"]:
            # Before it runs: from here on this thread can know a key.
            self._store.update_chat(chat["id"], home_since=time.time())
            self._store.log(chat["project_id"], chat["id"], "command", text="Uses the home network and the keys from now on, and has no internet any more")
        return await self._run(chat, command, box, minutes)

    def _needs_yes(self, project: dict, chat: dict, command: str, box: str) -> bool:
        return needs_yes(mode_of(project), box, is_known(command, rules_of(project)[0]),
                         bool(self._store.project_keys(project["id"])), self._home_always(project, chat))

    @staticmethod
    def _home_always(project: dict, chat: dict) -> bool:
        """If the user marked this thread or its project for the home network and the keys."""
        return bool(chat["home_always"] or project["commands_home_always"])

    @staticmethod
    def _read(arguments: dict) -> tuple[str, str, int]:
        """The command, the box it asks for, and its minutes."""
        command, internet, home = arguments.get("command"), arguments.get("internet", False), arguments.get("home", False)
        minutes = arguments.get("minutes", _DEFAULT_MINUTES)
        if not isinstance(command, str) or not command.strip():
            raise ToolError("command is required")
        if len(command) > MAX_COMMAND_CHARS or "\0" in command:
            raise ToolError("The command is too long. Put it in a script file first.")
        if not isinstance(internet, bool) or not isinstance(home, bool):
            raise ToolError("internet and home must be true or false")
        if internet and home:
            raise ToolError("Use internet or home, not both. A command with internet cannot reach the home network of the user.")
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            raise ToolError("minutes must be a whole number")
        return command.strip(), ONLINE if internet else AT_HOME if home else OFFLINE, max(1, min(minutes, MAX_SECONDS // 60))

    async def run_at(self, project: dict, chat: dict, arguments: dict, place: str = "") -> tuple[str, Optional[bool]]:
        """Run a command again that was allowed before, also in another copy. Nothing when it could not run there.
        It never asks, so it never opens more than the thread may reach without a question: no internet, and the home network
        only where the thread was there before and the user marked it or its project, or chose full access."""
        command, box, minutes = self._read(arguments)
        project, chat = self._store.get_project(project["id"]), self._store.get_chat(chat["id"])
        rule = is_refused(command, rules_of(project)[1])
        if rule or not project["commands_on"]:
            raise ToolError(f"The user never allows {rule} in this project" if rule else "The user switched commands off in this project")
        lasts = mode_of(project) == FULL or self._home_always(project, chat)
        if box == ONLINE or box == AT_HOME and not (lasts and chat["home_since"] and self.home.places(project)):
            raise ToolError("This command cannot run again by itself, because it needs more than this thread may reach now")
        text, code = await self._run_in(chat, command, box, minutes, place)
        return text, None if code in (None, *_NOT_THERE) else code == 0

    async def _run(self, chat: dict, command: str, box: str, minutes: int) -> tuple[str, bool]:
        text, code = await self._run_in(chat, command, box, minutes)
        missing = list(dict.fromkeys(name for pair in _NOT_INSTALLED.findall(text) for name in pair if name))
        if missing:
            text += (f"\n[Odysseus: not installed here: {', '.join(missing[:5])}. Do without, or install it with internet=true, such as "
                     "with pip or npm. It then stays for this thread only. When a note of this project says that it is there, correct "
                     "that note with remember and replaces.]")
        return text, code == 0

    @staticmethod
    def _hide_keys(text: str, keys: dict[str, str]) -> str:
        for name, value in keys.items():
            for form in forms_of(value) or (value,):
                text = text.replace(form, f"[{name}]")
        return text

    def _logs_dir(self, chat_id: str) -> str:
        if not chat_id or "/" in chat_id or "\\" in chat_id or chat_id in (".", ".."):
            raise ToolError("Invalid thread id for command logs")
        return os.path.join(self._store.folder, "command_logs", chat_id)

    def _list_logs(self, chat_id: str) -> list[tuple[int, str]]:
        folder = self._logs_dir(chat_id)
        try:
            names = os.listdir(folder)
        except OSError:
            return []
        found = []
        for name in names:
            if name.endswith(".json") and name[:-5].isdigit():
                found.append((int(name[:-5]), os.path.join(folder, name)))
        return sorted(found)

    def _save_log(self, chat_id: str, command: str, state: str, seconds: int, cut: bool, full: str) -> tuple[int, int]:
        line_count = len(full.splitlines()) if full else 0
        with self._log_lock:
            folder = self._logs_dir(chat_id)
            os.makedirs(folder, mode=0o700, exist_ok=True)
            existing = self._list_logs(chat_id)
            log_id = (existing[-1][0] if existing else 0) + 1
            path = os.path.join(folder, f"{log_id}.json")
            temp = f"{path}.tmp"
            payload = json.dumps({
                "id": log_id, "command": command, "state": state, "seconds": seconds,
                "lines": line_count, "cut": cut, "text": full,
            }, ensure_ascii=False)
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(payload)
                os.replace(temp, path)
            except BaseException:
                try:
                    os.remove(temp)
                except OSError:
                    pass
                raise
            for _, old_path in existing[:max(0, len(existing) + 1 - _MAX_LOGS)]:
                try:
                    os.remove(old_path)
                except OSError:
                    pass
        return log_id, line_count

    def remove_logs(self, chat_id: str) -> None:
        """Delete saved command logs of a thread when it is removed or merged."""
        if not chat_id or "/" in chat_id or "\\" in chat_id or chat_id in (".", ".."):
            return
        shutil.rmtree(self._logs_dir(chat_id), ignore_errors=True)

    def read_output(self, chat: dict, arguments: dict) -> str:
        """List saved command logs or search/slice one command log of this thread."""
        log = arguments.get("log")
        search = arguments.get("search")
        start_line = arguments.get("start_line")
        line_count = arguments.get("line_count")
        if log is not None and (isinstance(log, bool) or not isinstance(log, int) or log < 1):
            raise ToolError("log must be a whole number of 1 or more")
        if search is not None and not isinstance(search, str):
            raise ToolError("search must be text")
        if start_line is not None and (isinstance(start_line, bool) or not isinstance(start_line, int) or start_line < 1):
            raise ToolError("start_line must be a whole number of 1 or more")
        if line_count is not None and (isinstance(line_count, bool) or not isinstance(line_count, int) or line_count < 1):
            raise ToolError("line_count must be a whole number of 1 or more")
        query = search if isinstance(search, str) and search else ""
        count = _DEFAULT_LOG_LINES if line_count is None else max(1, min(line_count, _MAX_LOG_LINES))
        logs = self._list_logs(chat["id"])
        if log is None and not query and start_line is None:
            if not logs:
                return "No command logs have been saved in this thread yet."
            rows = []
            for _, path in logs:
                try:
                    with open(path, encoding="utf-8") as handle:
                        entry = json.load(handle)
                except (OSError, ValueError):
                    continue
                cmd = " ".join(str(entry.get("command") or "").split())[:120]
                cut_note = ", truncated" if entry.get("cut") else ""
                rows.append(f"- log {entry['id']}: {cmd} [{entry['state']}, {entry['seconds']} s, {entry['lines']} lines{cut_note}]")
            return f"Saved command logs ({len(rows)}):\n" + "\n".join(rows) if rows else "No command logs have been saved in this thread yet."
        if not logs:
            if log is not None:
                raise ToolError(f"Command log {log} was not found. No command logs have been saved in this thread yet.")
            return "No command logs have been saved in this thread yet."
        if log is None:
            _, path = logs[-1]
        else:
            path = next((item_path for item_id, item_path in logs if item_id == log), "")
            if not path:
                available = ", ".join(str(item_id) for item_id, _ in logs)
                raise ToolError(f"Command log {log} was not found. Available logs: {available}")
        with open(path, encoding="utf-8") as handle:
            entry = json.load(handle)
        lines = str(entry.get("text") or "").splitlines()
        cmd = " ".join(str(entry.get("command") or "").split())[:120]
        header = f"[Command log {entry['id']}: {cmd} ({entry['state']}, {entry['seconds']} s, {entry['lines']} lines)]"
        if query:
            needle = query.lower()
            begin = (start_line - 1) if start_line else 0
            hits = [idx for idx in range(begin, len(lines)) if needle in lines[idx].lower()]
            if not hits:
                return f"{header}\nNo lines matched {query!r}."
            ranges: list[list[int]] = []
            for idx in hits:
                lo, hi = max(begin, idx - 2), min(len(lines), idx + 4)
                if ranges and lo <= ranges[-1][1]:
                    ranges[-1][1] = max(ranges[-1][1], hi)
                else:
                    ranges.append([lo, hi])
            out = [header]
            used = len(header)
            note = "\n[output cut off at 14000 characters; narrow your search or read with start_line]"
            budget = _MAX_READ_OUTPUT_CHARS - len(note)
            truncated = False
            for part_index, (lo, hi) in enumerate(ranges):
                if part_index > 0:
                    if used + 4 > budget:
                        truncated = True
                        break
                    out.append("---")
                    used += 4
                for idx in range(lo, hi):
                    row = f"{idx + 1}: {lines[idx]}"
                    if used + 1 + len(row) > budget:
                        if len(out) == 1:
                            room = max(0, budget - used - 1)
                            out.append(row[:room])
                        truncated = True
                        break
                    out.append(row)
                    used += 1 + len(row)
                if truncated:
                    break
            return "\n".join(out) + (note if truncated else "")
        first = start_line or 1
        if not lines or first > len(lines):
            return f"{header}\n[No lines from line {first}; output has {len(lines)} lines.]"
        selected = lines[first - 1:first - 1 + count]
        out = [header]
        used = len(header)
        last_shown = first - 1
        for offset, line in enumerate(selected):
            row = f"{first + offset}: {line}"
            next_line = first + offset + 1
            note = f"\n[output cut off at 14000 characters; continue with start_line={next_line}]"
            if used + 1 + len(row) + len(note) > _MAX_READ_OUTPUT_CHARS:
                if last_shown < first:
                    room = max(0, _MAX_READ_OUTPUT_CHARS - used - 1 - len(note))
                    out.append(row[:room])
                    last_shown = first + offset
                return "\n".join(out) + f"\n[output cut off at 14000 characters; continue with start_line={last_shown + 1}]"
            out.append(row)
            used += 1 + len(row)
            last_shown = first + offset
        return "\n".join(out)

    async def _run_in(self, chat: dict, command: str, box: str, minutes: int, place: str = "") -> tuple[str, Optional[int]]:
        """What it prints, and the exit code when it was not stopped."""
        live = self._runner.live[chat["id"]]
        live.update(activity=f"running {' '.join(command.split())[:80]}", since=time.time())
        if box == AT_HOME and not self._store.get_chat(chat["id"])["home_since"]:
            raise ToolError("This thread may not use the home network yet")
        # A key goes only to a command that cannot send it to the internet.
        keys = await asyncio.to_thread(self.home.read_keys, chat["project_id"]) if box == AT_HOME else {}
        output, started = Output(), time.monotonic()
        code, why = await self.boxes.run(
            place or f"{chat['project_id']}/{chat['id']}", command, box, minutes * 60, output.add, keys)
        seconds = round(time.monotonic() - started)
        if code == _READ_ENOUGH and is_only_looking(command):
            code = 0  # cat of a long file | head
        state = _STOPPED[why].format(minutes=minutes) if why else "passed" if code == 0 else \
            "ended early, because the next program after a | stopped reading. The result is not known" if code == _READ_ENOUGH else \
            f"failed, exit code {code}"
        text = self._hide_keys(output.text(), keys)
        result = f"[{state}, {seconds} s]\n{text or '[no output]'}"
        if not place:
            full = redact(self._hide_keys(output.full_text(), keys), self._store.known_secrets)
            safe_command = redact(self._hide_keys(command, keys), self._store.known_secrets)
            log_id, line_count = self._save_log(chat["id"], safe_command, state, seconds, output.was_cut, full)
            if output._skipped > 0:
                result += (f"\n[Odysseus: full output ({line_count} lines) saved as command log {log_id}. "
                           f"Use read_command_output with log={log_id} to search or read lines that were left out.]")
        return result, None if why else code

    # Waiting for the user

    @staticmethod
    def asked(chat: dict) -> dict:
        return json.loads(chat["asked"]) if chat["asked"] else {}

    def _ask(self, project: dict, chat: dict, call_id: str, command: str, box: str, always: list[str], again: bool = False) -> None:
        at_home = box == AT_HOME
        # A question about the home network and the keys themselves, not about this one command.
        access = at_home and not self._home_always(project, chat)
        self._store.update_chat(chat["id"], asked=json.dumps({
            "id": uuid.uuid4().hex, "call_id": call_id, "command": command, "box": box, "internet": box == ONLINE,
            "home": self.home.places(project) if at_home else [], "access": access, "once": not (access and again),
            "keys": list(self._store.project_keys(project["id"])) if at_home else [],
            "always": [] if box == ONLINE or access else suggest(command, always), "since": time.time()}))
        self._store.log(chat["project_id"], chat["id"], "command", text=f"Asks the user: {command}", internet=box == ONLINE,
                        home=at_home)

    def answer(self, project: dict, chat_id: str, question: str, answer: str) -> None:
        """The user pressed a button. The thread goes on where it stopped."""
        chat = self._store.get_chat(chat_id)
        asked = self.asked(chat)
        if chat["status"] != WAITING or asked.get("kind") or asked["id"] != question or asked.get("answer"):
            raise GitError("This question is already answered")
        if self._runner.is_working(chat_id):
            raise Busy("This thread is still busy. Try again.")
        if answer == "always":
            if not asked["always"]:
                raise GitError("This command can only be allowed once")
            always, _ = rules_of(self._store.get_project(project["id"]))
            self._store.update_project(
                project["id"], commands_always=json.dumps(clean_rules([*always, *asked["always"]])))
        elif answer in (THREAD, PROJECT):
            if not asked.get("access"):
                raise GitError("This question is about one command")
            self._home_is_open(project["id"])
            if answer == THREAD:
                self._store.mark_chat(chat_id, home_always=1)
            else:
                self._store.update_project(project["id"], commands_home_always=1)
        elif answer == "once" and not asked.get("once", True):
            raise GitError("Odysseus runs this command again later by itself, so it needs the home network for the whole thread")
        self._go_on(project["id"], chat, asked, answer)
        if answer == PROJECT:
            # Other threads of this project that wait with the same question go on too.
            self.ask_again(project["id"])

    def _go_on(self, project_id: str, chat: dict, asked: dict, answer: str) -> None:
        self._store.update_chat(chat["id"], asked=json.dumps({**asked, "answer": answer}))
        self._store.log(project_id, chat["id"], "command", text=f"The user said {answer}: {asked['command']}")
        self._runner.resume(chat)

    def _home_is_open(self, project_id: str) -> None:
        """Always is only for a project with the home network open. Closing it takes every always back, see close_home."""
        if not self._store.get_project(project_id)["commands_home"]:
            raise GitError("The home network is closed for this project. Open it first, in the settings of the project.")

    def set_home_always(self, chat_id: str, always: bool) -> None:
        """The user marks a thread, or takes that back."""
        project_id = self._store.get_chat(chat_id)["project_id"]
        if always:
            self._home_is_open(project_id)
        self._store.mark_chat(chat_id, home_always=int(always))
        if always:
            self.ask_again(project_id)

    def close_home(self, project_id: str) -> None:
        """The user closed the home network for this project. That takes back every "always" in it."""
        self._store.update_project(project_id, commands_home_always=0)
        for chat in self._store.list_chats(project_id):
            if chat["home_always"]:
                self._store.mark_chat(chat["id"], home_always=0)

    def ask_again(self, project_id: str) -> None:
        """The user changed the rules. A question that is not needed any more is answered by that."""
        project = self._store.get_project(project_id)
        never = rules_of(project)[1]
        for chat in self._store.list_chats(project_id):
            asked = self.asked(chat)
            if chat["status"] != WAITING or asked.get("kind") or asked.get("answer") or self._runner.is_working(chat["id"]):
                continue
            box = asked.get("box", ONLINE if asked["internet"] else OFFLINE)
            if not is_refused(asked["command"], never) and not self._needs_yes(project, chat, asked["command"], box):
                self._go_on(project_id, chat, asked, "once")

    def open_calls(self, chat: dict) -> list[dict]:
        """The calls of the last model answer that have no result yet, when the user just answered."""
        if not self.asked(chat).get("answer"):
            return []
        done: set[str] = set()
        for message in reversed(self._store.list_messages(chat["id"])):
            if message["role"] == "tool":
                done.add(message["meta"].get("call_id"))
            elif message["meta"].get("tool_calls"):
                return [call for call in message["meta"]["tool_calls"] if call["id"] not in done]
        return []

    def withdraw(self, chat: dict, why: str) -> None:
        """The question is off the table, because the user wrote something or stopped the thread."""
        asked = self.asked(chat)
        if asked and not asked.get("answer"):
            self._store.add_message(chat["id"], "tool", f"[not run. {why}]", {
                "call_id": asked["call_id"], "name": asked.get("name", "run_command"), "ok": False})
            self._store.log(chat["project_id"], chat["id"], "command", text=f"Not run: {asked['command'] or asked['name']}")
        if asked:
            self._store.update_chat(chat["id"], asked="")
