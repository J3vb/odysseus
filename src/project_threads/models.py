"""Local models that projects may use."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import AsyncIterator, Optional
from urllib.parse import urlparse

from src.model_context import _LOCAL_HOSTS, _in_tailscale_range, _is_private_ip_literal, is_local_endpoint


class ModelUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class ModelTarget:
    url: str
    model: str
    headers: dict = field(repr=False)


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


def _endpoints(db, owner: str):
    from core.database import ModelEndpoint
    from src.auth_helpers import owner_filter

    query = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled.is_(True))
    return [row for row in owner_filter(query, ModelEndpoint, owner).order_by(ModelEndpoint.name).all()
            if (row.model_type or "llm") == "llm" and is_local(row.base_url, row.endpoint_kind)]


def list_models(owner: str) -> list[dict]:
    """The models to choose from. With thinks, llm_core can switch the thinking of the model on and off."""
    from core.database import SessionLocal
    from routes.model_routes import _visible_models
    from src.llm_core import _supports_thinking

    with SessionLocal() as db:
        return [{"endpoint_id": row.id, "endpoint": row.name, "model": model,
                 "thinks": _supports_thinking(model) and is_local_endpoint(row.base_url)}
                for row in _endpoints(db, owner)
                for model in _visible_models(row.cached_models, row.hidden_models, row.pinned_models)]


def resolve(owner: str, endpoint_id: str, model: str) -> ModelTarget:
    from core.database import SessionLocal
    from src.endpoint_resolver import build_chat_url, build_headers, resolve_endpoint_runtime

    if not endpoint_id or not model:
        raise ModelUnavailable("Choose a model in the project settings first")
    with SessionLocal() as db:
        row = next((row for row in _endpoints(db, owner) if row.id == endpoint_id), None)
        if row is None:
            raise ModelUnavailable("The chosen model server is gone, switched off or not local")
        base, api_key = resolve_endpoint_runtime(row, owner=owner or None)
        return ModelTarget(build_chat_url(base), model, build_headers(api_key, base))


def known_secrets() -> tuple[str, ...]:
    """Keys that must never reach the log."""
    from core.database import ModelEndpoint, SessionLocal

    with SessionLocal() as db:
        return tuple({row.api_key for row in db.query(ModelEndpoint).all() if row.api_key})


def free_stream(*args, **kwargs) -> AsyncIterator[str]:
    """Ask the model without waiting for a thread that uses it. Its server answers several at once."""
    from src.llm_core import _stream_llm_inner

    return _stream_llm_inner(*args, **kwargs)
