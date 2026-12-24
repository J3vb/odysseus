"""Runs the unmodified Claude Code for Odysseus, in a container of its own.

See docker-compose.override.yml. Claude Code signs in by itself, on the page of Anthropic, and keeps
and renews that login in its own home folder. This program only starts it and never reads the login.
Odysseus asks for an answer over a socket, one JSON line, and gets JSON lines back.

It uses only the standard library and is never imported by the rest of Odysseus, except by tests.

    python -I server.py <home folder> <folder for the socket>
"""
from __future__ import annotations

import json
import os
import platform
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

SOCKET = "claude.sock"
PACKAGE = "@anthropic-ai/claude-code"
LOGIN_SECONDS = 15 * 60
CODE_SECONDS = 60
CHECK_SECONDS = 60
SILENT_SECONDS = 10 * 60
RENEW_SECONDS = 15
EXIT_SECONDS = 2
UPDATE_SECONDS = 3600
RETRY_SECONDS = 5 * 60
MAX_REQUEST_BYTES = 64 * 1024**2
AT_ONCE = 6
# How long Anthropic remembers a conversation. Claude Code picks this itself, and differently for a plan than for
# paid extra usage. The API refuses a request that mixes the two, so it has to be the same for all parts.
REMEMBER = "1h"
_URL = re.compile(rb"https://[!-~]+")
_CODE = re.compile(r"[A-Za-z0-9_\-#.~=+/]{4,4000}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-\[\]]{0,99}")
_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_PASSED_ON = ("PATH", "LANG", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS")
# Claude Code only writes the answer. Odysseus runs the tools itself, with its own rules for asking.
_NO_TOOLS = ("--tools", "", "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands")


class Problem(Exception):
    """Something the user can read. The status is that of HTTP."""

    def __init__(self, text: str, status: int = 502) -> None:
        super().__init__(text)
        self.status = status


def _end(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    process.wait()
    for stream in (process.stdin, process.stdout):
        if stream:
            try:
                stream.close()
            except OSError:
                pass


class Claude:
    """The program itself: install it, sign in, ask."""

    def __init__(self, home: str, program: str = "") -> None:
        self.home = os.path.realpath(home)
        self._program = program
        self.problem = ""
        self.installing = False
        self.newest = ""
        self._version = ""
        self._expected_bytes = 0
        self._updating = threading.Lock()
        self._changing = threading.Lock()
        self._login: subprocess.Popen | None = None
        self._slots = threading.BoundedSemaphore(AT_ONCE)

    # Installing

    @property
    def program(self) -> str:
        return self._program or os.path.join(self.home, "app", "node_modules", ".bin", "claude")

    def installed(self) -> bool:
        return os.access(self.program, os.X_OK)

    def install(self) -> None:
        """Get the newest version, because only that one knows the newest models. The old one stays until the new one runs."""
        self.installing = True
        new, old = os.path.join(self.home, "app.new"), os.path.join(self.home, "app.old")
        try:
            shutil.rmtree(new, ignore_errors=True)
            os.makedirs(new)
            cache = os.path.join(self.home, "npm")
            self._expected_bytes = self._size_of_newest(cache)
            self._run(["npm", "install", "--prefix", new, "--cache", cache, "--no-audit", "--no-fund",
                       "--loglevel=error", f"{PACKAGE}@latest"], 15 * 60)
            shutil.rmtree(cache, ignore_errors=True)
            self._run([os.path.join(new, "node_modules", ".bin", "claude"), "--version"], CHECK_SECONDS)
            shutil.rmtree(old, ignore_errors=True)
            app = os.path.join(self.home, "app")
            if os.path.isdir(app):
                os.rename(app, old)
            os.rename(new, app)
            shutil.rmtree(old, ignore_errors=True)
            self.problem = self._version = ""
        except (OSError, subprocess.SubprocessError) as exc:
            shutil.rmtree(new, ignore_errors=True)
            detail = (getattr(exc, "output", None) or b"").decode(errors="replace").strip().splitlines()[-1:]
            self.problem = detail[0][:300] if detail else str(exc)[:300]
            print(f"Claude Code was not installed: {self.problem}", flush=True)
        finally:
            self.installing = False

    def _size_of_newest(self, cache: str) -> int:
        """How many bytes the program takes on this kind of computer, or 0 when that is not known."""
        kind = {"x86_64": "x64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
        try:
            said = self._run(["npm", "view", f"{PACKAGE}-linux-{kind}@latest", "dist.unpackedSize", "--json",
                              "--silent", "--cache", cache], CHECK_SECONDS)
            size = json.loads(said)
        except (OSError, ValueError, subprocess.SubprocessError):
            return 0
        return size if type(size) is int and size > 0 else 0

    def progress(self) -> int | None:
        """How much of the first download is there, in percent. npm unpacks while it downloads."""
        if not self._expected_bytes:
            return None
        there = 0
        for folder, _, names in os.walk(os.path.join(self.home, "app.new")):
            for name in names:
                try:
                    there += os.lstat(os.path.join(folder, name)).st_size
                except OSError:
                    pass
        # It still has to be put in place and tried after this, so it is never quite done here.
        return min(99, 100 * there // self._expected_bytes)

    def keep_installed(self) -> None:
        while True:
            self.look_for_update()
            time.sleep(UPDATE_SECONDS if self.installed() and not self.problem else RETRY_SECONDS)

    def look_for_update(self) -> None:
        """Install the newest version, unless that one is there or somebody else is already busy with it."""
        if not self._updating.acquire(blocking=False):
            return
        try:
            if not self.installed() or self._has_newer():
                self.install()
        finally:
            self._updating.release()

    def _has_newer(self) -> bool:
        try:
            said = self._run(["npm", "view", f"{PACKAGE}@latest", "version", "--json", "--silent", "--cache",
                              os.path.join(self.home, "npm")], CHECK_SECONDS)
            newest = json.loads(said)
        except (OSError, ValueError, subprocess.SubprocessError):
            self.problem = "The newest version could not be looked up."
            return False
        if not isinstance(newest, str):
            return False
        self.newest, self.problem = newest, ""
        return newest != self.version()

    def version(self) -> str:
        if not self._version and self.installed():
            try:
                self._version = self._run([self.program, "--version"], CHECK_SECONDS).decode().split()[0]
            except (OSError, subprocess.SubprocessError, IndexError):
                pass
        return self._version

    def versions(self) -> dict:
        """This starts nothing, except the first time."""
        busy = self._updating.locked()
        return {"version": self.version(), "newest": self.newest, "busy": busy, "problem": "" if busy else self.problem,
                "progress": self.progress() if self.installing else None}

    def update(self) -> dict:
        """Look now instead of at the next hour. The login is in another folder, so it stays."""
        threading.Thread(target=self.look_for_update, daemon=True).start()
        return {}

    # Running

    def _environment(self) -> dict[str, str]:
        """No API key ever gets in here, so nothing can be paid through the API by accident."""
        return {**{name: os.environ[name] for name in _PASSED_ON if name in os.environ},
                "HOME": self.home, "TMPDIR": tempfile.gettempdir(), "TERM": "dumb", "NO_COLOR": "1",
                "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_PROMPT_CACHE_TTL": REMEMBER}

    def _folder(self) -> str:
        """Claude Code tells the model where it is, so give it an empty place with a plain name."""
        folder = os.path.join(tempfile.gettempdir(), "odysseus")
        os.makedirs(folder, exist_ok=True)
        return folder

    def _start(self, *arguments: str, **options) -> subprocess.Popen:
        if not self.installed():
            text = "Claude Code is still being installed. Try again in a minute."
            if self.problem and not self.installing:
                text = f"Claude Code could not be installed: {self.problem}"
            raise Problem(text, 503)
        return subprocess.Popen([self.program, *arguments], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                env=self._environment(), cwd=self._folder(), start_new_session=True, **options)

    def _run(self, command: list[str], seconds: int, data: bytes | None = None) -> bytes:
        done = subprocess.run(command, input=data, stdin=None if data is not None else subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=seconds,
                              env=self._environment(), cwd=self._folder(), check=True)
        return done.stdout

    # Signing in

    def account(self) -> dict:
        process = self._start("auth", "status", "--json", stderr=subprocess.DEVNULL)
        try:
            output, _ = process.communicate(timeout=CHECK_SECONDS)
            found = json.loads(output)
        except (subprocess.TimeoutExpired, ValueError) as exc:
            raise Problem("Claude Code did not say if it is signed in.") from exc
        finally:
            _end(process)
        return {"signed_in": found.get("loggedIn") is True, "email": found.get("email") or "",
                "plan": found.get("subscriptionType") or "", "login_expires_at": found.get("loginExpiresAt")}

    def status(self) -> dict:
        state = {"installed": self.installed(), "installing": self.installing, "problem": self.problem,
                 "progress": None, "signed_in": False, "email": "", "plan": "", "login_expires_at": None}
        if state["installed"]:
            return {**state, **self.account()}
        return {**state, "progress": self.progress() if self.installing else None}

    def start_login(self) -> dict:
        """Claude Code makes the address of the page of Anthropic and waits for the code from that page."""
        with self._changing:
            self._stop_login()
            process = self._start("auth", "login", "--claudeai", stderr=subprocess.STDOUT)
            seen, deadline = b"", time.monotonic() + CHECK_SECONDS
            while time.monotonic() < deadline:
                ready, _, _ = select.select([process.stdout], [], [], 1)
                if not ready:
                    continue
                part = os.read(process.stdout.fileno(), 65536)
                seen += part
                found = _URL.search(seen)
                if found and (not part or seen[found.end():found.end() + 1]):
                    self._login = process
                    timer = threading.Timer(LOGIN_SECONDS, self._forget_login, [process])
                    timer.daemon = True
                    timer.start()
                    return {"url": found.group().decode()}
                if not part:
                    break
            _end(process)
            raise Problem("Claude Code did not give a sign-in page.")

    def finish_login(self, code: str) -> dict:
        code = "".join(str(code).split())
        if not _CODE.fullmatch(code):
            raise Problem("That is not a code from the sign-in page.", 400)
        with self._changing:
            process, self._login = self._login, None
            if process is None or process.poll() is not None:
                raise Problem("This sign-in has ended. Start again.", 409)
            try:
                output, _ = process.communicate(code.encode() + b"\n", timeout=CODE_SECONDS)
            except (subprocess.TimeoutExpired, BrokenPipeError) as exc:
                raise Problem("Anthropic did not answer. Start again.") from exc
            finally:
                _end(process)
            if process.returncode:
                said = output.decode(errors="replace").rpartition("> ")[2].strip()
                raise Problem(said[:300] or "Anthropic did not accept the code. Start again.", 400)
        return self.account()

    def cancel_login(self) -> dict:
        with self._changing:
            self._stop_login()
        return {}

    def _forget_login(self, process: subprocess.Popen) -> None:
        with self._changing:
            if self._login is process:
                self._stop_login()

    def _stop_login(self) -> None:
        if self._login is not None:
            _end(self._login)
            self._login = None

    def sign_out(self) -> dict:
        with self._changing:
            self._stop_login()
            process = self._start("auth", "logout", stderr=subprocess.DEVNULL)
            try:
                process.communicate(timeout=CHECK_SECONDS)
            except subprocess.TimeoutExpired as exc:
                raise Problem("Claude Code did not sign out.") from exc
            finally:
                _end(process)
        return self.account()

    # Asking

    def look_up(self, *wanted: str) -> dict[str, dict]:
        """Ask Claude Code about itself. This asks no model, so it uses nothing of the subscription."""
        names = ("initialize", *wanted)
        lines = [{"type": "control_request", "request_id": name, "request": {"subtype": name}} for name in names]
        process = self._start(*self._print_mode(), stderr=subprocess.DEVNULL)
        try:
            output, _ = process.communicate(_lines(lines), timeout=CHECK_SECONDS)
        except subprocess.TimeoutExpired as exc:
            raise Problem("Claude Code did not answer.") from exc
        finally:
            _end(process)
        found = {}
        for line in _messages(output.splitlines()):
            answer = line.get("response")
            if line.get("type") == "control_response" and isinstance(answer, dict):
                found[answer.get("request_id")] = answer.get("response") or {}
        return found

    def models(self) -> dict:
        return {"models": self.look_up().get("initialize", {}).get("models") or []}

    def usage(self) -> dict:
        found = self.look_up("get_usage").get("get_usage", {})
        return {"plan": found.get("subscription_type"), "limits": found.get("rate_limits")}

    @staticmethod
    def _print_mode() -> tuple[str, ...]:
        return ("-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--no-session-persistence", *_NO_TOOLS)

    def ask(self, request: dict, connection: socket.socket) -> None:
        """Send the answer while Claude writes it. When Odysseus hangs up, Claude stops."""
        model, effort = str(request["model"]), request.get("effort")
        if not _MODEL.fullmatch(model):
            raise Problem("This is not a model of Claude.", 400)
        content = request["content"]
        if not isinstance(content, list) or not content:
            raise Problem("There is nothing to ask.", 400)
        content = [{**part, "cache_control": {"type": "ephemeral", "ttl": REMEMBER}} if "cache_control" in part else part
                   for part in content]
        arguments = [*self._print_mode(), "--include-partial-messages", "--model", model]
        if effort in _EFFORTS:
            arguments += ["--effort", effort]
        message = {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}
        with self._slots, tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8") as system:
            # A file, because Linux does not take such a long text as an argument.
            system.write(str(request.get("system") or "You are a helpful assistant."))
            system.flush()
            process = self._start(*arguments, "--system-prompt-file", system.name, stderr=subprocess.DEVNULL)
            threading.Thread(target=_feed, args=(process, _lines([message])), daemon=True).start()
            try:
                self._pass_on(process, connection)
                process.wait(EXIT_SECONDS)
            except subprocess.TimeoutExpired:
                pass
            finally:
                _end(process)

    @staticmethod
    def _pass_on(process: subprocess.Popen, connection: socket.socket) -> None:
        waiting, heard, answering, left = b"", time.monotonic(), False, 0.0
        while True:
            watched = [process.stdout] if left else [process.stdout, connection]
            ready, _, _ = select.select(watched, [], [], 1)
            if connection in ready and not connection.recv(4096):
                left = time.monotonic()
            # Before the first word Claude Code may be renewing the login. Stopping it then could lose the login.
            if left and (answering or time.monotonic() - left > RENEW_SECONDS):
                return
            if process.stdout not in ready:
                if time.monotonic() - heard > SILENT_SECONDS:
                    raise Problem("Claude did not answer in time.", 504)
                continue
            part = os.read(process.stdout.fileno(), 65536)
            heard = time.monotonic()
            if not part:
                raise Problem("Claude Code stopped before the answer was there.")
            *lines, waiting = (waiting + part).split(b"\n")
            for message in _messages(lines):
                short = shorten(message)
                answering = answering or bool(short)
                if short and not left:
                    try:
                        _send(connection, short)
                    except OSError:
                        left = time.monotonic()
                if message.get("type") == "result":
                    return


def _feed(process: subprocess.Popen, data: bytes) -> None:
    try:
        process.stdin.write(data)
        process.stdin.close()
    except (OSError, ValueError):
        pass


def _lines(messages: list[dict]) -> bytes:
    return b"".join(json.dumps(message).encode() + b"\n" for message in messages)


def _messages(lines: list[bytes]) -> list[dict]:
    found = []
    for line in lines:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict):
            found.append(message)
    return found


def shorten(message: dict) -> dict | None:
    """What Odysseus needs of one line of Claude Code."""
    kind = message.get("type")
    if kind == "stream_event":
        event = message.get("event") or {}
        if event.get("type") == "message_start":
            return {"model": (event.get("message") or {}).get("model") or ""}
        delta = event.get("delta") or {}
        if event.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
            return {"text": delta.get("text") or ""}
        if event.get("type") == "content_block_delta" and delta.get("type") == "thinking_delta":
            return {"thinking": delta.get("thinking") or ""}
        return None
    if kind != "result":
        return None
    if message.get("is_error"):
        text = message.get("result") or "; ".join(map(str, message.get("errors") or [])) or "Claude Code gave an error."
        return {"error": str(text)[:2000], "status": message.get("api_error_status") or 502}
    used = message.get("usage") or {}
    read = sum(used.get(name) or 0 for name in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    return {"done": True, "input_tokens": read, "output_tokens": used.get("output_tokens") or 0,
            "cached_tokens": used.get("cache_read_input_tokens") or 0}


def _send(connection: socket.socket, message: dict) -> None:
    connection.sendall(json.dumps(message).encode() + b"\n")


class Server:
    def __init__(self, claude: Claude, folder: str) -> None:
        self.claude = claude
        self.address = os.path.join(folder, SOCKET)
        self._listener: socket.socket | None = None

    def listen(self) -> None:
        try:
            os.unlink(self.address)
        except FileNotFoundError:
            pass
        before = os.umask(0o077)
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(self.address)
        self._listener.listen(32)
        os.umask(before)

    def serve(self) -> None:
        while True:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._answer, args=(connection,), daemon=True).start()

    def close(self) -> None:
        self._listener.close()
        self.claude.cancel_login()

    def _answer(self, connection: socket.socket) -> None:
        with connection:
            try:
                connection.settimeout(60)
                request = self._read(connection)
                self._do(request, connection)
            except Problem as problem:
                self._refuse(connection, str(problem), problem.status)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self._refuse(connection, f"The request failed ({exc.__class__.__name__}).", 502)

    def _do(self, request: dict, connection: socket.socket) -> None:
        claude, action = self.claude, request.get("do")
        if action == "ask":
            claude.ask(request, connection)
        elif action == "finish_login":
            _send(connection, claude.finish_login(request.get("code") or ""))
        elif action in ("status", "start_login", "cancel_login", "sign_out", "models", "usage", "versions", "update"):
            _send(connection, getattr(claude, action)())
        else:
            raise Problem("Unknown request.", 400)

    @staticmethod
    def _refuse(connection: socket.socket, text: str, status: int) -> None:
        try:
            _send(connection, {"error": text, "status": status})
        except OSError:
            pass

    @staticmethod
    def _read(connection: socket.socket) -> dict:
        data = bytearray()
        while not data.endswith(b"\n"):
            part = connection.recv(1024**2)
            if not part or len(data) > MAX_REQUEST_BYTES:
                raise Problem("The request is not complete or too large.", 413)
            data += part
        request = json.loads(data)
        if not isinstance(request, dict):
            raise ValueError("not an object")
        return request


def become_user(folders: list[str]) -> None:
    """Docker makes new volumes as root. Give them to the user of Odysseus, and go on as that user."""
    if os.getuid():
        return
    user, group = int(os.environ.get("PUID") or 1000), int(os.environ.get("PGID") or 1000)
    for folder in folders:
        if os.stat(folder).st_uid != user:
            os.chmod(folder, 0o700)
            os.chown(folder, user, group)
    os.setgroups([])
    os.setgid(group)
    os.setuid(user)


def main(arguments: list[str]) -> int:
    home, folder = arguments
    become_user([home, folder])
    os.umask(0o077)
    server = Server(Claude(home), folder)
    server.listen()
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    signal.signal(signal.SIGINT, lambda *_: os._exit(0))
    threading.Thread(target=server.claude.keep_installed, daemon=True).start()
    print("Ready for Claude Code", flush=True)
    server.serve()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
