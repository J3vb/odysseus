"""Look if a model server can be reached, before work starts by itself.

A scheduled time can pass while the laptop is off or its model server still has to start. That work then waits here
instead of failing."""
from __future__ import annotations

import asyncio

import httpx

_SECONDS = 5
AWAY_STATUSES = frozenset({502, 503, 504})


async def model_answers(chat_url: str) -> bool:
    """Ask without a question and without a key, so nothing is used. Only a server that is not there or still starting
    counts as away. Every other answer means that it runs, and the work itself then tells what is wrong."""
    from src.claude_code import client
    from src.llm_core import _get_http_client

    if client.is_claude_subscription(chat_url):
        try:
            await asyncio.to_thread(client.ask_container, "status", _SECONDS)
        except client.ClaudeProblem:
            return False
        return True
    try:
        response = await _get_http_client().get(chat_url, timeout=_SECONDS)
    except (httpx.ConnectTimeout, httpx.NetworkError, httpx.RemoteProtocolError):
        return False
    except (httpx.HTTPError, httpx.InvalidURL):
        return True  # for example busy with a long answer
    return response.status_code not in AWAY_STATUSES
