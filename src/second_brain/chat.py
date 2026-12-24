"""The second brain in normal chats. Pages that fit a message go with it, and a quiet chat is looked through for something new."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from src.prompt_security import untrusted_context_message

from . import gather, tools
from .pages import CLAUDE, CLOUD, LOCAL, Page, Part, brain_of, reader_of

logger = logging.getLogger(__name__)

QUIET_S = 300
_AGAIN_S = 60
_LEAST_CHARS = 400
_ANSWER_TOKENS = 8_000
_PART_CHARS = 1_500
_CONTEXT_CHARS = 6_000
_SAVES_ITSELF = ("Odysseus itself saves what the user asks to keep on a page of the second brain, right after your answer. So confirm in one "
                 "sentence what will be kept, and do not say that you cannot save things.")

_waiting: dict[str, asyncio.Task] = {}
_seen: dict[str, int] = {}


def reader_at(url: str) -> str:
    """Local, Claude or another cloud model. A server at home that passes everything on to a cloud model does not count as local."""
    from core.database import ModelEndpoint, SessionLocal
    from src.project_threads.models import is_local

    wanted = urlsplit(url or "")
    with SessionLocal() as db:
        kinds = [row.endpoint_kind for row in db.query(ModelEndpoint).all()
                 if (urlsplit(row.base_url or "").hostname, urlsplit(row.base_url or "").port) == (wanted.hostname, wanted.port)]
    return reader_of(url, all(is_local(url, kind) for kind in kinds or [None]))


def reader_for(session: Any, owner: Optional[str]) -> str:
    """The fallbacks count too, because those get the same request. Not sure counts as another cloud model."""
    try:
        from src.foreground_model_routing import resolve_foreground_fallback_candidates

        urls = [session.endpoint_url, *(candidate[0] for candidate in resolve_foreground_fallback_candidates(owner))]
        return max((reader_at(url) for url in urls), key=(LOCAL, CLAUDE, CLOUD).index)
    except Exception:
        logger.warning("Could not tell where the model of this chat runs", exc_info=True)
        return CLOUD


def _blocks(found: list[tuple[Page, list[Part]]]) -> tuple[str, list[str]]:
    text, titles = "", []
    for page, parts in found:
        block = tools.show_page(page, parts or page.parts[:1], _PART_CHARS)
        if titles and len(text) + len(block) > _CONTEXT_CHARS:
            break
        text += f"{block}\n\n"
        titles.append(page.title)
    return text.strip(), titles


def context_for(session: Any, owner: Optional[str], message: str) -> tuple[list[dict], list[dict]]:
    """What goes with this message, and what the page shows about it."""
    messages, used = [], []
    try:
        found, hidden = brain_of(owner or "").recall(message, reader_for(session, owner))
        text, titles = _blocks(found)
        if text:
            messages.append(untrusted_context_message("second brain: pages that fit", (
                "Pages of the second brain of the user, written in earlier chats. Use them when they help with the question, and then name the "
                f"page and its date. They can be out of date.\n\n{text}")))
            used = [{"text": title, "type": "brain"} for title in titles]
        lines = [tools.hidden_line(hidden)] if hidden else []
        if gather.asked_to_save(message):
            lines.append(_SAVES_ITSELF)
        if lines:
            # Not a system message: that stands in front, so a local model would read the whole chat again.
            messages.append({"role": "user", "content": f"[From Odysseus, not from the user: {' '.join(lines)}]"})
    except Exception:
        logger.warning("The second brain could not be read", exc_info=True)
    return messages, used


def _text(content: Any) -> str:
    if isinstance(content, list):
        content = " ".join(block.get("text", "") for block in content if isinstance(block, dict) and block.get("type") == "text")
    return content if isinstance(content, str) else ""


def _conversation(session: Any, since: int) -> tuple[str, list[str], int]:
    """The text after the last look, and the web pages that were read for it."""
    history, lines, web = list(session.history), [], []
    for message in history[since if since <= len(history) else 0:]:
        metadata = getattr(message, "metadata", None) or {}
        text = _text(message.content).strip()
        if message.role in ("user", "assistant") and text:
            lines.append(f"{message.role.capitalize()}: {text}")
        sources = [source.get("url", "") for source in metadata.get("web_sources") or [] if isinstance(source, dict)]
        web += [host for url in sources if (host := urlsplit(str(url)).hostname)]
        if any("web" in str(event.get("tool", "")) or "browser" in str(event.get("tool", ""))
               for event in metadata.get("tool_events") or [] if isinstance(event, dict)):
            web.append("a search or another page")
    return "\n\n".join(lines), list(dict.fromkeys(web))[:3], len(history)


async def look(session: Any, session_id: str, owner: Optional[str], asked: bool = False) -> list[dict]:
    from src.llm_core import llm_call_async
    from src.utility_effort import effort_for_call

    conversation, web, until = _conversation(session, _seen.get(session_id, 0))
    if not conversation or not asked and len(conversation) < _LEAST_CHARS:
        return []
    url, model = session.endpoint_url, session.model
    reader = await asyncio.to_thread(reader_at, url)

    async def ask(messages: list[dict]) -> str:
        return await llm_call_async(url, model, messages, temperature=0.1, max_tokens=_ANSWER_TOKENS, headers=session.headers,
                                    thinking_mode="off" if reader == LOCAL else None,
                                    reasoning_effort=effort_for_call(url, model, owner, session) if reader != LOCAL else None)

    source = {"by": "chat", "from": session.name or "a chat", "session": session_id, **({"web": web} if web else {})}
    saved = await gather.gather(brain_of(owner or ""), conversation, source, reader, ask, asked)
    _seen[session_id] = until
    return saved


def after_answer(session: Any, session_id: str, owner: Optional[str], message: str, is_busy: Callable[[str], bool]) -> None:
    """Look at once when the user asked to keep something, else when the chat has been quiet for a while."""
    old = _waiting.pop(session_id, None)
    if old:
        old.cancel()
    asked = gather.asked_to_save(message)

    async def later() -> None:
        try:
            await asyncio.sleep(1 if asked else QUIET_S)
            while is_busy(session_id):
                await asyncio.sleep(1 if asked else _AGAIN_S)
            await look(session, session_id, owner, asked)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("No look back for the second brain at a chat: %s", exc)
        finally:
            if _waiting.get(session_id) is asyncio.current_task():
                del _waiting[session_id]

    _waiting[session_id] = asyncio.create_task(later())
