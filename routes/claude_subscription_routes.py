"""Settings, Add Models: sign in to Claude with the own subscription, and see how much of it is used.

Claude Code does the signing in, on the page of Anthropic. The code of that page goes through here to
Claude Code once and is not kept. The login itself stays in the container of Claude Code."""

import json
import threading
import time
import uuid
from collections.abc import Callable
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core.database import ModelEndpoint, SessionLocal
from core.middleware import require_admin
from routes.odysseus_update_routes import require_person
from src.auth_helpers import effective_user
from src.claude_code import client

RECENT_SECONDS = 4 * 60
_SIGN_IN_HOSTS = ("claude.ai", "claude.com", "anthropic.com")


class Code(BaseModel):
    code: str = Field(min_length=4, max_length=5000)


def _ask(action: str, **more) -> dict:
    try:
        return client.ask_container(action, **more)
    except client.ClaudeProblem as problem:
        # 401 would make the page think that the login of Odysseus itself has ended.
        status = problem.status if 400 <= problem.status < 600 and problem.status != 401 else 502
        raise HTTPException(status, str(problem)) from problem


def _models() -> list[str]:
    try:
        return client.current_models()
    except client.ClaudeProblem as problem:
        raise HTTPException(502, str(problem)) from problem


def _is_of_anthropic(url: str) -> bool:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    return parts.scheme == "https" and any(host == own or host.endswith(f".{own}") for own in _SIGN_IN_HOSTS)


def _own_endpoint(db, owner: str | None) -> ModelEndpoint | None:
    rows = db.query(ModelEndpoint).filter(ModelEndpoint.owner == owner).order_by(ModelEndpoint.created_at).all()
    return next((row for row in rows if client.is_claude_subscription(row.base_url)), None)


def connect(owner: str | None) -> dict:
    """Make the endpoint with the models, or refresh the one that is there. Claude Code has to be signed in."""
    models = _models()
    with SessionLocal() as db:
        row = _own_endpoint(db, owner)
        if row is None:
            row = ModelEndpoint(id=uuid.uuid4().hex[:8], name=client.NAME, owner=owner, api_key=client.new_key())
            db.add(row)
        row.base_url = client.BASE_URL
        row.is_enabled = True
        row.supports_tools = False
        row.model_type = "llm"
        row.endpoint_kind = "api"
        row.model_refresh_mode = "auto"
        row.cached_models = json.dumps(models)
        db.commit()
        return {"id": row.id, "name": row.name, "base_url": row.base_url, "models": models}


def setup_claude_subscription_routes(start_container: Callable[[], None] | None = None) -> APIRouter:
    """`start_container` asks Odysseus Companion to look at the containers, which starts one that is missing."""
    router = APIRouter(
        prefix="/api/claude-subscription",
        tags=["claude-subscription"],
        dependencies=[Depends(require_admin), Depends(require_person)],
    )

    seen: dict = {}
    looking = threading.Lock()

    def owner_of(request: Request) -> str | None:
        return effective_user(request) or None

    def _start() -> None:
        if start_container is None:
            raise HTTPException(503, "Claude Code is not running.")
        try:
            start_container()
        except HTTPException as problem:
            # An update or a check that is already busy starts it too.
            if "already" not in str(problem.detail):
                raise HTTPException(503, f"Claude Code is not running. {problem.detail}") from problem

    @router.get("")
    def get_status() -> dict:
        return _ask("status")

    @router.get("/version")
    def get_version() -> dict:
        return _ask("versions")

    @router.post("/update")
    def update() -> dict:
        """Look for a newer Claude Code and install it. The login stays."""
        return _ask("update")

    @router.post("/models")
    def refresh_models(request: Request) -> dict:
        """After an update there can be new models."""
        if not _ask("status").get("signed_in"):
            raise HTTPException(409, "Claude is signed out.")
        return {"endpoint": connect(owner_of(request))}

    @router.post("/login")
    def start_login(request: Request, again: bool = False, waiting: bool = False) -> dict:
        """The address of the page of Anthropic. When Claude Code is still signed in, connect at once.

        "wait" says what Claude Code is still busy with. The page then asks again, with `waiting`."""
        try:
            state = client.ask_container("status")
        except client.NotRunning:
            if not waiting:
                _start()
            return {"wait": "starting"}
        except client.ClaudeProblem as problem:
            raise HTTPException(502, str(problem)) from problem
        if not state["installed"]:
            if state["problem"] and not state["installing"]:
                raise HTTPException(503, f"Claude Code could not be installed: {state['problem']}")
            return {"wait": "installing", "progress": state.get("progress")}
        if state["signed_in"] and not again:
            return {"endpoint": connect(owner_of(request))}
        url = _ask("start_login")["url"]
        if not _is_of_anthropic(url):
            _ask("cancel_login")
            raise HTTPException(502, "Claude Code gave a sign-in page that is not of Anthropic.")
        return {"url": url}

    @router.post("/login/code")
    def finish_login(request: Request, body: Code) -> dict:
        if not _ask("finish_login", code=body.code).get("signed_in"):
            raise HTTPException(502, "Claude Code is not signed in. Start again.")
        return {"endpoint": connect(owner_of(request))}

    @router.post("/login/cancel")
    def cancel_login() -> dict:
        return _ask("cancel_login")

    @router.post("/logout")
    def sign_out() -> dict:
        return _ask("sign_out")

    @router.get("/usage")
    def get_usage(request: Request, recent: bool = False) -> dict:
        """The same shape as the usage of a ChatGPT subscription.

        Every look starts Claude Code for a moment. With `recent` the last answer is good enough for a while."""
        with looking:
            age = time.monotonic() - seen.get("at", float("-inf"))
            if not recent or age > RECENT_SECONDS:
                seen.update(usage=_usage(), at=time.monotonic())
            usage = seen["usage"]
        with SessionLocal() as db:
            return {**usage, "connected": _own_endpoint(db, owner_of(request)) is not None}

    def _usage() -> dict:
        state = _ask("status")
        account = {"auth_id": "claude", "name": state["email"], "login_expires_at": state["login_expires_at"]}
        if not state["signed_in"]:
            return {"available": False, "reason": "reauth", "account": account}
        found = _ask("usage")
        windows = client.usage_windows(found.get("limits"))
        if not windows:
            return {"available": False, "reason": "upstream", "account": account}
        limits = [{"limit_id": "claude", "windows": windows}]
        return {"available": True, "account": account,
                "usage": {"plan_type": found.get("plan") or state["plan"], "limits": limits}}

    return router
