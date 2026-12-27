"""The models that the dashboard and the projects can use: local ones, a subscription, and cloud models with an API key."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import AsyncIterator, Optional
from urllib.parse import urlparse

from src.model_context import _LOCAL_HOSTS, _in_tailscale_range, _is_private_ip_literal


LOCAL, SUBSCRIPTION, API = "local", "subscription", "api"


class ModelUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class ModelTarget:
    url: str
    model: str
    headers: dict = field(repr=False)
    is_local: bool = True
    text_tools: bool = False  # it only takes text, see text_tools.py
    sees: bool = True


def is_local(base_url: str, kind: Optional[str]) -> bool:
    """Decide by the address. src.model_context.is_local_endpoint calls a local
    llama.cpp server with an API key a proxy, which would lock it out here."""
    kind = (kind or "auto").strip().lower()
    if kind in ("api", "proxy"):
        return False
    if kind == "local":
        return True
    host = (urlparse(base_url or "").hostname or "").lower()
    return host in _LOCAL_HOSTS or _is_private_ip_literal(host) or _in_tailscale_range(host)


def _where(row) -> str:
    if is_local(row.base_url, row.endpoint_kind):
        return LOCAL
    from src.copilot import is_copilot_base
    from src.model_pricing import is_subscription_endpoint
    return SUBSCRIPTION if is_subscription_endpoint(row.base_url) or is_copilot_base(row.base_url or "") else API


def _endpoints(db, owner: str) -> list:
    """Local servers first. A subscription is only for the user who signed in."""
    from core.database import ModelEndpoint
    from src.auth_helpers import owner_filter
    from src.model_pricing import is_subscription_endpoint

    query = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled.is_(True))
    rows = [row for row in owner_filter(query, ModelEndpoint, owner).order_by(ModelEndpoint.name).all()
            if (row.model_type or "llm") == "llm"
            and (not is_subscription_endpoint(row.base_url) or (row.owner or "") == (owner or ""))]
    return sorted(rows, key=lambda row: (LOCAL, SUBSCRIPTION, API).index(_where(row)))


def _names(row, where: str) -> list[str]:
    """The same models as in the list of a normal chat."""
    from routes.model_routes import _effective_endpoint_kind, _picker_models_for_endpoint, _visible_models

    if where == LOCAL:
        return _visible_models(row.cached_models, row.hidden_models, row.pinned_models)
    return _picker_models_for_endpoint(row, row.base_url, _effective_endpoint_kind(row, row.base_url))[0]


def list_models(owner: str) -> list[dict]:
    """The models to choose from. With effort: how hard it can think, or None when that is not a choice."""
    from core.database import SessionLocal
    from src.claude_code.client import is_claude_subscription, shown_names
    from src.model_effort import levels

    names = shown_names()
    with SessionLocal() as db:
        return [{"endpoint_id": row.id, "endpoint": row.name, "model": model, "where": where,
                 "shown": names.get(model, model) if is_claude_subscription(row.base_url) else model,
                 "effort": levels(row.base_url, model)}
                for row in _endpoints(db, owner) for where in (_where(row),) for model in _names(row, where)]


def find_checker(owner: str) -> tuple[str, str]:
    """Claude with the subscription of the user, to check the work of other models. Empty when there is none."""
    from core.database import SessionLocal
    from src.claude_code.client import is_claude_subscription

    with SessionLocal() as db:
        for row in _endpoints(db, owner):
            names = _names(row, SUBSCRIPTION) if is_claude_subscription(row.base_url) else []
            if names:
                return row.id, "claude-opus" if "claude-opus" in names else names[0]
    return "", ""


def is_cloud(endpoint_id: str) -> bool:
    from core.database import ModelEndpoint, SessionLocal

    with SessionLocal() as db:
        row = db.get(ModelEndpoint, endpoint_id) if endpoint_id else None
        return row is not None and _where(row) != LOCAL


def _companion_sees(base_url: str, model: str) -> Optional[bool]:
    """Read whether a local Companion model has an mmproj projector available."""
    from src.constants import DATA_DIR

    state_path = Path(DATA_DIR) / "laptop-models" / "state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    state_port = state.get("port")
    if state_port is not None and urlparse(base_url or "").port != state_port:
        return None
    for item in state.get("models") or ():
        if isinstance(item, dict) and item.get("id") == model and isinstance(item.get("images"), bool):
            return item["images"]
    return None


def resolve(owner: str, endpoint_id: str, model: str) -> ModelTarget:
    from core.database import SessionLocal
    from src.chatgpt_subscription import ChatGPTSubscriptionError, is_chatgpt_subscription_base
    from src.endpoint_resolver import build_chat_url, build_headers, resolve_endpoint_runtime
    from src.model_pricing import is_subscription_endpoint

    if not endpoint_id or not model:
        raise ModelUnavailable("Choose a model in the project settings first")
    with SessionLocal() as db:
        row = next((row for row in _endpoints(db, owner) if row.id == endpoint_id), None)
        if row is None:
            raise ModelUnavailable("The chosen model server is gone or switched off")
        try:
            base, api_key = resolve_endpoint_runtime(row, owner=owner or None)
        except ChatGPTSubscriptionError as exc:
            raise ModelUnavailable(str(exc)) from exc
        local = _where(row) == LOCAL
        companion_sees = _companion_sees(base, model) if local else None
        sees = companion_sees if companion_sees is not None else not is_chatgpt_subscription_base(base)
        return ModelTarget(build_chat_url(base), model, build_headers(api_key, base), local,
                           text_tools=is_subscription_endpoint(base) or row.supports_tools is False,
                           sees=sees)


def wants_thoughts(target: ModelTarget) -> bool:
    """DeepSeek refuses a chat in which its thoughts before a tool call are missing."""
    return not target.is_local and "deepseek" in target.model.lower()


def for_target(target: ModelTarget, messages: list[dict], own_thoughts: bool = False) -> list[dict]:
    """Some cloud models want back what they sent along with a tool call. Others can refuse to get that.

    With own_thoughts a local model gets its thoughts back too, see basis.py."""
    result = []
    for message in messages:
        if message.get("tool_calls"):
            message = dict(message)
            thoughts = message.pop("reasoning_content", "")
            if wants_thoughts(target) or own_thoughts and target.is_local and thoughts:
                message["reasoning_content"] = thoughts
            if "gemini" not in target.model.lower():
                message["tool_calls"] = [{key: value for key, value in call.items() if key != "extra_content"} for call in message["tool_calls"]]
        result.append(message)
    return result


def known_secrets() -> tuple[str, ...]:
    """Keys that must never reach the log."""
    from core.database import ModelEndpoint, SessionLocal

    with SessionLocal() as db:
        return tuple({row.api_key for row in db.query(ModelEndpoint).all() if row.api_key})


def free_stream(*args, **kwargs) -> AsyncIterator[str]:
    """Ask the model without waiting for a thread that uses it. Its server answers several at once."""
    from src.llm_core import _stream_llm_inner

    return _stream_llm_inner(*args, **kwargs)
