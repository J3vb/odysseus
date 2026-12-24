"""Claude with the user's own subscription: the container of Claude Code and the side of Odysseus.

A small script stands in for Claude Code, with the output of version 2.1.358."""

import asyncio
import json
import os
import socket
import sys
import threading
import time

import pytest

pytest.importorskip("fcntl")

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core import database
from src import llm_core
from src.claude_code import client, server

FAKE = '''#!{python}
import json, os, sys, time
home, args = os.environ["HOME"], sys.argv[1:]
login = os.path.join(home, "login")
def log(**what):
    with open(os.path.join(home, "log"), "a") as handle:
        handle.write(json.dumps(what) + "\\n")
def say(**what):
    print(json.dumps(what), flush=True)
if args == ["--version"]:
    print("2.1.7 (Claude Code)")
elif args[:2] == ["auth", "status"]:
    signed_in = os.path.exists(login)
    say(loggedIn=signed_in, email="me@example.com" if signed_in else None, subscriptionType="max")
elif args[:2] == ["auth", "login"]:
    print("If the browser didn't open, visit:\\nhttps://claude.ai/oauth/authorize?x=1\\nPaste code here if prompted > ", end="", flush=True)
    if sys.stdin.readline().strip() != "good#code":
        print("Couldn't log in: That code wasn't accepted.", flush=True)
        sys.exit(1)
    open(login, "w").close()
elif args[:2] == ["auth", "logout"]:
    os.path.exists(login) and os.remove(login)
else:
    log(args=args, env=sorted(os.environ), pid=os.getpid(), remember=os.environ.get("CLAUDE_CODE_PROMPT_CACHE_TTL"),
        system=open(args[args.index("--system-prompt-file") + 1]).read() if "--system-prompt-file" in args else "")
    for line in sys.stdin:
        asked = json.loads(line)
        if asked["type"] == "control_request":
            answer = {{"initialize": {{"models": [{{"value": "default"}}, {{"value": "opus", "resolvedModel": "claude-opus-5-6"}}, {{"value": "sonnet[1m]", "resolvedModel": "claude-sonnet-5-6[1m]"}}, {{"value": "claude-old-1", "resolvedModel": "claude-old-1"}}]}},
                       "get_usage": {{"subscription_type": "max", "rate_limits": {{"five_hour": {{"utilization": 42, "resets_at": "2026-12-24T18:00:00Z"}}, "seven_day": None}}}}}}
            say(type="control_response", response=dict(subtype="success", request_id=asked["request_id"], response=answer[asked["request"]["subtype"]]))
            continue
        log(content=asked["message"]["content"])
        if not os.path.exists(login):
            say(type="result", is_error=True, api_error_status=401, result="Not logged in")
            break
        say(type="system", subtype="init")
        def event(**what): say(type="stream_event", event=what)
        event(type="message_start", message=dict(model="claude-opus-5-6"))
        event(type="content_block_delta", delta=dict(type="thinking_delta", thinking="hm"))
        event(type="content_block_delta", delta=dict(type="text_delta", text="Hello "))
        if "slow" in json.dumps(asked):
            time.sleep(60)
        event(type="content_block_delta", delta=dict(type="text_delta", text="you"))
        say(type="result", is_error=False, usage=dict(input_tokens=2, cache_read_input_tokens=30, cache_creation_input_tokens=5, output_tokens=7))
'''


@pytest.fixture
def claude(tmp_path_factory, monkeypatch):
    folder = tmp_path_factory.mktemp("c")
    program = folder / "claude"
    program.write_text(FAKE.format(python=sys.executable))
    program.chmod(0o755)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-this-one")
    running = server.Server(server.Claude(str(folder), str(program)), str(folder))
    running.listen()
    threading.Thread(target=running.serve, daemon=True).start()
    monkeypatch.setattr(client, "SOCKET", running.address)
    monkeypatch.setattr(client, "_names_file", lambda: str(folder / "names.json"))
    running.folder = folder
    running.log = lambda: [json.loads(line) for line in (folder / "log").read_text().splitlines()]
    yield running
    running.close()


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr("routes.claude_subscription_routes.SessionLocal", sessions)
    return sessions


