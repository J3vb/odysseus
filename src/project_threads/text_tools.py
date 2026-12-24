"""Tools for a model that can only read and write text, such as Claude or ChatGPT with a subscription.

The tools stand in the system text, and the model writes a call as a line of text. Every chat has its own code in those
lines, so a file or a web page cannot pretend to be a result of a tool."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import uuid
from typing import AsyncIterator

_KEY = secrets.token_bytes(16)
_NAME = re.compile(r'"name"\s*:\s*"([^"]+)"')
_SPACE = re.compile(r"\s*")
_DECODER = json.JSONDecoder(strict=False)  # a line break inside a text is fine

_HOW = """You have tools. They are the only ones that work here. To use one, end your message with a line like this, and nothing after it:
{call} {{"name": "read_file", "arguments": {{"path": "src/app.py"}}}}
- Write exactly that code, without a code block around it. What follows is one JSON object, with quotes and line breaks inside a text escaped.
- For more tools at once, write such a line for each of them.
- Then stop. Odysseus runs the tool and gives you the result in the next message, between {result} and {end}. Never write a result yourself.
- Without such a line your message is your final answer.
The tools, one per line, with the JSON schema of their arguments:
{tools}"""


def code_of(chat_id: str) -> str:
    return hmac.new(_KEY, chat_id.encode(), hashlib.sha256).hexdigest()[:10]


def _call(code: str) -> str:
    return f"@@call-{code}"


def to_text(messages: list[dict], tools: list[dict], code: str) -> list[dict]:
    """The same conversation, with the tools, their calls and their results as text."""
    result, names = [], {}
    if tools:
        listed = "\n".join(json.dumps({key: tool["function"].get(key) for key in ("name", "description", "parameters")}, ensure_ascii=False)
                           for tool in tools)
        how = _HOW.format(call=_call(code), result=f"@@result-{code}", end=f"@@end-{code}", tools=listed)
        messages = [{**messages[0], "content": f"{messages[0]['content']}\n\n{how}"}, *messages[1:]]
    for message in messages:
        if message["role"] == "tool":
            name = names.get(message["tool_call_id"], "a tool")
            result.append({"role": "user", "content": f"@@result-{code} {name}\n{message['content']}\n@@end-{code}"})
        elif message.get("tool_calls"):
            lines = [message["content"]] if message.get("content") else []
            for call in message["tool_calls"]:
                function = call["function"]
                names[call["id"]] = function["name"]
                try:
                    arguments = json.loads(function["arguments"] or "{}")
                except ValueError:
                    arguments = function["arguments"]
                lines.append(f"{_call(code)} {json.dumps({'name': function['name'], 'arguments': arguments}, ensure_ascii=False)}")
            result.append({"role": "assistant", "content": "\n".join(lines)})
        else:
            result.append(message)
    return result


def _calls(text: str, code: str) -> list[dict]:
    """The calls that follow each other. What stands behind them, such as a made-up result, does not count."""
    found, place, mark = [], 0, _call(code)
    while text.startswith(mark, place):
        place = _SPACE.match(text, place + len(mark)).end()
        try:
            value, end = _DECODER.raw_decode(text, place)
        except ValueError:
            value, end = None, len(text)
        if isinstance(value, dict):
            name, arguments = str(value.get("name") or ""), value.get("arguments")
            arguments = json.dumps({} if arguments is None else arguments, ensure_ascii=False)
        else:
            # The model gets the error of a call that is not right, and tries again.
            name, arguments = _NAME.search(text, place), text[place:end]
            name = name[1] if name else ""
        found.append({"id": f"call_{uuid.uuid4().hex}", "name": name, "arguments": arguments})
        place = _SPACE.match(text, end).end()
    return found


async def read(events: AsyncIterator[dict], code: str) -> AsyncIterator[dict]:
    """The events of the model, with the calls taken out of its text."""
    mark, waiting, calling = _call(code), "", False
    async for event in events:
        if not isinstance(event.get("delta"), str) or event.get("thinking"):
            yield event
            continue
        waiting += event["delta"]
        if calling:
            continue
        place = waiting.find(mark)
        if place >= 0:
            calling = True
        else:
            # The start of a call can be cut in two pieces.
            place = len(waiting) - next((size for size in range(min(len(mark) - 1, len(waiting)), 0, -1) if waiting.endswith(mark[:size])), 0)
        if place:
            yield {"delta": waiting[:place]}
            waiting = waiting[place:]
    if calling:
        yield {"type": "tool_calls", "calls": _calls(waiting, code)}
    elif waiting:
        yield {"delta": waiting}
