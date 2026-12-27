"""Runs the main chat and the threads of a project in the background."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import shutil
import time
import uuid
from typing import AsyncIterator, Callable, Iterable, Iterator, Optional

from src import model_effort

from . import (basis, code_folders, code_rules, context, done_check, edit_help, gallery, git_view, library, memory, models,
               recap, text_tools, threads_view, timing)
from .alerts import ALERT_TOOLS, Alerts
from .brain import PROMPT as BRAIN_PROMPT, SCHEMAS as BRAIN_TOOLS, ProjectBrain
from .commands import NO_INTERNET, READ_COMMAND_OUTPUT, RUN_COMMAND, Commands, WaitForUser, with_home
from .connections import KIND as CONNECTION, PREFIX as CONNECTION_TOOL, Connections
from .dashboard import TOOLS as DASHBOARD_TOOLS, Dashboard, PROMPT as DASHBOARD_PROMPT
from .diagnostics import DIAGNOSTIC_TOOLS, Diagnostics
from .done_check import FROM as CHECK, PROVE_POINT, TOOL as PROVE_TOOL, DoneCheck
from .eyes import Eyes
from .git_ops import Git, GitError, remove_folder
from .github import Github
from .github_login import GithubLogin
from .page_check import PageCheck
from .pictures import Pictures
from .project_messages import KIND as PROJECT, SCHEMA as MESSAGE_PROJECT, TOOL as MESSAGE_TOOL, ProjectMessages, is_from_project
from .pulls import Busy, PullRequests
from .models import free_stream
from .news import FROM as NEWS, ThreadNews
from .own_settings import KIND as SETTING, SCHEMAS as SETTING_TOOLS, OwnSettings, prompt as settings_prompt
from .schedules import Schedules
from .store import ACTIVE_STATUSES, ASKING, OPEN_STATUSES, WAITING, Store, hide_keys
from .threads_view import plan_of
from .tools import (ASK_TOOLS, READ_TOOLS, SHOW_TOOLS, STEP_TOOLS, WRITE_TOOLS, FileTools, ToolError, _cut,
                    clean_question, clean_steps, clean_suggestions, main_tools, parse_arguments, suggestions_text)
from .web import WEB_TOOLS, WebTools

logger = logging.getLogger(__name__)

THREADS_AT_ONCE = 2
MAX_WAITING_THREADS = 10
MAX_INBOX = 10
MIN_FREE_BYTES = 5 * 1024**3
MAX_ROUNDS = {"main": 20, "thread": 80}
MAX_OVERVIEW_CHARS = 12_000
_SAME_CALL_LIMIT = 4
# The same text before each tool call, while no file changes. First the model hears it, then the thread stops.
_SAME_TEXT_CHARS, _SAME_TEXT_NOTE, _SAME_TEXT_LIMIT = 40, 3, 10
_LOOP_NOTE = ("[Note from Odysseus: your previous answer was stopped because it repeated the same text. Go on with the "
              "task from where you were. Do not repeat text, and call a tool as soon as you need one.]")
_STUCK_NOTE = ("[Note from Odysseus: you wrote the same text {count} times now, and no file changed in between. Do not write it again. When "
               "you are stuck, do not search for the same thing once more but take another way. When something from the task is not in "
               "this code, tell the user with ask_user.]")
_RESTART_NOTE = ("[Note from Odysseus: Odysseus restarted while you worked on this. Your files are kept, but a command or tool that was "
                 "busy did not finish. Look at what is already done, then go on with the task.]")
MAX_RESTARTS = 3
# How long a thread or a scheduled task waits for a model server that is away, for example because the laptop starts up.
MODEL_WAIT_S = 30 * 60
MODEL_RETRY_S = (5, 10, 20, 30, 60)
# How long one step of a thread lets an answer on the dashboard go first, when both use the same model server.
GIVE_WAY_S = 120
_CUT_OFF = ("Network error", "Upstream protocol error")
_ROUNDS_WITHOUT_PLAN = 3
_ROUNDS_WITH_OLD_PLAN = 6
_BLIND_SECONDS = 120
_NO_PICTURES = re.compile(r"mmproj|image input|image_url|multimodal|(support|accept|process)\w* (image|vision)", re.IGNORECASE)
_LOG_CHARS = 2_000
_SUMMARY_CHARS = 240
_UNKNOWN_CONTEXT = 16_000
# Every step sends the whole chat again. That uses up a subscription or costs money, so a cloud model gets no more than this.
_CLOUD_CONTEXT = 128_000
CLOUD_ANSWER_TOKENS = 16_000  # the thoughts of the model count too
_DEEP_ANSWER_TOKENS = 32_000  # with a high effort
PULL_STATES = {
    "testing": "its tests run on GitHub", "green": "tests are green, the user can merge it",
    "landing": "tests are green, it merges by itself", "red": "tests are red, the thread is repairing it",
    "failed": "the tests stay red, the user has to look", "held": "waits for the user",
    "conflict": "in conflict with newer code, the user has to choose", "blocked": "could not be sent",
    "merged": "merged", "closed": "closed",
}


PNG, JPEG = b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"


ARCHIVED = "This project is archived. Unarchive it to go on."


class RunFailed(RuntimeError):
    pass


class ModelLooped(RunFailed):
    """llm_core stopped the model because it wrote the same text over and over."""


class ModelAway(RunFailed):
    """The model server is off, starting, or went away during an answer."""


def _plan_note(messages: list[dict]) -> str:
    """Local models forget their list of steps, so remind them of it now and then."""
    asked = max((index for index, message in enumerate(messages)
                 if message["role"] == "user" and not message["meta"].get("during")), default=0)
    turn = messages[asked:]
    rounds = 0
    for message in reversed(turn):
        if message["meta"].get("steps"):
            break
        rounds += bool(message["meta"].get("tool_calls"))
    plan = plan_of(turn)
    if not rounds or rounds % (_ROUNDS_WITH_OLD_PLAN if plan else _ROUNDS_WITHOUT_PLAN):
        return ""
    if not plan:
        return ("[Note from Odysseus: the user cannot follow your work yet. Send your steps with update_steps, "
                "then go on with the task.]")
    now = "\n".join(f"- {step['text']}: {step['status']}" for step in plan)
    return (f"[Note from Odysseus: the user still sees this list:\n{now}\n"
            "Send it again with update_steps if it is out of date, then go on with the task.]")


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "thread"


def _short(value: str) -> str:
    return value if len(value) <= _LOG_CHARS else value[:_LOG_CHARS] + " [cut off]"


async def _events(stream: AsyncIterator[str]) -> AsyncIterator[dict]:
    """Read the event text of llm_core. An error event raises RunFailed.

    The stream is closed at once, because it keeps the model server for itself until then. A new try would wait for it forever."""
    async with contextlib.aclosing(stream):
        async for chunk in stream:
            is_error = chunk.startswith("event: error")
            for line in chunk.splitlines():
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if not body or body == "[DONE]":
                    continue
                try:
                    data = json.loads(body)
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue
                if is_error or "error" in data:
                    error = str(data.get("error") or data.get("text") or "The model server gave an error")
                    away = data.get("status") in (503, 529) or error in _CUT_OFF
                    raise (ModelLooped if "started repeating tokens" in error else ModelAway if away else RunFailed)(error)
                yield data


def quick(target: models.ModelTarget) -> str:
    """For small questions: a local model does not think, a cloud model does what it does by itself."""
    return "off" if target.is_local else "on"


def thinking_of(project: dict, chat: dict) -> str:
    """The effort: on is what the model does by itself. A thread without its own follows the project."""
    return chat["thinking"] or project["thread_thinking"] if chat["kind"] == "thread" else project["main_thinking"]


def ask_model(stream: Callable, target: models.ModelTarget, messages: list[dict], tools: list[dict], session_id: str,
              thinking: str, own_thoughts: bool = False, **more) -> AsyncIterator[dict]:
    """The events of one answer, the same for every kind of model."""
    if not target.is_local:
        more.pop("on_prompt_progress", None)
    code = text_tools.code_of(session_id)
    messages = text_tools.to_text(messages, tools, code) if target.text_tools else models.for_target(target, messages, own_thoughts)
    level = model_effort.pick(target.url, target.model, thinking)
    if level not in (None, "on", "off"):
        more["reasoning_effort"] = level
    # Without a level that it knows, a cloud model does what it does by itself, and a local one thinks unless that is off.
    mode = ("off" if thinking == "off" else "on") if target.is_local else level if level == "off" else None
    events = _events(stream(target.url, target.model, messages, headers=target.headers, tools=[] if target.text_tools else tools,
                            session_id=session_id, thinking_mode=mode, **more))
    return text_tools.read(events, code) if target.text_tools else events


class Runner:
    def __init__(self, store: Store, git: Git, resolve_model: Callable = models.resolve,
                 stream: Optional[Callable] = None, context_window: Optional[Callable] = None,
                 connect: Callable[..., Github] = Github, free_space: Optional[Callable[[], int]] = None,
                 find_checker: Callable[[str], tuple[str, str]] = lambda owner: ("", "")) -> None:
        self.store = store
        self.git = git
        self.find_checker = find_checker
        self._resolve_model = resolve_model
        self._stream = stream
        self._context_window = context_window
        self._free_space = free_space or (lambda: shutil.disk_usage(store.folder).free)
        self._tasks: dict[str, asyncio.Task] = {}
        self._tidying: dict[str, asyncio.Task] = {}
        self._prompts: dict[str, tuple[str, str]] = {}
        self._changed_own_prompt: set[str] = set()
        self._slots: dict[str, asyncio.Semaphore] = {}
        self._merge_locks: dict[str, asyncio.Lock] = {}
        self._blind: dict[tuple[str, str], float] = {}
        self._interrupted: list[str] = []
        self.live: dict[str, dict] = {}
        self._closing = False
        self.pulls = PullRequests(self, connect)
        self.github_login = GithubLogin(store, connect)
        self.commands = Commands(self)
        self.pictures = Pictures(self)
        self.eyes = Eyes(self)
        self.page_check = PageCheck(self)
        self.connections = Connections(self)
        self.messages = ProjectMessages(self)
        self.schedules = Schedules(self)
        self.settings = OwnSettings(self)
        self.news = ThreadNews(self)
        self.dashboard = Dashboard(self)
        self.brain = ProjectBrain(self)
        self.done_check = DoneCheck(self)
        self.diagnostics = Diagnostics(self)
        self.alerts = Alerts(self)

    def lock(self, project: dict) -> asyncio.Lock:
        """One change at a time to a code folder and its pull requests."""
        return self._merge_locks.setdefault(project["repo_path"], asyncio.Lock())

    async def remove_clone(self, chat: dict) -> None:
        clone = self.clone_path(chat)
        for folder in (os.path.dirname(clone), self.git.git_folder(clone)):
            await asyncio.to_thread(remove_folder, folder)

    def recover(self) -> None:
        self.done_check.clean_up()
        for chat in self.store.mark_interrupted_chats(MAX_RESTARTS):
            self.store.log(chat["project_id"], chat["id"], "restart" if chat["goes_on"] else "stopped",
                           ok=chat["goes_on"], reason="server restart")
            if chat["goes_on"]:
                self._interrupted.append(chat["id"])
            elif chat["kind"] == "thread":
                self.report(chat, "stopped", "Odysseus restarted while this thread was busy.")
            else:
                self.messages.give(chat["id"], "No answer: Odysseus restarted while the chat was busy.", start=False)
            self._empty_inbox(chat["id"], only_own=True)

    def go_on(self) -> None:
        """Start the threads again that were busy when Odysseus went down."""
        while self._interrupted and not self._closing:
            chat = self.store.get_chat(self._interrupted.pop(0))
            if chat and chat["status"] == "queued" and not self.is_working(chat["id"]):
                if self.store.get_project(chat["project_id"])["archived_at"]:
                    self._finish(chat, "stopped", "Stopped. The work so far is kept.")
                else:
                    self.git.unlock(self.clone_path(chat))
                    self._launch(chat, again=True)

    def clone_path(self, chat: dict) -> str:
        return os.path.join(self.store.folder, "threads", chat["project_id"], chat["id"], "repo")

    def check_space(self) -> None:
        free = self._free_space()
        if free < MIN_FREE_BYTES:
            raise ToolError(f"The disk is almost full: {free / 1024**3:.1f} GB free. "
                            f"A new copy of the code needs at least {MIN_FREE_BYTES // 1024**3} GB free.")

    # Starting and stopping

    def _check_archive(self, project_id: str) -> None:
        if self.store.get_project(project_id)["archived_at"]:
            raise Busy(ARCHIVED)

    def send(self, chat_id: str, text: str, meta: Optional[dict] = None,
             pictures: Iterable[tuple[str, bytes]] = ()) -> dict:
        chat = self.store.get_chat(chat_id)
        if chat["status"] in ACTIVE_STATUSES or self.is_working(chat_id):
            raise Busy("This chat is still working. Wait until it is done, or stop it first.")
        self._check_archive(chat["project_id"])
        self.commands.withdraw(chat, "The user sent a message instead.")
        message = self._add_message(chat, text, self._with_pictures(chat, meta, pictures))
        self._launch(chat)
        return message

    def tell(self, chat_id: str, text: str, meta: Optional[dict] = None,
             pictures: Iterable[tuple[str, bytes]] = ()) -> Optional[dict]:
        """Like send, but a chat that is working gets the message at its next step. Then the result is nothing."""
        if not self.is_working(chat_id):
            return self.send(chat_id, text, meta, pictures)
        chat = self.store.get_chat(chat_id)
        inbox = json.loads(chat["inbox"])
        if len(inbox) >= MAX_INBOX:
            raise Busy(f"There are already {MAX_INBOX} messages waiting for this chat. Wait until it has read them.")
        inbox.append({"text": text, "meta": self._with_pictures(chat, meta, pictures)})
        self.store.update_chat(chat_id, inbox=json.dumps(inbox))
        return None

    def _with_pictures(self, chat: dict, meta: Optional[dict], pictures: Iterable[tuple[str, bytes]]) -> dict:
        kept = [self.store.add_sent_picture(chat["project_id"], chat["id"], *picture) for picture in pictures]
        return {**(meta or {}), **({"pictures": kept} if kept else {})}

    def _add_message(self, chat: dict, text: str, meta: dict) -> dict:
        project = self.store.get_project(chat["project_id"])
        threads = "" if chat["kind"] != "main" else \
            self.dashboard.in_message(project["owner"]) if project["is_dashboard"] else threads_view.in_message(self, project["id"])
        pages = self.brain.hint(project, chat, text, meta)
        message = self.store.add_message(chat["id"], "user", text, {
            **meta, **({"threads": threads} if threads else {}), **({"brain_hint": pages} if pages else {})})
        if chat["restarts"]:
            self.store.update_chat(chat["id"], restarts=0)
        if meta.get("from") != "github" and chat["pr_number"]:
            self.store.update_chat(chat["id"], pr_tries=0, pr_approved=0)
        self.messages.received(chat["id"], meta)
        self.store.log(chat["project_id"], chat["id"], "message", text=_short(text))
        return message

    def _empty_inbox(self, chat_id: str, during: bool = False, only_own: bool = False) -> bool:
        """Move the messages that came while the chat was working into the conversation.

        A message from another project gets a turn of its own, else its answer would mix with what the user asked."""
        chat = self.store.get_chat(chat_id)
        inbox = json.loads(chat["inbox"])
        own = [item for item in inbox if not is_from_project(item["meta"])]
        others = [item for item in inbox if is_from_project(item["meta"])]
        taken, left = (own, others) if own or during or only_own else (others[:1], others[1:])
        if not taken:
            return False
        for item in taken:
            self._add_message(chat, item["text"], {**item["meta"], **({"during": True} if during else {})})
        self.store.update_chat(chat_id, inbox=json.dumps(left))
        return True

    def read_inbox(self, chat_id: str) -> None:
        """Start a chat that rests on what waits for it. A question to the user goes first."""
        chat = self.store.get_chat(chat_id)
        if self._closing or self.is_working(chat_id) or self.has_question(chat) or self.store.get_project(chat["project_id"])["archived_at"]:
            return
        if self._empty_inbox(chat_id):
            self._launch(chat)

    def has_question(self, chat: dict) -> bool:
        return chat["status"] == WAITING or bool(self.question(chat["id"]))

    def has_work(self) -> bool:
        return bool(self._tasks)

    def is_working(self, chat_id: str) -> bool:
        return chat_id in self._tasks

    def resume(self, chat: dict) -> None:
        """Go on after the user answered a question about a command."""
        self._launch(chat)

    def question(self, chat_id: str) -> Optional[dict]:
        """The question that still waits for an answer of the user."""
        message = self.store.open_question(chat_id)
        return {"message_id": message["id"], **message["meta"]["ask"]} if message and message["meta"].get("ask") else None

    def answer(self, chat_id: str, message_id: int, option: int) -> dict:
        """The user chose one of the buttons."""
        question = self.question(chat_id)
        if not question or question["message_id"] != message_id:
            raise Busy("This question already has an answer.")
        if not 0 <= option < len(question["options"]):
            raise ToolError("This answer does not exist")
        return self.send(chat_id, question["options"][option]["label"], {"answer_to": message_id})

    def begin(self, project: dict) -> None:
        """The first turn of a new project with a goal. The main chat looks around and proposes threads."""
        self.send(self.store.main_chat(project["id"])["id"], context.START, {"from": "start"})

    def start_thread(self, project: dict, title: str, task: str,
                     endpoint_id: str = "", model: str = "", pictures: Iterable[tuple[str, bytes]] = (),
                     meta: Optional[dict] = None, folder: str = "") -> dict:
        title, task = " ".join(title.split())[:80], task.strip()
        if not title or not task:
            raise ToolError("A thread needs a title and a task")
        self._check_place(project, folder)
        waiting = [chat for chat in self.store.list_chats(project["id"])
                   if chat["kind"] == "thread" and chat["status"] in ACTIVE_STATUSES]
        if len(waiting) >= MAX_WAITING_THREADS:
            raise ToolError(f"There are already {len(waiting)} threads working or waiting")
        self.check_space()
        chat = self._new_thread(project, title, endpoint_id, model, folder)
        self.send(chat["id"], task, meta, pictures)
        return self.store.get_chat(chat["id"])

    def _check_place(self, project: dict, folder: str) -> None:
        self._check_archive(project["id"])
        code = self.store.in_folder(project, folder)
        if code is None or code["removed_at"]:
            raise ToolError("This code folder is not in the project any more")

    def _new_thread(self, project: dict, title: str, endpoint_id: str, model: str, folder: str) -> dict:
        chat = self.store.create_thread(project["id"], title, endpoint_id, model, folder)
        self.store.update_chat(chat["id"], branch=f"odysseus/{_slug(title)}-{chat['id'][:6]}")
        return chat

    def move_here(self, project: dict, title: str, messages: Iterable[dict], folder: str = "") -> dict:
        """Go on with a normal chat as a thread, see normal_chat.py. It starts when the user sends the next message."""
        self._check_place(project, folder)
        self.check_space()
        chat = self._new_thread(project, title[:80] or "Moved chat", "", "", folder)
        now, moved = time.time(), []
        try:
            for message in messages:
                kind = "sent" if message["role"] == "user" else "image"
                pictures = [self.store.add_picture(project["id"], chat["id"], *picture, kind) for picture in message["pictures"]]
                moved.append({"role": message["role"], "content": message["content"], "created_at": message["created_at"] or now,
                              "meta": {**message["meta"], "moved": now, **({"pictures": pictures} if pictures else {})}})
            if not moved:
                raise ToolError("This chat has no messages to move")
            self.store.add_older_messages(chat["id"], moved)
        except BaseException:
            self.store.delete_thread(chat["id"])
            raise
        self.store.log(project["id"], chat["id"], "moved", text=f"{len(moved)} messages of a normal chat")
        return self.store.get_chat(chat["id"])

    def _launch(self, chat: dict, again: bool = False) -> None:
        self.store.update_chat(chat["id"], status="queued" if chat["kind"] == "thread" else "running", error="", resolved_at=0)
        self.live[chat["id"]] = {"activity": "waiting", "text": "", "since": time.time()}
        if chat["id"] in self._tidying:
            self._tidying.pop(chat["id"]).cancel()
        self.brain.cancel(chat["id"])
        task = asyncio.create_task(self._run(chat["id"], again))
        self._tasks[chat["id"]] = task

        def finished(_: asyncio.Task) -> None:
            self._tasks.pop(chat["id"], None)
            self.live.pop(chat["id"], None)
            current = self.store.get_chat(chat["id"])
            if current and current["status"] in ACTIVE_STATUSES and self._closing and current["kind"] == "thread":
                return  # it goes on after the restart
            if current and current["status"] in ACTIVE_STATUSES:
                self.store.update_chat(chat["id"], status="stopped")
            if current and current["inbox"] != "[]":
                if all(is_from_project(item["meta"]) for item in json.loads(current["inbox"])):
                    self.read_inbox(chat["id"])
                    return
                go_on = (current["status"] not in ("stopped", "error", *ACTIVE_STATUSES) and not self._closing
                         and not self.store.get_project(current["project_id"])["archived_at"])
                if go_on:
                    self.commands.withdraw(current, "The user sent a message instead.")
                self._empty_inbox(chat["id"], only_own=True)
                if go_on:
                    self._launch(current)
            elif current and current["kind"] == "main" and current["status"] == "idle" and not self._closing:
                self._tidying[chat["id"]] = asyncio.create_task(self._tidy_quietly(current))

        task.add_done_callback(finished)

    @contextlib.contextmanager
    def _timed(self, chat: dict, kind: str, step: int = 0, **data) -> Iterator[None]:
        """Keep how long this took, for the time view of the thread."""
        started = time.monotonic()
        try:
            yield
        finally:
            seconds = time.monotonic() - started
            if seconds >= 0.05 or kind == timing.TOOL:
                self._add_timing(chat, kind, step, seconds, **data)

    def _add_timing(self, chat: dict, kind: str, step: int, seconds: float, model: str = "", **data) -> None:
        """A measurement that cannot be kept may never stop the work."""
        try:
            if kind == timing.MODEL and (why := timing.again(self.store.last_answer(chat["id"], model), data)):
                data["again"] = why
            self.store.add_timing(chat["project_id"], chat["id"], kind, step, seconds, model, **data)
        except Exception:
            logger.warning("Could not keep the time of a step", exc_info=True)

    async def _tidy_thread(self, project: dict, chat: dict, target: models.ModelTarget, root: str, room: int) -> bool:
        """Put a recap in the place of the oldest steps of a thread, only for the model. Returns False when nothing can go."""
        stored = self.store.list_messages(chat["id"])
        plan = recap.thread_plan(chat, stored, room)
        if plan is None:
            return False
        self.live[chat["id"]].update(activity="making a recap of the older steps", text="", since=time.time())
        started, so_far, error = time.monotonic(), recap.thread_words(chat), ""
        words = so_far
        try:
            if plan.is_tight:
                raise RunFailed("The newest steps alone almost fill the model, so there is no time for a real recap")
            for part in recap.thread_requests(plan.older):
                new = await self.ask_once(project, chat, target, recap.question(words, part, recap.THREAD_PROMPT),
                                          f"recap-{chat['id']}", recap.ANSWER_TOKENS)
                if not new.strip():
                    raise RunFailed("The model gave no recap")
                words = new
        except RunFailed as exc:
            # The thread can go on with what Odysseus knows itself and what the model said on the way.
            error, words = str(exc), recap.thread_lines(so_far, plan.older)
        files = []
        with contextlib.suppress(GitError):
            files = await asyncio.to_thread(self.git.changed_files, root, self.store.get_chat(chat["id"])["base_commit"], "HEAD")
        self.store.mark_chat(chat["id"], recap_until=plan.until, short_until=plan.shorten,
                             recap=recap.thread_text(words, stored, plan.until, files))
        self.store.log(project["id"], chat["id"], "recap", ok=not error, messages=len(plan.older),
                       seconds=round(time.monotonic() - started, 1), text=_short(words), error=error)
        return True

    async def _tidy_quietly(self, chat: dict) -> None:
        """Make the main chat short while nobody waits. A new message stops this, then it happens after the next answer."""
        try:
            project = self.store.get_project(chat["project_id"])
            target = await asyncio.to_thread(self._target, project, chat)
            await self._tidy(project, chat, target, recap.QUIET_TOKENS)
        except Exception as exc:
            if not isinstance(exc, (RunFailed, models.ModelUnavailable)):
                logger.exception("Could not shorten project chat %s", chat["id"])
        finally:
            if self._tidying.get(chat["id"]) is asyncio.current_task():
                del self._tidying[chat["id"]]

    async def ask_once(self, project: dict, chat: dict, target: models.ModelTarget, messages: list[dict], session_id: str,
                       answer_tokens: int, effort: str = "") -> str:
        """One question beside the chat, without tools. Without an effort a local model answers at once."""
        text, stream = "", self._stream
        if stream is None:
            from src.llm_core import stream_llm as stream
        thinking = effort or quick(target)
        room = answer_tokens if thinking == "off" else max(answer_tokens, CLOUD_ANSWER_TOKENS)
        room = _DEEP_ANSWER_TOKENS if thinking in model_effort.DEEP else room if target.is_local else CLOUD_ANSWER_TOKENS
        async for event in ask_model(stream, target, messages, [], session_id, thinking, max_tokens=room,
                                     **self.basis_of(chat).sampling(target, thinking)):
            if isinstance(event.get("delta"), str) and not event.get("thinking"):
                text += event["delta"]
            elif event.get("type") == "usage":
                usage = event.get("data") or {}
                self.store.add_usage(project["id"], chat["id"], target.model, target.is_local, 0,
                                     usage.get("input_tokens") or 0, usage.get("output_tokens") or 0)
        return text

    async def _tidy(self, project: dict, chat: dict, target: models.ModelTarget, limit: int) -> None:
        """Replace the older part of the main chat by a summary, only for the model. See recap.py."""
        plan = recap.plan(chat, self.store.list_messages(chat["id"]), min(limit, await self._window(target) // 2))
        if plan is None:
            return
        if plan.older and chat["id"] in self.live:
            self.live[chat["id"]].update(activity="summarizing the older messages", since=time.time())
        started, text, error = time.monotonic(), recap.summary_of(chat), ""
        try:
            for part in recap.requests(plan.older):
                new = await self.ask_once(project, chat, target, recap.question(text, part), f"recap-{chat['id']}", recap.ANSWER_TOKENS)
                if not new.strip():
                    raise RunFailed("The model gave no summary")
                text = new
            changed = {"recap": recap.text(text, self.store.list_chats(project["id"]))} if plan.older else {}
            self.store.mark_chat(chat["id"], recap_until=plan.until, short_until=plan.shorten, **changed)
            self._prompts.pop(chat["id"], None)
        except RunFailed as exc:
            error = str(exc)
            raise
        except asyncio.CancelledError:
            error = "stopped, a new message came first"
            raise
        finally:
            self.store.log(project["id"], chat["id"], "recap", ok=not error, messages=len(plan.older),
                           seconds=round(time.monotonic() - started, 1), text=_short(text), error=error)

    async def stop(self, chat_id: str) -> None:
        task = self._tasks.get(chat_id)
        if task and not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=30)
        chat = self.store.get_chat(chat_id)
        if chat and chat_id in self._interrupted and not self.is_working(chat_id):
            self._interrupted.remove(chat_id)
            self._finish(chat, "stopped", "Stopped. The work so far is kept.")
        if chat and chat["status"] == WAITING:
            self.commands.withdraw(chat, "The user stopped the thread.")
            self._finish(chat, "stopped", "Stopped. The work so far is kept.")

    def resolve_thread(self, chat_id: str, resolved: bool) -> None:
        """Put a thread aside, or take it back. Its work stays as it is."""
        if resolved:
            if self.is_working(chat_id):
                raise Busy("This thread is still working. Stop it first.")
            self.store.mark_chat(chat_id, resolved_at=time.time())
        else:
            self.store.update_chat(chat_id, resolved_at=0)

    async def delete_thread(self, project: dict, chat_id: str) -> None:
        """Remove a thread with the work that was not merged. GitHub stays as it is."""
        for _ in range(3):  # a message that was waiting can start it again
            if self.is_working(chat_id):
                await self.stop(chat_id)
        async with self.lock(project):
            chat = self.store.get_chat(chat_id)
            if chat is None:
                return
            await asyncio.to_thread(gallery.bring_in, self.store.folder)
            if self.is_working(chat_id):
                raise Busy("This thread does not stop yet. Try again in a moment.")
            self.brain.cancel(chat_id)
            self.store.delete_thread(chat_id)
        await self.remove_clone(chat)
        await asyncio.to_thread(self.commands.remove_logs, chat["id"])

    async def has_no_code(self, project: dict) -> bool:
        """A project that began without a code folder, and in which nothing was made yet."""
        own = os.path.join(self.store.folder, "repos", project["id"])
        if project["repo_path"] != own or any(chat["base_commit"] and not chat["folder"] for chat in self.store.list_chats(project["id"])):
            return False
        return await asyncio.to_thread(self.git.is_empty, own)

    def _busy_chats(self, project_id: str) -> list[str]:
        return [chat["id"] for chat in self.store.list_chats(project_id) if chat["id"] in self._tasks]

    async def _stop_all(self, project_id: str) -> None:
        tidying = self._tidying.get(self.store.main_chat(project_id)["id"])
        if tidying:
            tidying.cancel()
            await asyncio.wait({tidying}, timeout=10)
        for _ in range(3):  # the main chat can start a thread while it is stopped
            for chat_id in self._busy_chats(project_id):
                await self.stop(chat_id)

    async def archive_project(self, project: dict, archived: bool) -> None:
        """Put a project away. Its work stops, everything in it stays. Questions to the user stay open."""
        if archived == bool(project["archived_at"]):
            return
        self.store.update_project(project["id"], archived_at=time.time() if archived else 0)
        if archived:
            await self._stop_all(project["id"])
            if self._busy_chats(project["id"]):
                self.store.update_project(project["id"], archived_at=0)
                raise Busy("A thread of this project does not stop yet. Try again in a moment.")
        else:
            self.schedules.go_on(project["id"])
            self.pulls.wake()
            self.read_inbox(self.store.main_chat(project["id"])["id"])
        self.store.log(project["id"], "", "archive", text="Archived" if archived else "Taken back from the archive")

    async def delete_project(self, project: dict) -> None:
        """Remove a project from Odysseus. The user's code folder and GitHub stay as they are."""
        await self._stop_all(project["id"])
        async with contextlib.AsyncExitStack() as locks:
            for path in sorted({folder["repo_path"] for folder in self.store.code_folders(project, also_removed=True)}):
                await locks.enter_async_context(self.lock({"repo_path": path}))
            empty = await self.has_no_code(project)
            await asyncio.to_thread(gallery.bring_in, self.store.folder)
            if self._busy_chats(project["id"]):
                raise Busy("A thread of this project does not stop yet. Try again in a moment.")
            chats = self.store.list_chats(project["id"])
            for chat in chats:
                self.brain.cancel(chat["id"])
            self.store.delete_project(project["id"])
        self._slots.pop(project["id"], None)
        for chat in chats:
            await self.remove_clone(chat)
            await asyncio.to_thread(self.commands.remove_logs, chat["id"])
        folders = [os.path.join(self.store.folder, "threads", project["id"])] + ([project["repo_path"]] if empty else [])
        for folder in folders:
            await asyncio.to_thread(remove_folder, folder)

    async def shutdown(self) -> None:
        self._closing = True
        await self.pulls.shutdown()
        await self.github_login.shutdown()
        tasks = [*self._tasks.values(), *self._tidying.values(), *self.brain.looking.values()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=10)

    # One run

    def _ended(self, chat_id: str) -> Optional[str]:
        """The answer of a thread that was ready with its task at the moment of a restart, else nothing."""
        last = self.store.list_messages(chat_id)[-1]
        if self.question(chat_id):
            return ""
        is_answer = last["role"] == "assistant" and not last["meta"].get("tool_calls") and not last["meta"].get("stopped")
        return last["content"] if is_answer else None

    async def _run(self, chat_id: str, again: bool = False) -> None:
        chat = self.store.get_chat(chat_id)
        project = self.store.code_of(chat)
        try:
            if chat["kind"] == "main":
                try:
                    await self._work(project, chat)
                finally:
                    self.dashboard.first.pop(chat_id, None)
                self._finish(chat, "idle")
            else:
                slot = self._slots.setdefault(project["id"], asyncio.Semaphore(THREADS_AT_ONCE))
                async with slot:
                    self.store.update_chat(chat_id, status="running")
                    answer = self._ended(chat_id) if again and not self.done_check.is_waiting(project, chat) else None
                    if answer is None:
                        answer = await self._work(project, chat, again)
                    question = self.question(chat_id)
                    if question:
                        self._finish(chat, ASKING, question["question"])
                        return
                    if self.store.fresh(project)["github_repo"]:
                        self.live[chat_id].update(activity="sending the work to GitHub", since=time.time())
                        # A stop does not cut this short, else GitHub could have work that is not written down here.
                        await asyncio.shield(self.pulls.publish(project, chat_id))
                    self._finish(chat, "done", answer)
                    self.brain.done(chat)
                    self.messages.give(chat_id, answer)
                    self.pulls.wake()
        except WaitForUser:
            await self._commit_leftovers(chat, "before a question")
            asked = self.commands.asked(self.store.get_chat(chat_id))
            self._finish(chat, WAITING, f"Wants to run a command: {asked['command']}" if asked["command"] else
                         f"Wants to use a connection: {asked['name']}" if asked["kind"] == CONNECTION else
                         f"Wants to send a message to {asked['to_name']}" if asked["kind"] == PROJECT else
                         f"Asks before a change: {asked['name']}" if asked["kind"] == SETTING else
                         "Waits for free memory to make pictures. It goes on by itself.")
        except asyncio.CancelledError:
            await asyncio.shield(self._commit_leftovers(chat, "stopped"))
            if self._closing and chat["kind"] == "thread":
                return
            self._finish(chat, "stopped", "Stopped. The work so far is kept.")
        except Exception as exc:
            if not isinstance(exc, (RunFailed, GitError, models.ModelUnavailable)):
                logger.exception("Project chat %s failed", chat_id)
            await self._commit_leftovers(chat, "stopped after an error")
            self._finish(chat, "error", str(exc) or exc.__class__.__name__)

    def _finish(self, chat: dict, status: str, text: str = "") -> None:
        failed = status in ("error", "stopped")
        text = self.without_keys(chat, text)
        self.store.update_chat(chat["id"], status=status, restarts=0, error=text if failed else "",
                               summary=" ".join(re.sub(r"[`*#]", "", text).split())[:_SUMMARY_CHARS])
        self.store.log(chat["project_id"], chat["id"], status, ok=status != "error", text=_short(text))
        if chat["kind"] == "thread":
            pull = self._pull_text(self.store.get_chat(chat["id"])) if status not in (ASKING, WAITING) else ""
            self.report(chat, status, f"{text}\n\n{pull}" if pull else text)
        elif failed:
            self.messages.give(chat["id"], f"No answer, the chat stopped: {text}", start=not self._closing)

    def without_keys(self, chat: dict, text: str) -> str:
        """What the main chat reads of a thread that can know a key of the user. The main chat has internet."""
        return hide_keys(text, self.store.known_secrets) if self.store.get_chat(chat["id"])["home_since"] else text

    @staticmethod
    def _pull_text(chat: dict) -> str:
        if not chat["pr_state"]:
            return ""
        name = f"Pull request #{chat['pr_number']}" if chat["pr_number"] else "Pull request"
        return f"{name}: {PULL_STATES[chat['pr_state']]}. {chat['pr_note']}".strip()

    def report(self, chat: dict, status: str, text: str) -> None:
        self.store.add_message(self.store.main_chat(chat["project_id"])["id"], "report", text,
                               {"chat_id": chat["id"], "title": chat["title"], "status": status})
        self.news.reported(chat, status)

    async def _commit(self, chat: dict, note: str) -> bool:
        clone = self.clone_path(chat)
        if chat["kind"] != "thread" or not os.path.isdir(clone):
            return False
        commit = await asyncio.to_thread(self.git.commit_all, clone, f"{chat['title']}: {note}")
        if commit:
            base = self.store.get_chat(chat["id"])["base_commit"]
            count = await asyncio.to_thread(self.git.count_changes, clone, base, commit)
            self.store.update_chat(chat["id"], head_commit=commit, change_count=count)
            self.store.log(chat["project_id"], chat["id"], "commit", commit=commit, note=note)
        return bool(commit)

    async def _commit_leftovers(self, chat: dict, note: str) -> None:
        try:
            await self._commit(chat, note)
        except GitError as exc:
            self.store.log(chat["project_id"], chat["id"], "commit", ok=False, error=str(exc))

    async def _prepare_clone(self, project: dict, chat: dict) -> str:
        clone = self.clone_path(chat)
        if not os.path.isdir(clone):
            try:
                self.check_space()
            except ToolError as exc:
                raise RunFailed(str(exc)) from exc
            self.live[chat["id"]]["activity"] = "copying the code"
            if chat["pr_number"]:
                # The old branch and its pull request are finished, so new work gets its own.
                branch = f"{re.sub(r'-n[0-9a-f]{4}$', '', chat['branch'])}-n{uuid.uuid4().hex[:4]}"
                self.store.update_chat(chat["id"], branch=branch, pr_number=0, pr_state="", pr_note="", pr_problem="", pr_head="",
                                       pr_checks="[]", pr_failure="", pr_tries=0, pr_turn=0, pr_approved=0, pr_heard="")
                chat = self.store.get_chat(chat["id"])
            problem = await self.pulls.sync_before_copy(project)
            start = await asyncio.to_thread(
                self.git.clone_for_thread, project["repo_path"], project["base_branch"], clone, chat["branch"])
            start, about = await self.pulls.start_newest(project, clone, start, problem)
            self.store.update_chat(chat["id"], base_commit=start, head_commit=start, code_note=about)
            self.store.log(project["id"], chat["id"], "copy", branch=chat["branch"], commit=start)
        return clone

    async def _look_for_newer_code(self, chat_id: str, folders: list[dict]) -> str:
        self.live[chat_id]["activity"] = "looking for newer code"
        names = code_folders.named(folders)
        notes = {name: await self.pulls.keep_fresh(folder) for name, folder in names.items()}
        return "\n".join(f"Folder {name}: {about}" if len(names) > 1 else about for name, about in notes.items() if about)

    async def _window(self, target: models.ModelTarget) -> int:
        if self._context_window:
            return self._context_window(target)
        from src.model_context import get_context_length_known
        length, known = await asyncio.to_thread(get_context_length_known, target.url, target.model)
        if not target.is_local:
            return min(length, _CLOUD_CONTEXT)
        return length if known else _UNKNOWN_CONTEXT

    def _target(self, project: dict, chat: dict) -> models.ModelTarget:
        return self._resolve_model(project["owner"], chat["endpoint_id"] or project[f"{chat['kind']}_endpoint_id"],
                                   chat["model"] or project[f"{chat['kind']}_model"])

    def model_url(self, project: dict, chat: dict) -> str:
        return self._target(project, chat).url

    def _steady_prompt(self, chat_id: str, current: str) -> str:
        """The system text for this step. When it changes, a local model reads the whole chat again, because it stands in
        front. A note or overview that the chat saved itself is in its messages already, so that can wait for a better moment."""
        shown, known = self._prompts.get(chat_id, (current, current))
        if chat_id not in self._changed_own_prompt and current != known:
            shown = current
        self._changed_own_prompt.discard(chat_id)
        self._prompts[chat_id] = (shown, current)
        return shown

    def basis_of(self, chat: dict) -> basis.Basis:
        return basis.in_use(self.store.folder)

    # The exam on own tasks leaves out what belongs to the user or needs the internet, see exam_runner.py.

    def offered(self, tools: list[dict]) -> list[dict]:
        return tools

    def prompt(self, project: dict, kind: str, can_run: bool, extra: Iterable[str]) -> str:
        return context.system_prompt(project, kind, can_run, extra)

    async def _sizes(self, target: models.ModelTarget, own: basis.Basis, thinking: str = "") -> tuple[int, int, int]:
        """The context window, the room for an answer and the room for everything else."""
        window = await self._window(target)
        room = own.local_answer_tokens if target.is_local else CLOUD_ANSWER_TOKENS
        if thinking in model_effort.DEEP:
            room = max(room, _DEEP_ANSWER_TOKENS)
        answer_tokens = min(room, window // 4)
        return window, answer_tokens, window - answer_tokens - 2500

    async def _wait_for_model(self, chat: dict, tries: int) -> None:
        self.live[chat["id"]].update(activity="waiting for the model server", text="", since=time.time())
        await asyncio.sleep(MODEL_RETRY_S[min(tries, len(MODEL_RETRY_S) - 1)])

    async def _work(self, project: dict, chat: dict, again: bool = False) -> str:
        kind, chat_id, on_dashboard = chat["kind"], chat["id"], bool(project["is_dashboard"])
        own_basis, empty_answers = self.basis_of(chat), 0
        is_checked = self.done_check.is_on(project, chat)
        if is_checked:
            with self._timed(chat, timing.CHECK):
                await self.done_check.begin(project, chat)
            text = self.done_check.accepted(chat_id)
            if text:
                self.store.add_message(chat_id, "assistant", text)
                return text
            chat = self.store.get_chat(chat_id)
            is_checked = self.done_check.is_on(project, chat)
        target = await asyncio.to_thread(self._target, project, chat)
        if on_dashboard and target.is_local:
            self.dashboard.first[chat_id] = target.url
        self.store.known_secrets = await asyncio.to_thread(self.known_secrets)
        root = await self._prepare_clone(project, chat) if kind == "thread" else project["repo_path"]
        folders = self.store.code_folders(project)
        if kind == "main" and len(folders) > 1:
            files = code_folders.ManyFolders({name: FileTools(folder["repo_path"], self.git, writable=False)
                                              for name, folder in code_folders.named(folders).items()})
        else:
            files = FileTools(root, self.git, writable=kind == "thread", explain=edit_help.explain if own_basis.helps_editing else None)
        web = WebTools(self.store, project)
        added = library.LibraryTools(self.store, project["id"], files, can_copy=kind == "thread")
        can_run = not on_dashboard and await self.commands.available(project)
        schemas = DASHBOARD_TOOLS if on_dashboard else READ_TOOLS + SHOW_TOOLS + ASK_TOOLS + memory.MEMORY_TOOLS + memory.SAVE_SKILL_TOOLS + BRAIN_TOOLS + WEB_TOOLS + DIAGNOSTIC_TOOLS + ALERT_TOOLS + (
            WRITE_TOOLS + STEP_TOOLS + [self._thread_git_schema()] if kind == "thread" else
            [*code_folders.with_folder([*main_tools(can_run), git_view.READ_GIT], folders), threads_view.LIST_THREADS, recap.SEARCH_CHAT]) + SETTING_TOOLS[kind]
        window, answer_tokens, budget = await self._sizes(target, own_basis, thinking_of(project, chat))
        rules = await asyncio.to_thread(
            code_rules.prompt_part, self.git, root, self.store.get_chat(chat_id)["base_commit"], window) if kind == "thread" else ""
        earlier = threads_view.earlier(self.store.list_chats(project["id"]), chat) if kind == "thread" else None
        code_note = self.store.get_chat(chat_id)["code_note"] if kind == "thread" else "" if on_dashboard else await self._look_for_newer_code(chat_id, folders)
        notes = [_RESTART_NOTE] if again else []
        away_since, tries = 0.0, 0
        # The user sees at once that the server is away. Work that started by itself waits for it.
        is_patient = kind == "thread" or self.last_from_user(chat_id)["meta"].get("from") == "schedule"
        seen: dict[str, int] = {}
        if can_run and kind == "thread":
            at_home = bool(self.commands.home.places(project))
            schemas = [*schemas, with_home(RUN_COMMAND, at_home), READ_COMMAND_OUTPUT, *([with_home(PROVE_POINT, at_home)] if is_checked else [])]
            await asyncio.to_thread(self.git.show_git, root, self.store.get_chat(chat_id)["base_commit"])
        open_calls, text = self.commands.open_calls(chat), ""
        if kind == "main" and not open_calls:
            with contextlib.suppress(RunFailed):  # without a summary the model reads the whole chat, as before
                await self._tidy(project, chat, target, recap.FULL_TOKENS)
            chat = self.store.get_chat(chat_id)

        step, last_step, answered = 0, MAX_ROUNDS[kind], False
        while step < last_step:
            step += 1
            project = self.store.fresh(project)
            calls, open_calls = open_calls, []
            if not calls:
                if self._empty_inbox(chat_id, during=not answered):
                    answered = False
                    last_step = step - 1 + MAX_ROUNDS[kind]
                    seen.clear()
                    if is_checked:
                        with self._timed(chat, timing.CHECK, step):
                            await self.done_check.begin(project, chat)
                skills = await asyncio.to_thread(memory.active_skills, project)
                extra = [None if on_dashboard else settings_prompt(kind), BRAIN_PROMPT,
                         *memory.prompt_parts(self.store.list_notes(project["id"]), skills, can_save_skills=True)]
                documents = self.store.list_documents(project["id"])
                extra += [rules, earlier, code_note, self.done_check.prompt(chat_id) if is_checked else ""]
                if documents:
                    extra.append(library.prompt_part(documents))
                if len(folders) > 1:
                    extra.append(code_folders.prompt_main(folders) if kind == "main" else
                                 code_folders.prompt_thread(folders, chat["folder"]))
                if can_run:
                    extra += self.commands.home.prompt(project, kind)
                others = self.messages.others(project) if kind == "main" else []
                if others:
                    extra.append(self.messages.prompt(others))
                tools = schemas + ([MESSAGE_PROJECT] if others and not on_dashboard else []) + (memory.SKILL_TOOLS if skills else []) + (added.schemas if documents else []) + (
                    self.pictures.schemas(kind)) + self.eyes.schemas(kind, target.sees) + self.page_check.schemas(kind, target.sees, can_run)
                offer = await asyncio.to_thread(self.connections.offer, chat_id) if (on_dashboard or kind == "thread") else None
                if offer:
                    if offer.tokens > budget // 2:
                        raise RunFailed("The connections of this thread have more tools than fit in the model. Turn one off with the + below.")
                    tools = [*tools, *offer.schemas]
                    extra.append(offer.prompt())
                if self.store.get_chat(chat_id)["home_since"]:
                    # No way out for a thread that can know a key of the user.
                    tools = [tool for tool in tools if tool["function"]["name"] not in web.names]
                    extra.append(NO_INTERNET)
                tools = self.offered(tools)
                prompt = context.dashboard_prompt(DASHBOARD_PROMPT, project, filter(None, extra)) if on_dashboard else \
                    self.prompt(project, kind, can_run, filter(None, extra))
                system = {"role": "system", "content": self._steady_prompt(chat_id, prompt)}
                stored = self.store.list_messages(chat_id)
                seen_by_model, summary = stored, []
                if kind == "main":
                    seen_by_model, summary = recap.view(chat, stored), recap.opening(chat)
                else:
                    seen_by_model = recap.thread_view(chat, stored)
                note = "\n\n".join(filter(None, [*notes, _plan_note(stored) if kind == "thread" else ""]))
                room = budget - context.estimate_tokens([system]) - (offer.tokens if offer else 0)
                pictures = await self._pictures(seen_by_model, room, target)
                away, tidied, looped = False, kind != "thread", False
                while True:
                    moved, own = context.split_moved(seen_by_model)
                    older = context.to_model_messages(moved, pictures.get)
                    history = context.fit([*older, *summary, *context.to_model_messages(own, pictures.get)],
                                          room - len(pictures) * context.PICTURE_TOKENS, len(older),
                                          thoughts=target.is_local and own_basis.keeps_thoughts)
                    if not tidied and context.is_cut(history):
                        tidied = True
                        with self._timed(chat, timing.RECAP, step):
                            is_shorter = await self._tidy_thread(project, chat, target, root, room)
                        if is_shorter:
                            chat = self.store.get_chat(chat_id)
                            seen_by_model = recap.thread_view(chat, stored)
                            pictures = await self._pictures(seen_by_model, room, target)
                            continue
                    if note:
                        history = context.with_note(history, note)
                    asked_by = self.last_from_user(chat_id)["meta"].get("from")
                    request = ({**project, "main_thinking": quick(target)} if asked_by == NEWS else project, chat, target, [system, *history], tools, answer_tokens, step)
                    try:
                        text, thoughts, calls = await self._ask(*request, again=looped)
                        break
                    except ModelLooped:
                        looped = True
                    except ModelAway:
                        now = time.monotonic()
                        away_since = away_since or now
                        if not is_patient or now - away_since > MODEL_WAIT_S:
                            raise
                        away = True
                        break
                    except RunFailed as exc:
                        if not pictures or not _NO_PICTURES.search(str(exc)):
                            raise
                        # The model runs without eyes. Go on with the text, it then says itself that it cannot see them.
                        self._blind[(target.url, target.model)] = time.monotonic()
                        pictures = {}
                if away:
                    with self._timed(chat, timing.WAIT, step):
                        await self._wait_for_model(chat, tries)
                    tries += 1
                    step -= 1
                    # A server that was away could not say how much fits in the model.
                    window, answer_tokens, budget = await self._sizes(target, own_basis, thinking_of(project, chat))
                    continue
                notes, away_since, tries = [], 0.0, 0
                if not calls:
                    if not text.strip():
                        if empty_answers >= own_basis.empty_answers:
                            raise RunFailed("The model gave an empty answer. Send a message to try again.")
                        empty_answers += 1
                        notes = [basis.EMPTY_NOTE]
                        continue
                    self._say(chat_id, text)
                    if kind == "main":
                        self.messages.give(chat_id, text)
                        self.news.told(chat_id, stored[-1]["id"])
                    if self.store.get_chat(chat_id)["inbox"] != "[]":
                        answered = True
                        continue
                    if is_checked:
                        await self._commit(chat, "done")
                        with self._timed(chat, timing.CHECK, step):
                            remarks = await self.done_check.remarks(project, chat, text)
                        if self.store.get_chat(chat_id)["inbox"] != "[]":
                            answered = True
                        if remarks:
                            self.store.add_message(chat_id, "user", remarks, {"from": CHECK, "title": "Not right yet"})
                        if remarks or answered:
                            last_step = step + MAX_ROUNDS[kind]
                            seen.clear()
                            continue
                    return text
                empty_answers = 0
                self._say(chat_id, text, {"tool_calls": calls, **({"reasoning": thoughts} if thoughts else {})})
                said = " ".join(text.split())
                if len(said) >= _SAME_TEXT_CHARS:
                    count = seen[f"said {said}"] = seen.get(f"said {said}", 0) + 1
                    if count >= _SAME_TEXT_LIMIT:
                        raise RunFailed(f"The model kept saying the same thing and got no further: \"{said[:200]}\". The work so far is kept. "
                                        "Say what it has to do in another way, or give a smaller step.")
                    if count >= _SAME_TEXT_NOTE:
                        notes = [_STUCK_NOTE.format(count=count)]
            asked = False
            for call in calls:
                function = call["function"]
                signature = function["name"] + function["arguments"]
                seen[signature] = seen.get(signature, 0) + 1
                if seen[signature] > _SAME_CALL_LIMIT:
                    raise RunFailed(f"The model kept repeating the same step ({function['name']}).")
                if function["name"] != "update_steps":
                    seen = {key: count for key, count in seen.items() if not key.startswith("update_steps")}
                made: list[dict] = []
                about: dict = {}
                started = time.monotonic()
                if asked:
                    result, ok = "Error: not done, the user has to answer your question first.", False
                else:
                    with self._timed(chat, timing.TOOL, step, name=function["name"]):
                        result, ok = await self._call_tool(project, chat, files, web, added, call, made, about)
                meta = {"call_id": call["id"], "name": function["name"], "ok": ok, **about}
                if made:
                    meta.update(pictures=made, seconds=round(time.monotonic() - started))
                if ok and function["name"] == "update_steps":
                    meta["steps"] = clean_steps(parse_arguments(function["arguments"])["steps"])
                if ok and function["name"] == "read_project_file":
                    document = added.find(parse_arguments(function["arguments"]).get("name"))
                    if document["kind"] == "picture":
                        meta["pictures"] = [{"id": document["id"], "name": document["name"]}]
                if ok and function["name"] == "ask_user":
                    arguments = parse_arguments(function["arguments"])
                    meta["ask"] = clean_question(arguments.get("question"), arguments.get("options"))
                    asked = True
                if ok and function["name"] == "suggest_threads":
                    meta["suggested"] = self._suggestions(project, parse_arguments(function["arguments"]))
                self.store.add_message(chat_id, "tool", result, meta)
            if await self._commit(chat, f"step {step}"):
                seen.clear()
            if asked:
                return text
        raise RunFailed(f"Stopped after {MAX_ROUNDS[kind]} steps. Send a message to continue.")

    def _say(self, chat_id: str, text: str, meta: Optional[dict] = None) -> None:
        """Keep a finished text. It is then no longer the text that is being written, else the user sees it twice."""
        self.store.add_message(chat_id, "assistant", text, meta)
        self.live[chat_id]["text"] = ""

    def _sees_now(self, target: models.ModelTarget) -> bool:
        """A model that can see, on a server that did not refuse its pictures a moment ago."""
        since = self._blind.get((target.url, target.model))
        return target.sees and (since is None or time.monotonic() - since >= _BLIND_SECONDS)

    def can_see(self, project: dict, chat: dict) -> bool:
        """If the model of this chat gets pictures at its next step."""
        try:
            return self._sees_now(self._target(project, chat))
        except models.ModelUnavailable:
            return False

    async def _pictures(self, stored: list[dict], room: int, target: models.ModelTarget) -> dict[str, str]:
        """The newest pictures of the chat, as far as there is room for them."""
        if not self._sees_now(target):
            return {}
        wanted = [picture["id"] for message in stored for picture in message["meta"].get("pictures", [])]
        count = min(context.MAX_PICTURES, room // 2 // context.PICTURE_TOKENS)
        result = {}
        for picture_id in wanted[-count:] if count > 0 else []:
            content = await asyncio.to_thread(self._picture, picture_id)
            if content:
                kind = "png" if content.startswith(PNG) else "jpeg"
                result[picture_id] = f"data:image/{kind};base64,{base64.b64encode(content).decode()}"
        return result

    def _picture(self, picture_id: str) -> bytes:
        try:
            with open(self.store.shown_path(picture_id), "rb") as handle:
                return handle.read()
        except OSError:
            return b""

    def known_secrets(self) -> tuple[str, ...]:
        try:
            from src.secret_storage import decrypt
            logins = tuple(decrypt(secret) for secret in (*self.store.github_secrets(), *self.store.all_project_keys()))
            return (*models.known_secrets(), *logins)
        except Exception:
            logger.warning("Could not read the model keys for the log filter", exc_info=True)
            return self.store.known_secrets

    async def _give_way(self, chat: dict, target: models.ModelTarget) -> None:
        """The user waits for an answer on the dashboard. A thread that needs the same model server lets that go first."""
        until = time.monotonic() + GIVE_WAY_S
        while target.url in self.dashboard.first.values() and time.monotonic() < until:
            self.live[chat["id"]].update(activity="waiting, because the dashboard goes first", text="")
            await asyncio.sleep(0.3)

    async def _ask(self, project: dict, chat: dict, target: models.ModelTarget, messages: list[dict],
                   schemas: list[dict], answer_tokens: int, step: int, again: bool = False) -> tuple[str, str, list[dict]]:
        stream = self._stream or (free_stream if project["is_dashboard"] else None)
        if stream is None:
            from src.llm_core import stream_llm as stream
        meter = timing.Meter()
        if chat["kind"] == "thread":
            await self._give_way(chat, target)
        live = self.live[chat["id"]]
        live.update(activity="trying again, the model repeated itself" if again else "waiting for the model",
                    text="", since=time.time())
        if again:
            messages = context.with_note(messages, _LOOP_NOTE)
        started, text, thoughts, calls, usage = time.monotonic(), "", "", [], {}
        error, own_basis = "", self.basis_of(chat)
        thinking = thinking_of(project, chat)

        def reading(read: int, total: int) -> None:
            meter.reading()
            if total > 0:
                live["activity"] = f"reading the chat, {min(100, read * 100 // total)}%"

        try:
            async for event in ask_model(stream, target, messages, schemas, f"project-{chat['id']}", thinking,
                                         own_thoughts=own_basis.keeps_thoughts, max_tokens=answer_tokens, on_prompt_progress=reading,
                                         **own_basis.sampling(target, thinking)):
                if isinstance(event.get("delta"), str):
                    meter.said(event["delta"], bool(event.get("thinking")))
                    if event.get("thinking"):
                        live["activity"] = "thinking"
                        thoughts += event["delta"]
                    else:
                        text += event["delta"]
                        live.update(activity="writing", text=text)
                elif event.get("type") == "tool_calls":
                    calls = event.get("calls") or []
                elif event.get("type") == "usage":
                    usage = event.get("data") or {}
        except RunFailed as exc:
            error = str(exc)
            if again and isinstance(exc, ModelLooped):
                raise RunFailed("The model got stuck repeating itself, also on a second try. The work so far is kept. "
                                "Send \"continue\" to go on, or give a smaller step.") from exc
            raise
        except asyncio.CancelledError:
            error = "stopped"
            if text.strip():
                self._say(chat["id"], text, {"stopped": True})
            raise
        finally:
            self._add_timing(chat, timing.MODEL, step, time.monotonic() - started, target.model, **meter.result(usage))
            self.store.log(project["id"], chat["id"], "model", ok=not error, model=target.model, step=step,
                           seconds=round(time.monotonic() - started, 1), error=error,
                           tokens_in=usage.get("input_tokens"), tokens_out=usage.get("output_tokens"))
            if usage:
                self.store.add_usage(project["id"], chat["id"], target.model, target.is_local, step,
                                     usage.get("input_tokens") or 0, usage.get("output_tokens") or 0)
        keep = models.wants_thoughts(target) or target.is_local and own_basis.keeps_thoughts
        return text, thoughts if calls and keep else "", [{
            "id": call_id, "type": "function",
            "function": {"name": str(call.get("name") or ""), "arguments": str(call.get("arguments") or "{}")},
            **({"extra_content": call["extra_content"]} if call.get("extra_content") else {}),
        } for call_id, call in zip(self._own_ids(chat["id"], calls), calls)]

    def _own_ids(self, chat_id: str, calls: list[dict]) -> list[str]:
        """An id for each call that no other call in this chat has. An answer of the user is kept under this id, so two
        calls with the same one would share that answer. Some model servers give no id, or count from 0 in every answer."""
        taken = {call["id"] for message in self.store.list_messages(chat_id) for call in message["meta"].get("tool_calls", [])}
        ids = []
        for call in calls:
            call_id = str(call.get("id") or "")
            if not call_id or call_id in taken:
                call_id = f"call_{uuid.uuid4().hex[:16]}"
            taken.add(call_id)
            ids.append(call_id)
        return ids

    async def _call_tool(self, project: dict, chat: dict, files: FileTools, web: WebTools,
                         added: library.LibraryTools, call: dict, made: list[dict],
                         about: dict) -> tuple[str, bool]:
        function, ok = call["function"], True
        name = function["name"]
        self.live[chat["id"]].update(activity=f"using {name}", since=time.time())
        started = time.monotonic()
        try:
            arguments = parse_arguments(function["arguments"])
            if context.has_removed_text(arguments):
                raise ToolError("\"[removed, ... characters]\" is not a text. It only marks where Odysseus left out a long text of an "
                                "older step. Write the whole text yourself, and look it up again first when you need to.")
            on_dashboard = bool(project["is_dashboard"])
            if chat["kind"] == "main":
                self.news.check(name, self.last_from_user(chat["id"]))
            dashboard_allowed = (
                self.dashboard.offered | added.names | self.pictures.names | self.diagnostics.names
                | self.alerts.names | self.settings.dashboard_names | {"read_skill", "save_skill"}
            )
            if on_dashboard and name not in dashboard_allowed and not (
                name.startswith(CONNECTION_TOOL) and name in await asyncio.to_thread(self.connections.offer, chat["id"])
            ):
                raise ToolError(f"Tool {name} does not exist here")
            if on_dashboard and name in self.dashboard.names:
                result, shown = self.dashboard.call(project, chat, name, arguments)
                about.update(shown)
            elif name in files.names:
                result = await asyncio.to_thread(files.call, name, arguments)
                if name in ("write_file", "edit_file") and project["commands_on"] and self.basis_of(chat).helps_editing:
                    result += await edit_help.problem_in(self.commands.boxes, f"{project['id']}/{chat['id']}",
                                                         files.name_of(arguments["path"]))
            elif name in added.names:
                result = await asyncio.to_thread(added.call, name, arguments)
            elif name in web.names:
                if self.store.get_chat(chat["id"])["home_since"]:
                    raise ToolError(NO_INTERNET)
                result = await web.call(name, arguments)
            elif name in self.brain.names:
                result, shown = await asyncio.to_thread(self.brain.call, project, chat, name, arguments)
                about.update(shown)
            elif name in self.pictures.names:
                result, pictures = await self.pictures.call(project, chat, files, call, arguments)
                made.extend(pictures)
            elif name in self.eyes.names:
                result, pictures = await asyncio.to_thread(self.eyes.call, project, chat, files, arguments)
                made.extend(pictures)
            elif name in self.page_check.names:
                result, pictures, shown = await self.page_check.call(project, chat, arguments)
                made.extend(pictures)
                about.update(shown)
            elif name in self.diagnostics.names:
                result = await self.diagnostics.call(project, name, arguments)
            elif name in self.alerts.names:
                result, _ = await asyncio.to_thread(self.alerts.call, project, chat, arguments)
            elif name == "show_file":
                result = await asyncio.to_thread(self._show_file, project, chat, files, arguments)
            elif name == "update_steps" and chat["kind"] == "thread":
                clean_steps(arguments.get("steps"))
                result = "The user sees the list. Go on with the task."
            elif name == "remember":
                source = chat["title"] if chat["kind"] == "thread" else memory.BY_MAIN
                note = memory.save_note(self.store, project["id"], arguments.get("note"), source, arguments.get("replaces"))
                result = f"Saved as note {note['id']}: {note['text']}"
            elif name == "read_skill":
                result = _cut(await asyncio.to_thread(memory.read_skill, project, arguments.get("name")))
            elif name == "save_skill":
                saved = await asyncio.to_thread(memory.save_skill, self.store, project, arguments)
                result = memory.save_skill_text(saved)
            elif name == "ask_user":
                clean_question(arguments.get("question"), arguments.get("options"))
                result = "The user sees the question. The next message is the answer."
            elif chat["kind"] == "main" and name == recap.SEARCH_TOOL:
                result = await asyncio.to_thread(recap.search, self.store, chat["id"], arguments)
            elif name in self.settings.names:
                result, changed = self.settings.call(project, chat, call, arguments)
                about.update(changed)
            elif chat["kind"] == "main" and name == MESSAGE_TOOL:
                result, sent = self.messages.call(project, chat, call, arguments)
                about.update(sent)
            elif name.startswith(CONNECTION_TOOL) and (on_dashboard or chat["kind"] == "thread"):
                result, ok, about["connection"] = await self.connections.call(project, chat, call, arguments)
            elif chat["kind"] == "main":
                result = await self._main_tool(project, name, arguments)
            elif name == "read_command_output" and chat["kind"] == "thread":
                result = await asyncio.to_thread(self.commands.read_output, chat, arguments)
            elif name == git_view.TOOL and chat["kind"] == "thread":
                fresh_chat = self.store.get_chat(chat["id"])
                if not fresh_chat["base_commit"] or not os.path.isdir(self.clone_path(fresh_chat)):
                    raise ToolError("This thread has no copy of the code, so there is nothing to see in git")
                result = await asyncio.to_thread(
                    git_view.GitView(self.git, self.clone_path(fresh_chat), fresh_chat["base_commit"], self.store.known_secrets).read,
                    arguments,
                )
            elif name == PROVE_TOOL and chat["kind"] == "thread":
                result, ok = await self.done_check.call(project, chat, call, arguments)
            elif name == "run_command":
                result, ok = await self.commands.call(project, chat, call, arguments)
            else:
                raise ToolError(f"Tool {name} does not exist here")
        except (ToolError, GitError) as exc:
            result, ok = f"Error: {exc}", False
        # A note that replaces another one does change the text at once, else the model keeps seeing both.
        if ok and (name in ("update_overview", "save_skill") or name == "remember" and not arguments.get("replaces")):
            self._changed_own_prompt.add(chat["id"])
        self.store.log(project["id"], chat["id"], "tool", ok=ok, name=name,
                       arguments=_short(function["arguments"]), output=_short(result),
                       seconds=round(time.monotonic() - started, 1))
        return result, ok

    def _show_file(self, project: dict, chat: dict, files: FileTools, arguments: dict) -> str:
        try:
            name, kind, content = files.load_shown(**arguments)
        except (TypeError, ValueError, OSError) as exc:
            raise ToolError(str(exc)) from exc
        self.store.show_file(project["id"], chat["id"], name, kind, content)
        return f"The user can now see {name}."

    def _thread_of(self, project: dict, chat_id: str) -> dict:
        chat = self.store.get_chat(chat_id)
        if chat is None or chat["project_id"] != project["id"] or chat["kind"] != "thread":
            raise ToolError("This thread does not exist in this project")
        return chat

    def last_from_user(self, chat_id: str, before: Optional[int] = None) -> Optional[dict]:
        return next((message for message in reversed(self.store.list_messages(chat_id))
                     if message["role"] == "user" and (before is None or message["id"] < before)), None)

    def pictures_of_user(self, project: dict, before: Optional[int] = None) -> list[tuple[str, bytes]]:
        """The pictures of the last message of the user in the main chat, for a thread that starts because of it."""
        asked = self.last_from_user(self.store.main_chat(project["id"])["id"], before)
        return [(picture["name"], content) for picture in (asked["meta"].get("pictures", []) if asked else [])
                if (content := self._picture(picture["id"]))]

    def _suggestions(self, project: dict, arguments: dict) -> list[dict]:
        folders = self.store.code_folders(project)
        return [{**item, "folder": code_folders.pick(folders, item["folder"])["folder"]}
                for item in clean_suggestions(arguments.get("threads"))]

    def start_suggested(self, project: dict, message_id: int, index: Optional[int] = None) -> dict:
        """The user starts one thread that the main chat proposed, or all of them. Returns the changed message."""
        main = self.store.main_chat(project["id"])["id"]
        message = self.store.get_message(main, message_id)
        suggested = message["meta"].get("suggested") if message else None
        if not suggested or index is not None and not 0 <= index < len(suggested):
            raise ToolError("This suggestion does not exist")
        chosen = [item for place, item in enumerate(suggested) if index in (None, place) and not item["chat_id"]]
        if not chosen:
            raise Busy("This is already started")
        pictures = self.pictures_of_user(project, message_id)
        cause = self.last_from_user(main, message_id)
        started = 0
        try:
            for item in chosen:
                item["chat_id"] = self.start_thread(project, item["title"], item["task"], pictures=pictures,
                                                    folder=item.get("folder", ""))["id"]
                self.messages.suggested(cause, item["chat_id"])
                started += 1
        except ToolError as exc:
            raise ToolError(f"{started} of {len(chosen)} started. {exc}" if started else str(exc)) from exc
        finally:
            if started:
                self.store.change_message(message_id, suggestions_text(suggested), message["meta"])
        return self.store.get_message(main, message_id)

    async def _main_tool(self, project: dict, name: str, arguments: dict) -> str:
        def text(key: str) -> str:
            value = arguments.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ToolError(f"{key} is required")
            return value

        if name == "suggest_threads":
            return suggestions_text(self._suggestions(project, arguments))
        main = self.store.main_chat(project["id"])["id"]
        if name == "start_thread":
            if self.last_from_user(main)["meta"].get("from") == "start":
                raise ToolError("The user has not agreed to anything yet. Propose this with suggest_threads.")
            folder = code_folders.pick(self.store.code_folders(project), arguments.get("folder"))["folder"]
            pictures = self.pictures_of_user(project)
            chat = self.start_thread(project, text("title"), text("task"), pictures=pictures, folder=folder)
            self.messages.hand_over(main, chat["id"])
            return (f"Thread started with id {chat['id']}. It reports back when it stops."
                    + (" It also got the pictures of the last message." if pictures else ""))
        if name in ("message_thread", "stop_thread"):
            chat = self._thread_of(project, text("thread_id"))
            if name == "stop_thread":
                if not self.is_working(chat["id"]):
                    raise ToolError("This thread is not working")
                await self.stop(chat["id"])
                return f"Stopped the thread with id {chat['id']}. Its work so far is kept."
            if chat["status"] in (ASKING, WAITING):
                raise ToolError("This thread waits for the user, who has to answer it there. Tell the user.")
            now = self.tell(chat["id"], text("message"), {"from": "main"})
            self.messages.hand_over(main, chat["id"])
            return (f"Sent to the thread with id {chat['id']}. "
                    + ("It goes on with this and reports back when it stops." if now else "It reads this at its next step."))
        if name == "list_threads":
            folders = self.store.code_folders(project, also_removed=True)
            where = {folder["folder"]: f"in {name}" for name, folder in code_folders.named(folders).items()} if len(folders) > 1 else {}
            return hide_keys(threads_view.overview(self, project["id"], where, arguments.get("text")), self.store.known_secrets)
        if name == git_view.TOOL:
            return await asyncio.to_thread(self._look_in_git(project, arguments).read, arguments)
        if name == "read_thread":
            chat = self._thread_of(project, text("thread_id"))
            files = (await self.changes(chat))["files"]
            return self.thread_report(project, chat, files)
        if name == "update_overview":
            overview = text("overview")
            if len(overview) > MAX_OVERVIEW_CHARS:
                raise ToolError(f"The overview can have {MAX_OVERVIEW_CHARS} characters at most")
            self.store.update_project(project["id"], overview=overview)
            return "The overview is saved. It replaces the overview that you see at the start of this chat."
        raise ToolError(f"Tool {name} does not exist here")

    @staticmethod
    def _thread_git_schema() -> dict:
        function = git_view.READ_GIT["function"]
        parameters = function["parameters"]
        props = {key: value for key, value in parameters["properties"].items() if key not in ("thread_id", "folder")}
        return {**git_view.READ_GIT, "function": {**function, "parameters": {**parameters, "properties": props}}}

    def thread_report(self, project: dict, chat: dict, files: Optional[list[dict]] = None) -> str:
        messages = self.store.list_messages(chat["id"])
        task = next((message["content"] for message in messages if message["role"] == "user"), "")
        answer = next((message["content"] for message in reversed(messages)
                       if message["role"] == "assistant" and message["content"]), "[no answer yet]")
        if files is None:
            if not chat["base_commit"] or not os.path.isdir(self.clone_path(chat)):
                files = []
            else:
                files = self.git.changes(self.clone_path(chat), chat["base_commit"])["files"]
        lines = [
            f"Title: {chat['title']}",
            f"Status: {self.display_status(chat)} {chat['error']}",
            f"{self._pull_text(chat)}",
            f"Task: {task[:4000]}",
            f"Last answer: {answer[:6000]}",
        ]
        for step in plan_of(messages):
            lines.append(f"Step: {step['text']}, {step['status']}")
        lines.append("Changed files: " + (", ".join(item["path"] for item in files) or "none"))

        checked = done_check.show(chat)
        if checked:
            dc_lines = [f"Done check ({checked['proven']}/{len(checked['points'])} proven):"]
            for idx, point in enumerate(checked["points"], 1):
                if point["ok"]:
                    continue
                state = "refused" if point.get("refused") else "unproven"
                why = f" — {point['why']}" if point.get("why") else ""
                dc_lines.append(f"- Point {idx} [{point['how']}, {state}]: {point['text']}{why}")
            for remark in checked.get("wrong") or []:
                dc_lines.append(f"- Checker remark: {remark}")
            if checked.get("stuck"):
                dc_lines.append("- Done check is stuck waiting for the user.")
            lines.append("\n" + "\n".join(dc_lines))

        t_summary = timing.summary(self.store.timing(chat["id"]))
        if t_summary["steps"] > 0:
            parts = t_summary["parts"]
            lines.append(
                f"\nTiming: {t_summary['steps']} model steps "
                f"(read {parts['read']}s, think {parts['think']}s, write {parts['write']}s, "
                f"tools {parts['tools']}s, check {parts['check']}s), "
                f"{len(t_summary['rereads'])} full KV-cache rereads"
            )

        events = self.store.list_log(project["id"], chat["id"], limit=15)
        interesting = [
            ev for ev in reversed(events)
            if not ev["ok"] or ev["kind"] in ("tool", "command", "check", "error", "stopped", "restart")
        ]
        if interesting:
            ev_lines = ["Recent activity & errors:"]
            for ev in interesting[-15:]:
                data = ev["data"]
                status = "ok" if ev["ok"] else "FAILED"
                label = data.get("name") or ev["kind"]
                secs = f" ({data['seconds']}s)" if data.get("seconds") is not None else ""
                excerpt_raw = data.get("error") or data.get("output") or data.get("text") or data.get("reason") or ""
                excerpt = " ".join(str(excerpt_raw).split())[:200]
                detail = f": {excerpt}" if excerpt else ""
                ev_lines.append(f"- [{ev['kind']}] {label} [{status}]{secs}{detail}")
            lines.append("\n" + "\n".join(ev_lines))

        return self.without_keys(chat, "\n".join(lines))

    def _look_in_git(self, project: dict, arguments: dict) -> git_view.GitView:
        """In the copy of a thread, or in a code folder of the project."""
        known = self.store.known_secrets
        if not arguments.get("thread_id"):
            folder = code_folders.pick(self.store.code_folders(project), arguments.get("folder"))
            return git_view.GitView(self.git, folder["repo_path"], known=known)
        chat = self._thread_of(project, str(arguments["thread_id"]))
        if self.display_status(chat) == "merged":
            raise ToolError(f"This work is merged as commit {chat['merged_commit'][:12]}. Look at that commit, without thread_id.")
        if not chat["base_commit"] or not os.path.isdir(self.clone_path(chat)):
            raise ToolError("This thread has no copy of the code, so there is nothing to see in git")
        return git_view.GitView(self.git, self.clone_path(chat), chat["base_commit"], known)

    # Looking at the result and merging

    @staticmethod
    def display_status(chat: dict) -> str:
        merged = chat["merged_commit"] and chat["head_commit"] == chat["base_commit"]
        return "merged" if merged and chat["status"] not in OPEN_STATUSES else chat["status"]

    async def changes(self, chat: dict) -> dict:
        if not chat["base_commit"] or not os.path.isdir(self.clone_path(chat)):
            return {"head_commit": "", "files": [], "diff": "", "truncated": False}
        return await asyncio.to_thread(self.git.changes, self.clone_path(chat), chat["base_commit"])

    async def merge(self, project: dict, chat_id: str, expected_head: str) -> str:
        if project["github_repo"]:
            if self.store.get_chat(chat_id)["status"] in OPEN_STATUSES:
                raise Busy("This thread is still working, or waits for your answer")
            return await self.pulls.approve(project, chat_id, expected_head)
        async with self.lock(project):
            chat = self.store.get_chat(chat_id)
            if chat["status"] in OPEN_STATUSES:
                raise Busy("This thread is still working, or waits for your answer")
            if not chat["base_commit"] or chat["head_commit"] == chat["base_commit"]:
                raise GitError("There is nothing to merge")
            try:
                commit = await asyncio.to_thread(
                    self.git.merge, project["repo_path"], project["base_branch"], self.clone_path(chat),
                    chat["branch"], expected_head, f"Merge thread: {chat['title']}")
            except GitError as exc:
                self.store.log(project["id"], chat_id, "merge", ok=False, error=str(exc), commit=expected_head)
                raise
            self.store.update_chat(chat_id, merged_commit=commit, base_commit=expected_head)
            self.store.log(project["id"], chat_id, "merge", commit=commit, approved=expected_head)
            # The project holds the work now. A new message to this thread makes a fresh copy.
            await self.remove_clone(chat)
            self.report(chat, "merged", f"The user approved this thread. It is merged into {project['base_branch']}.")
            return commit