@pytest.fixture
def web(claude, db, monkeypatch):
    from core.middleware import require_admin
    from routes import claude_subscription_routes as routes

    app = FastAPI()
    app.include_router(routes.setup_claude_subscription_routes())
    app.dependency_overrides[require_admin] = lambda: None
    monkeypatch.setattr(routes, "effective_user", lambda request: "jeroen")
    return TestClient(app)


def sign_in(claude):
    claude.claude.start_login()
    return claude.claude.finish_login("good#code")


async def read(stream):
    return [part async for part in stream]


def ask(messages, headers=None, model="claude-opus", **options):
    return asyncio.run(read(llm_core.stream_llm(f"{client.BASE_URL}/chat/completions", model, messages, headers=headers, **options)))


HELLO = [{"role": "system", "content": "Be kind."}, {"role": "user", "content": "Hi"}]


# Signing in

def test_sign_in_connects_the_models_once(web, claude, db):
    assert web.get("/api/claude-subscription").json()["signed_in"] is False
    assert web.post("/api/claude-subscription/login").json() == {"url": "https://claude.ai/oauth/authorize?x=1"}
    endpoint = web.post("/api/claude-subscription/login/code", json={"code": " good#code\n"}).json()["endpoint"]
    assert endpoint["models"] == ["claude-opus", "claude-sonnet[1m]", "claude-old-1"]
    # Still signed in: no new sign-in, and no second row.
    assert web.post("/api/claude-subscription/login").json()["endpoint"]["id"] == endpoint["id"]
    with db() as session:
        (row,) = session.query(database.ModelEndpoint).all()
        assert (row.owner, row.supports_tools, row.endpoint_kind) == ("jeroen", False, "api")
        assert row.api_key.startswith("odysseus-claude-") and "good#code" not in row.api_key


def test_a_wrong_code_says_why_and_a_new_sign_in_works(web):
    web.post("/api/claude-subscription/login")
    wrong = web.post("/api/claude-subscription/login/code", json={"code": "wrong#code"})
    assert wrong.status_code == 400 and "wasn't accepted" in wrong.json()["detail"]
    assert web.post("/api/claude-subscription/login/code", json={"code": "good#code"}).status_code == 409
    web.post("/api/claude-subscription/login")
    assert web.post("/api/claude-subscription/login/code", json={"code": "good#code"}).status_code == 200


@pytest.mark.parametrize("code", ["two words\x00", "--help me; ls", "$(id)$(id)"])
def test_strange_codes_never_reach_claude_code(claude, code):
    claude.claude.start_login()
    with pytest.raises(server.Problem, match="not a code"):
        claude.claude.finish_login(code)


@pytest.mark.parametrize("url", ["http://claude.ai/x", "https://claude.ai.evil.com/x", "https://evil.com/claude.ai", "javascript:1"])
def test_only_a_page_of_anthropic_is_shown(web, monkeypatch, url):
    monkeypatch.setattr(server.Claude, "start_login", lambda self: {"url": url})
    assert web.post("/api/claude-subscription/login").status_code == 502


def test_a_new_sign_in_and_cancel_end_the_old_one(claude):
    claude.claude.start_login()
    first = claude.claude._login
    claude.claude.start_login()
    assert first.poll() is not None
    second = claude.claude._login
    claude.claude.cancel_login()
    assert second.poll() is not None and claude.claude._login is None


def test_the_login_is_still_there_after_a_restart(claude):
    sign_in(claude)
    assert server.Claude(str(claude.folder), claude.claude.program).status()["signed_in"]


def test_sign_out_and_usage(web, claude):
    sign_in(claude)
    usage = web.get("/api/claude-subscription/usage").json()
    assert usage["usage"]["plan_type"] == "max"
    assert usage["usage"]["limits"] == [{"limit_id": "claude", "windows": [
        {"kind": "five_hour", "name": "5 hours", "used_percent": 42, "resets_at": 1798135200}]}]  # fmt: skip
    assert web.post("/api/claude-subscription/logout").json()["signed_in"] is False
    assert web.get("/api/claude-subscription/usage").json()["reason"] == "reauth"


