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
import time
import uuid
from typing import Callable, Optional

from .box_server import KEY, MAX_SECONDS, SOCKET
from .git_ops import GitError
from .home import Home
from .pulls import Busy
from .store import WAITING
from .tools import ToolError

logger = logging.getLogger(__name__)

MAX_RULES = 100
MAX_COMMAND_CHARS = 8_000
_DEFAULT_MINUTES = 10
_HEAD_CHARS, _TAIL_CHARS = 3_000, 11_000
_CONNECT_S = 3
_NOT_THERE = (126, 127)  # what bash says when the program is missing or may not run
_LINE_LIMIT = 1024 * 1024
# With pipefail a line fails when any program in it does. This code means that the next program had read enough, such as head.
_READ_ENOUGH = 141
OFFLINE, AT_HOME, ONLINE = BOXES = ("offline", "home", "online")
# When the user gets a question, from strict to wide. The numbers are what projects.commands_ask holds: it began as
# a switch, so 1 still means asking, and a version of Odysseus from before "full" reads that as asking too.
ASK, APPROVE, FULL = MODES = ("ask", "approve", "full")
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
                   "It has no internet. The user decides which commands may run, so some wait for a yes. "
                   "Everything it starts ends with the command. $TMPDIR is an empty folder with a short path, only for this "
                   "command. Programs cannot start in /tmp. With a | the command fails when any program in it fails, "
                   "so tests | tail tells the truth.",
    "parameters": {"type": "object", "required": ["command"], "properties": {
        "command": {"type": "string", "description": "The command, as simple as possible"},
        "internet": {"type": "boolean", "description": "Only for installing packages, or to reach a device on the home network of the user "
                                    "that you cannot reach without it. The user mostly has to say yes first."},
        "minutes": {"type": "integer",
                    "description": f"Time limit, at most {MAX_SECONDS // 60}. Normally {_DEFAULT_MINUTES}."}}}}}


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


def needs_yes(mode: str, box: str, known: bool, has_keys: bool) -> bool:
    """If the user has to say yes first. Not a guess about the command, but about what its box can reach."""
    if box == ONLINE:
        # An earlier command at home can have put a key in a file, and this one could send that away.
        return mode != FULL or has_keys
    if known:
        return False
    return mode == ASK or (box == AT_HOME and mode != FULL)


def is_wider(project: dict, change: dict) -> bool:
    """If this change of on, mode, home, always or never lets commands do more. Then only the user can make it."""
    always, never = rules_of(project)
    return bool(
        (change.get("on") and not project["commands_on"])
        or (change.get("mode") is not None and MODES.index(change["mode"]) > MODES.index(mode_of(project)))
        or (change.get("home") and not project["commands_home"])
        or (change.get("always") is not None and set(clean_rules(change["always"])) - set(always))
        or (change.get("never") is not None and set(never) - set(clean_rules(change["never"]))))


# The output

