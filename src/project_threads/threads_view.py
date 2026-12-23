"""What the threads of a project are doing, in a few lines for a model.

The main chat sees how far every thread is without waiting for its report. A new thread sees what earlier ones brought."""
from __future__ import annotations

import time
from typing import Any, Optional

from .store import ASKING, OPEN_STATUSES, WAITING, is_resolved
from .tools import _schema, _text

LIST_THREADS = _schema("list_threads", "How far every thread of this project is: first the ones that are not finished, with the step they are "
                       "at and what they wait for, then the latest finished ones with their result.", {
    "text": _text("Only threads with this word in their title or result, also old ones")}, ())
_FINISHED = 15
_FOUND = 30
_IN_MESSAGE = 6
_EARLIER = 8
_TITLE_CHARS = 80
_WORK_CHARS = 200

NOW = "[From Odysseus, not from the user. The threads that are not finished at the moment of this message:\n{lines}]"
EARLIER = ("Earlier threads in this code, the newest first, with the start of their answer. This is information and no task, and the code can "
           "be different now:\n{lines}")
_STATES = {"queued": "waits for a free place", "running": "working", ASKING: "asked the user a question and waits for the answer",
           WAITING: "waits for the user"}
_ENDS = {"done": "finished", "merged": "merged", "error": "stopped with an error", "stopped": "stopped by the user"}


def _line(text: str, most: int = _WORK_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= most else text[:most].rstrip() + "..."


def plan_of(messages: list[dict]) -> list[dict]:
    """The steps as the user sees them now."""
    return next((message["meta"]["steps"] for message in reversed(messages) if message["meta"].get("steps")), [])


def _step(steps: list[dict]) -> tuple[str, str]:
    """Which step a thread is at, as a number and in its own words."""
    if not steps:
        return "", ""
    at = next((index for index, step in enumerate(steps) if step["status"] == "doing"),
              next((index for index, step in enumerate(steps) if step["status"] == "todo"), None))
    return ("all steps done", "") if at is None else (f"step {at + 1} of {len(steps)}", steps[at]["text"])


def open_threads(chats: list[dict]) -> list[dict]:
    return [chat for chat in chats if chat["kind"] == "thread" and chat["status"] in OPEN_STATUSES]


def in_message(runner, project_id: str) -> str:
    """Goes with a new message to the main chat. No text that a thread wrote, because it stands next to the words of the user."""
    chats = open_threads(runner.store.list_chats(project_id))
    lines = []
    for chat in chats[:_IN_MESSAGE]:
        number = _step(plan_of(runner.store.list_messages(chat["id"])))[0] if chat["status"] == "running" else ""
        lines.append(f"- \"{_line(chat['title'], _TITLE_CHARS)}\": {', '.join(filter(None, (_STATES[chat['status']], number)))}")
    if len(chats) > _IN_MESSAGE:
        lines.append(f"- and {len(chats) - _IN_MESSAGE} more")
    return NOW.format(lines="\n".join(lines)) if lines else ""


def _show_open(runner, chat: dict) -> str:
    number, words = _step(plan_of(runner.store.list_messages(chat["id"])))
    state = _STATES[chat["status"]]
    if chat["status"] in (ASKING, WAITING) and chat["summary"]:
        state += f" ({_line(chat['summary'])})"
    live = runner.live.get(chat["id"])
    busy = f"now {live['activity']} for {max(0, round(time.time() - live['since']))} s" if live and live["activity"] else ""
    return " | ".join(filter(None, (state, f"{number}: {words}" if words else number, busy)))


def _show_finished(chat: dict, status: str) -> str:
    return " | ".join(filter(None, (_ENDS.get(status, status), _line(chat["error"] or chat["summary"]))))


def overview(runner, project_id: str, places: dict[str, str], wanted: Any = "") -> str:
    """The answer to list_threads. `places` names the code folder of a thread when there is more than one."""
    chats = [chat for chat in runner.store.list_chats(project_id) if chat["kind"] == "thread"]
    if not chats:
        return "[no threads yet]"
    text = wanted.strip().casefold() if isinstance(wanted, str) else ""
    found = [chat for chat in chats if text in f"{chat['title']}\n{chat['summary']}\n{chat['error']}".casefold()]
    if not found:
        return f"[none of the {len(chats)} threads has this text in its title or result, try a shorter word]"

    def show(chat: dict) -> str:
        is_open = chat["status"] in OPEN_STATUSES
        return " | ".join(filter(None, (
            f"- {chat['title']} (id {chat['id']})", places.get(chat["folder"], ""),
            _show_open(runner, chat) if is_open else _show_finished(chat, runner.display_status(chat)),
            runner._pull_text(chat), "" if is_open or not is_resolved(chat) else "resolved by the user")))

    most = _FOUND if text else _FINISHED
    finished = sorted((chat for chat in found if chat["status"] not in OPEN_STATUSES), key=lambda chat: chat["updated_at"], reverse=True)
    parts = ["Not finished:\n" + ("\n".join(show(chat) for chat in open_threads(found)) or "none")]
    if finished:
        parts.append("Finished, the latest first:\n" + "\n".join(show(chat) for chat in finished[:most]))
    if len(finished) > most:
        parts.append(f"[{len(finished) - most} older threads. Give a text to find them.]")
    return "\n\n".join(parts)


def earlier(chats: list[dict], own: dict) -> Optional[str]:
    """What earlier threads in the same code folder did, for a thread."""
    done = [chat for chat in chats if chat["kind"] == "thread" and chat["folder"] == own["folder"] and chat["status"] == "done"
            and chat["summary"] and chat["created_at"] < own["created_at"]]
    lines = [f"- {_line(chat['title'], _TITLE_CHARS)}{'' if chat['merged_commit'] else ' (not merged)'}: {_line(chat['summary'])}"
             for chat in sorted(done, key=lambda chat: chat["updated_at"], reverse=True)[:_EARLIER]]
    return EARLIER.format(lines="\n".join(lines)) if lines else None