def test_the_dashboard_does_not_start_claude_code_every_time(web, claude, monkeypatch):
    sign_in(claude)
    looks, look = [], server.Claude.usage
    monkeypatch.setattr(server.Claude, "usage", lambda self: looks.append(True) or look(self))
    recent = "/api/claude-subscription/usage?recent=true"
    assert web.get(recent).json()["connected"] is False
    web.post("/api/claude-subscription/login")
    assert web.get(recent).json()["connected"] is True
    assert len(looks) == 1
    web.get("/api/claude-subscription/usage")
    assert len(looks) == 2


def test_without_the_container_there_is_a_clear_answer(web, monkeypatch, tmp_path):
    monkeypatch.setattr(client, "SOCKET", str(tmp_path / "nothing"))
    answer = web.get("/api/claude-subscription")
    assert answer.status_code == 503 and "not running" in answer.json()["detail"]
    login = web.post("/api/claude-subscription/login")
    assert login.status_code == 503 and "not running" in login.json()["detail"]


def test_signing_in_starts_a_missing_container_once_and_waits(db, monkeypatch, tmp_path):
    from fastapi import HTTPException

    from core.middleware import require_admin
    from routes.claude_subscription_routes import setup_claude_subscription_routes

    monkeypatch.setattr(client, "SOCKET", str(tmp_path / "nothing"))
    asked, problem = [], []

    def start():
        asked.append(True)
        if problem:
            raise HTTPException(409, problem[0])

    app = FastAPI()
    app.include_router(setup_claude_subscription_routes(start))
    app.dependency_overrides[require_admin] = lambda: None
    page = TestClient(app)
    assert page.post("/api/claude-subscription/login").json() == {"wait": "starting"}
    assert page.post("/api/claude-subscription/login?waiting=true").json() == {"wait": "starting"}
    assert len(asked) == 1
    problem.append("Odysseus is already being updated or checked.")
    assert page.post("/api/claude-subscription/login").json() == {"wait": "starting"}
    problem[0] = "Odysseus Companion is not running on the laptop."
    answer = page.post("/api/claude-subscription/login")
    assert answer.status_code == 503 and "Companion is not running" in answer.json()["detail"]


def test_a_model_cannot_use_these_routes(claude, db):
    from core.middleware import INTERNAL_TOOL_HEADER, require_admin
    from routes.claude_subscription_routes import setup_claude_subscription_routes

    app = FastAPI()
    app.include_router(setup_claude_subscription_routes())
    app.dependency_overrides[require_admin] = lambda: None
    answer = TestClient(app).post("/api/claude-subscription/logout", headers={INTERNAL_TOOL_HEADER: "x"})
    assert answer.status_code == 403


def test_the_models_show_their_version(web, claude, db):
    from routes.model_routes import _endpoint_refresh_mode

    sign_in(claude)
    endpoint = web.post("/api/claude-subscription/models").json()["endpoint"]
    assert endpoint["models"] == ["claude-opus", "claude-sonnet[1m]", "claude-old-1"]
    assert client.shown_names() == {"claude-opus": "Claude Opus 5.6", "claude-sonnet[1m]": "Claude Sonnet 5.6 (1M)", "claude-old-1": "Claude Old 1"}
    with db() as session:
        row = session.get(database.ModelEndpoint, endpoint["id"])
        row.model_refresh_mode = "manual"
        assert _endpoint_refresh_mode(row) == "auto"


def test_update_only_when_there_is_a_newer_version(web, claude, monkeypatch):
    program, installed = claude.claude, []
    sign_in(claude)
    run, newest = program._run, ["2.1.7"]
    monkeypatch.setattr(program, "_run", lambda command, seconds: json.dumps(newest[0]).encode() if command[0] == "npm" else run(command, seconds))

    def install():
        installed.append(newest[0])
        program._version = newest[0]

    monkeypatch.setattr(program, "install", install)

    def update():
        assert web.post("/api/claude-subscription/update").json() == {}
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            time.sleep(0.05)
            found = web.get("/api/claude-subscription/version").json()
            if not found["busy"] and found["newest"] == newest[0]:
                return found
        pytest.fail("The update does not end")

    assert update()["version"] == "2.1.7" and not installed
    newest[0] = "2.1.8"
    found = update()
    assert (found["version"], found["problem"], installed) == ("2.1.8", "", ["2.1.8"])
    assert program.account()["signed_in"]