class Output:
    """Keeps the start and the end of what a command prints."""

    def __init__(self) -> None:
        self._head, self._tail, self._skipped = "", "", 0

    def add(self, text: str) -> None:
        room = _HEAD_CHARS - len(self._head)
        self._head += text[:room]
        self._tail += text[room:] if room > 0 else text
        extra = len(self._tail) - _TAIL_CHARS
        if extra > 0:
            self._skipped += extra
            self._tail = self._tail[extra:]

    def text(self) -> str:
        middle = f"\n[{self._skipped} characters left out]\n" if self._skipped else ""
        text = _COLORS.sub("", self._head + middle + self._tail).replace("\r\n", "\n")
        # A progress bar writes over its own line. Only the last version counts.
        return "\n".join(line.rstrip("\r").rpartition("\r")[2] for line in text.split("\n")).strip()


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

    async def available(self, project: dict) -> bool:
        return bool(project["commands_on"]) and await self.boxes.ready()

    async def call(self, project: dict, chat: dict, call: dict, arguments: dict) -> tuple[str, bool]:
        """Run the command of a tool call, or raise WaitForUser when the user has to say yes first."""
        command, internet, minutes = self._read(arguments)
        project = self._store.get_project(project["id"])
        if not project["commands_on"]:
            raise ToolError("The user switched commands off in this project")
        always, never = rules_of(project)
        rule = is_refused(command, never)
        if rule:
            raise ToolError(f"The user never allows {rule} in this project. Do not try it another way.")
        # Read again, because the chat that the run holds is from its start: an answer that was used up would come back.
        # And a yes counts only for the command that the user saw.
        asked = self.asked(self._store.get_chat(chat["id"]))
        is_this = (not asked.get("kind") and asked.get("call_id") == call["id"]
                   and (asked.get("command"), bool(asked.get("internet"))) == (command, internet))
        answer = asked.get("answer") if is_this else None
        if answer:
            # Used up before it runs, so a yes never counts twice.
            self._store.update_chat(chat["id"], asked="")
        if answer == "no":
            raise ToolError("The user does not want this command to run. Go on without it, or say why you need it.")
        if not answer and self._needs_yes(project, command, internet):
            self._ask(project, chat, call["id"], command, internet, always)
            raise WaitForUser()
        box = self._box(project, internet)
        return await self._run(chat, command, box, minutes)

    def _box(self, project: dict, internet: bool) -> str:
        return ONLINE if internet else AT_HOME if self.home.places(project) else OFFLINE

    def _needs_yes(self, project: dict, command: str, internet: bool) -> bool:
        return needs_yes(mode_of(project), self._box(project, internet), is_known(command, rules_of(project)[0]),
                         bool(self._store.project_keys(project["id"])))

    @staticmethod
    def _read(arguments: dict) -> tuple[str, bool, int]:
        command, internet = arguments.get("command"), arguments.get("internet", False)
        minutes = arguments.get("minutes", _DEFAULT_MINUTES)
        if not isinstance(command, str) or not command.strip():
            raise ToolError("command is required")
        if len(command) > MAX_COMMAND_CHARS or "\0" in command:
            raise ToolError("The command is too long. Put it in a script file first.")
        if not isinstance(internet, bool):
            raise ToolError("internet must be true or false")
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            raise ToolError("minutes must be a whole number")
        return command.strip(), internet, max(1, min(minutes, MAX_SECONDS // 60))

    async def run_at(self, project: dict, chat: dict, arguments: dict, place: str = "") -> tuple[str, Optional[bool]]:
        """Run a command again that was allowed before, also in another copy. Nothing when it could not run there."""
        command, _, minutes = self._read(arguments)
        project = self._store.get_project(project["id"])
        rule = is_refused(command, rules_of(project)[1])
        if rule or not project["commands_on"]:
            raise ToolError(f"The user never allows {rule} in this project" if rule else "The user switched commands off in this project")
        text, code = await self._run_in(chat, command, self._box(project, False), minutes, place)
        return text, None if code in (None, *_NOT_THERE) else code == 0

    async def _run(self, chat: dict, command: str, box: str, minutes: int) -> tuple[str, bool]:
        text, code = await self._run_in(chat, command, box, minutes)
        missing = list(dict.fromkeys(name for pair in _NOT_INSTALLED.findall(text) for name in pair if name))
        if missing:
            text += (f"\n[Odysseus: not installed here: {', '.join(missing[:5])}. Do without, or install it with internet=true, such as "
                     "with pip or npm. It then stays for this thread only. When a note of this project says that it is there, correct "
                     "that note with remember and replaces.]")
        return text, code == 0

    async def _run_in(self, chat: dict, command: str, box: str, minutes: int, place: str = "") -> tuple[str, Optional[int]]:
        """What it prints, and the exit code when it was not stopped."""
        live = self._runner.live[chat["id"]]
        live.update(activity=f"running {' '.join(command.split())[:80]}", since=time.time())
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
        text = output.text()
        for name, value in keys.items():
            text = text.replace(value, f"[{name}]")
        return f"[{state}, {seconds} s]\n{text or '[no output]'}", None if why else code

    # Waiting for the user

    @staticmethod
    def asked(chat: dict) -> dict:
        return json.loads(chat["asked"]) if chat["asked"] else {}

    def _ask(self, project: dict, chat: dict, call_id: str, command: str, internet: bool, always: list[str]) -> None:
        self._store.update_chat(chat["id"], asked=json.dumps({
            "id": uuid.uuid4().hex, "call_id": call_id, "command": command, "internet": internet,
            "home": [] if internet else self.home.places(project),
            "always": [] if internet else suggest(command, always), "since": time.time()}))
        self._store.log(chat["project_id"], chat["id"], "command", text=f"Asks the user: {command}", internet=internet)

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
        self._store.update_chat(chat_id, asked=json.dumps({**asked, "answer": answer}))
        self._store.log(project["id"], chat_id, "command", text=f"The user said {answer}: {asked['command']}")
        self._runner.resume(chat)

    def ask_again(self, project_id: str) -> None:
        """The user changed the rules. A question that is not needed any more is answered by that."""
        project = self._store.get_project(project_id)
        never = rules_of(project)[1]
        for chat in self._store.list_chats(project_id):
            asked = self.asked(chat)
            if chat["status"] != WAITING or asked.get("kind") or asked.get("answer") or self._runner.is_working(chat["id"]):
                continue
            if not is_refused(asked["command"], never) and not self._needs_yes(project, asked["command"], asked["internet"]):
                self.answer(project, chat["id"], asked["id"], "once")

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
