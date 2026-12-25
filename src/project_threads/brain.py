"""The second brain in projects: the tools, the hint with a message of the user, and the look back when a thread is done.
The pages themselves are in src/second_brain."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Optional
from urllib.parse import urlsplit

from src.second_brain import gather, tools
from src.second_brain.pages import CLOUD, Brain, BrainError, brain_of, reader_of

from . import models, recap
from .store import ACTIVE_STATUSES
from .tools import ToolError

logger = logging.getLogger(__name__)

NAMES, SCHEMAS, PROMPT = tools.NAMES, tools.SCHEMAS, tools.PROMPT
# First the main chat tells that the thread is done, and the user can say something else.
QUIET_S = 45
_GIVE_WAY_S = 900
_ANSWER_TOKENS = 6_000
_WEB = ("web_search", "read_page")
_HINT = "[From Odysseus: pages of the second brain that can fit this message: {pages}. Read one with read_brain when it can help.]"
_ADDRESS = re.compile(r"https?://[^\s<>\"')]+")


def sites(text: str) -> list[str]:
    return [host for address in _ADDRESS.findall(text) if (host := urlsplit(address).hostname)]


class ProjectBrain:
    names = NAMES

    def __init__(self, runner) -> None:
        self._runner = runner
        self._store = runner.store
        self._folder = ""  # another place for the pages, in tests
        self.looking: dict[str, asyncio.Task] = {}

    def of(self, project: dict) -> Brain:
        return brain_of(project["owner"], self._folder)

    def _reader(self, project: dict, chat: dict) -> str:
        """When it is not sure what kind of model it is, the private pages stay closed."""
        try:
            target = self._runner._target(project, chat)
            return reader_of(target.url, target.is_local)
        except Exception:
            return CLOUD

    def _source(self, project: dict, chat: dict) -> dict:
        """Where a part comes from, with the sites that were read for it."""
        where = "the dashboard" if project["is_dashboard"] else \
            project["name"] if chat["kind"] == "main" else f"{project['name']} › {chat['title']}"
        web: list[str] = []
        for message in reversed(self._store.list_messages(chat["id"])):
            meta = message["meta"]
            if message["role"] == "user" and chat["kind"] == "main":
                break
            if message["role"] != "tool" or not meta.get("ok"):
                continue
            if meta.get("name") == "read_page":
                web += sites(message["content"])[:1]
            elif meta.get("name") in _WEB or meta.get("web"):
                web.append("a search or another page")
            elif meta.get("connection"):
                web.append("a connection")
        named = [site for site in dict.fromkeys(web) if "." in site]
        return {"by": "thread" if chat["kind"] == "thread" else "chat", "from": where, "project": "" if project["is_dashboard"] else project["id"],
                "chat": chat["id"] if chat["kind"] == "thread" else "", **({"web": (named or list(dict.fromkeys(web)))[:3]} if web else {})}

    def call(self, project: dict, chat: dict, name: str, arguments: dict) -> tuple[str, dict]:
        reader = self._reader(project, chat)
        try:
            text, about = tools.call(self.of(project), name, arguments, self._source(project, chat) if name == tools.SAVE else {}, reader,
                                     self._store.known_secrets)
        except BrainError as exc:
            raise ToolError(str(exc)) from exc
        except OSError as exc:
            raise ToolError("The folder of the second brain cannot be read or written now") from exc
        if about.get("brain_saved"):
            about["brain_saved"] = [about["brain_saved"]]
        return text, {key: value for key, value in about.items() if value}

    def hint(self, project: dict, chat: dict, text: str, meta: dict) -> str:
        """Only titles, because this stands next to the words of the user."""
        if meta.get("from") in ("news", "github", "start", "check"):
            return ""
        try:
            pages, hidden = self.of(project).recall(text, self._reader(project, chat))
        except OSError:
            return ""
        lines = [_HINT.format(pages=", ".join(f"\"{page.title}\"" for page, _ in pages))] if pages else []
        if hidden:
            lines.append(f"[From Odysseus: {tools.hidden_line(hidden)}]")
        return "\n".join(lines)

    # Looking back

    def done(self, chat: dict) -> None:
        """A thread is ready. Look a bit later if it found out something for the second brain."""
        self.cancel(chat["id"])
        self.looking[chat["id"]] = asyncio.create_task(self._look_back(chat["id"]))

    def cancel(self, chat_id: str) -> Optional[asyncio.Task]:
        task = self.looking.pop(chat_id, None)
        if task:
            task.cancel()
        return task

    def _conversation(self, chat_id: str) -> str:
        """What was said and done since the last look, or nothing when there is no reason to look."""
        messages = self._store.list_messages(chat_id)
        since = max((index + 1 for index, message in enumerate(messages) if message["meta"].get("gathered")), default=0)
        messages = messages[since:]
        used = [message for message in messages if message["role"] == "tool" and message["meta"].get("name") not in ("update_steps", "remember")]
        if not used or any(message["meta"].get("brain_saved") for message in used):
            return ""
        return "\n\n".join(recap.requests(messages))

    async def _look_back(self, chat_id: str) -> None:
        started, saved, error = time.monotonic(), [], ""
        chat = self._store.get_chat(chat_id)
        try:
            await asyncio.sleep(QUIET_S)
            chat = self._store.get_chat(chat_id)
            if chat is None or chat["status"] in ACTIVE_STATUSES:
                return
            project = self._store.get_project(chat["project_id"])
            conversation = await asyncio.to_thread(self._conversation, chat_id)
            if project["archived_at"] or not conversation:
                return
            target = await asyncio.to_thread(self._runner._target, project, chat)
            brain = self.of(project)
            if target.is_local:
                # Whoever waits for an answer goes first.
                until = time.monotonic() + _GIVE_WAY_S
                while self._runner.has_work() and time.monotonic() < until:
                    await asyncio.sleep(2)
            saved = await gather.gather(brain, conversation, self._source(project, chat), reader_of(target.url, target.is_local),
                                        lambda messages: self._runner.ask_once(project, chat, target, messages, f"brain-{chat_id}", _ANSWER_TOKENS),
                                        known_secrets=self._store.known_secrets)
            if saved and self._store.get_chat(chat_id):
                self._store.add_message(chat_id, "report", "Added to the second brain: "
                                        + ", ".join(f"{item['page']} › {item['part']}" for item in saved), {"gathered": True, "brain_saved": saved})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error = str(exc) or exc.__class__.__name__
            logger.warning("No look back for the second brain at thread %s: %s", chat_id, error)
        finally:
            if self.looking.get(chat_id) is asyncio.current_task():
                del self.looking[chat_id]
            if chat and (saved or error):
                self._store.log(chat["project_id"], chat_id, "second brain", ok=not error, text=", ".join(item["page"] for item in saved),
                                error=error, seconds=round(time.monotonic() - started, 1))