def test_a_missing_or_failed_install_is_told(claude, web):
    claude.claude._program = str(claude.folder / "gone")
    assert web.post("/api/claude-subscription/login").json() == {"wait": "installing", "progress": None}
    claude.claude.installing, claude.claude._expected_bytes = True, 1000
    half = os.path.join(claude.claude.home, "app.new")
    os.makedirs(half)
    with open(os.path.join(half, "part"), "wb") as file:
        file.write(b"x" * 420)
    assert web.post("/api/claude-subscription/login").json() == {"wait": "installing", "progress": 42}
    claude.claude.installing = False
    claude.claude.problem = "no network"
    assert "no network" in web.post("/api/claude-subscription/login").json()["detail"]


# Asking

@pytest.fixture
def key(web, claude):
    sign_in(claude)
    endpoint = web.post("/api/claude-subscription/login").json()["endpoint"]
    with database.SessionLocal() as session:
        row = session.get(database.ModelEndpoint, endpoint["id"])
        return {"Authorization": f"Bearer {row.api_key}"}


def test_an_answer_comes_in_parts_with_its_usage(claude, key):
    parts = ask(HELLO, key, reasoning_effort="high")
    found = [json.loads(part[6:]) for part in parts[:-1]]
    assert found[0] == {"type": "model_actual", "requested_model": "claude-opus", "model": "claude-opus-5-6"}
    assert found[1:4] == [{"delta": "hm", "thinking": True}, {"delta": "Hello "}, {"delta": "you"}]
    assert (found[4]["data"]["input_tokens"], found[4]["data"]["output_tokens"]) == (37, 7)
    assert parts[-1] == "data: [DONE]\n\n"
    started, asked = claude.log()[-2:]
    assert started["system"] == "Be kind." and asked["content"] == [{"type": "text", "text": "Hi"}]
    arguments = started["args"]
    assert arguments[arguments.index("--model") + 1] == "opus" and arguments[arguments.index("--effort") + 1] == "high"
    # Claude Code itself has no tools, and an API key of this computer is never used.
    assert arguments[arguments.index("--tools") + 1] == ""
    assert "ANTHROPIC_API_KEY" not in started["env"]


def test_answers_without_streaming(key):
    url = f"{client.BASE_URL}/chat/completions"
    assert asyncio.run(llm_core.llm_call_async(url, "claude-opus", HELLO, headers=key)) == "Hello you"
    assert llm_core.llm_call(url, "claude-sonnet", HELLO, headers=key) == "Hello you"


@pytest.mark.parametrize("headers", [None, {}, {"Authorization": "Bearer other"}, {"Authorization": "Bearer "}])
def test_without_the_key_of_the_endpoint_nothing_is_asked(claude, key, headers):
    before = len(claude.log())
    assert "not connected" in ask(HELLO, headers)[0]
    assert len(claude.log()) == before


def test_a_disabled_endpoint_is_not_used(claude, key, db):
    with db() as session:
        session.query(database.ModelEndpoint).update({"is_enabled": False})
        session.commit()
    assert "not connected" in ask(HELLO, key)[0]


def test_signed_out_says_what_to_do(claude, key):
    claude.claude.sign_out()
    (error,) = ask(HELLO, key)
    assert error.startswith("event: error") and '"status": 401' in error and "Sign in again in Settings" in error


def test_claude_stops_when_odysseus_hangs_up(claude, key):
    connection = socket.socket(socket.AF_UNIX)
    connection.connect(client.SOCKET)
    connection.sendall(json.dumps(client.build_request("claude-opus", [{"role": "user", "content": "slow"}])).encode() + b"\n")
    with connection.makefile("rb") as lines:
        while json.loads(lines.readline()).get("text") != "Hello ":
            pass
    pid = claude.log()[-2]["pid"]
    connection.close()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    pytest.fail("Claude Code goes on")


# The conversation

def test_a_longer_conversation_keeps_its_beginning_the_same():
    talk = [*HELLO, {"role": "assistant", "content": "Hello", "tool_calls": [{"function": {"name": "look", "arguments": "{}"}}]},
            {"role": "tool", "content": "found"}]  # fmt: skip
    first = client.build_request("claude-opus", talk)
    more = client.build_request("claude-opus", [*talk, {"role": "assistant", "content": "Done"}, {"role": "user", "content": "Thanks"}])
    texts = [part["text"] for part in first["content"]]
    assert texts == [part["text"] for part in more["content"]][:3] + [texts[-1]]
    assert first["system"] == more["system"]
    assert texts[0].startswith("<user-") and "[Used the tool look with {}]" in texts[1] and texts[2].startswith("<tool-result-")
    # What was sent up to here can be read from the cache next time.
    assert [("cache_control" in part) for part in first["content"]] == [False, False, True, False]


def test_all_parts_are_remembered_for_the_same_time(claude, key):
    """The API refuses a request where a part of Odysseus has another ttl than those of Claude Code."""
    assert "error" not in "".join(ask([*HELLO, {"role": "assistant", "content": "Hello"}, {"role": "user", "content": "Again"}], key))
    started, asked = claude.log()[-2:]
    assert [part["cache_control"]["ttl"] for part in asked["content"] if "cache_control" in part] == [started["remember"]]


def test_pictures_go_along():
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    content = client.build_request("opus", [{"role": "user", "content": [{"type": "text", "text": "Look"}, picture]}])["content"]
    assert content[1] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}


@pytest.mark.parametrize("model", ["--help", "", "a b", "x" * 200])
def test_a_strange_model_name_is_refused(claude, key, model):
    assert "not a model" in ask(HELLO, key, model=model)[0]


# How the rest of Odysseus sees it

def test_the_rest_of_odysseus_knows_the_subscription():
    from src.chat_helpers import is_vision_model
    from src.chatgpt_subscription import validate_reasoning_effort
    from src.endpoint_resolver import build_chat_url, build_models_url, normalize_base
    from src.model_context import get_context_length
    from src.model_pricing import is_subscription_endpoint
    from src.project_threads.models import is_local

    url = build_chat_url(client.BASE_URL)
    assert normalize_base(url) == client.BASE_URL and build_models_url(client.BASE_URL) is None
    assert llm_core._detect_provider(url) == client.PROVIDER
    assert is_subscription_endpoint(url) and not is_local(url, "api")
    assert get_context_length(url, "claude-opus") == client.CONTEXT_LENGTH
    assert all(is_vision_model(model) for model in client.MODELS)
    assert validate_reasoning_effort("claude-opus", "high") == "high"
    # With an API key these have a number, and there the effort is not sent.
    assert validate_reasoning_effort("claude-opus-5-6", "high") is None


def test_the_container_keeps_the_login_away_from_odysseus():
    import yaml

    settings = yaml.safe_load(open(os.path.join(os.path.dirname(__file__), "..", "docker-compose.override.yml"), encoding="utf-8"))
    for name, service in settings["services"].items():
        has_login = any("claude-code-home" in str(volume) for volume in service.get("volumes", []))
        assert has_login == (name == "claude-code")
    # Not in data/, so not in the backups, and going back to an older version leaves it alone.
    assert "claude-code-home" in settings["volumes"]


# What Settings says about the version

@pytest.mark.parametrize("found, text, action", [
    ({"version": "2.1.8", "newest": "2.1.8"}, "Claude Code 2.1.8 · This is the newest version", "Check for update"),
    ({"version": "2.1.7", "newest": "2.1.8"}, "Claude Code 2.1.7 · Version 2.1.8 is available", "Update"),
    ({"version": "2.1.7", "newest": ""}, "Claude Code 2.1.7", "Check for update"),
    ({"version": "2.1.7", "busy": True, "progress": 42}, "Claude Code 2.1.7 · Downloading a new version, 42%", ""),
    ({"version": "2.1.7", "busy": True, "progress": None}, "Claude Code 2.1.7 · Looking for a new version...", ""),
    ({"version": "2.1.7", "problem": "No network"}, "Claude Code 2.1.7 · No network", "Try again"),
])  # fmt: skip
def test_the_line_about_the_version(found, text, action):
    from tests.test_project_voice_js import run

    path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "claudeSubscription.js")
    with open(path, encoding="utf-8") as file:
        source = file.read()
    start = source.index("export function versionLine")
    source = source[start:source.index("\n}\n", start) + 3].replace("export ", "")
    assert run(f"{source}\nconsole.log(JSON.stringify(versionLine({json.dumps(found)})));") == {"text": text, "action": action}
