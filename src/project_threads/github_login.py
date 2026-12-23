"""Sign in to GitHub once with a code, through the GitHub command line program."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
import time
from typing import Callable, Optional

from .github import Github, GithubError
from .store import Store, redact

PAGE = "https://github.com/login/device"
_CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b")
_START_S = 30
_LIFETIME_S = 15 * 60
_CHECK_S = 5
_REFUSED = "GitHub no longer accepts this login. Sign in again."
# Since version 2.108 gh asks for a login that ends after about 8 hours, and only gh itself can renew that one.
_CONFIG = 'version: "1"\nexpiring_credentials: disabled\n'


class GithubLogin:
    def __init__(self, store: Store, connect: Callable[..., Github] = Github) -> None:
        self._store = store
        self._connect = connect
        self._open: dict[str, dict] = {}

    def program(self) -> str:
        own = os.path.join(self._store.folder, "bin", "gh")
        return shutil.which("gh") or (own if os.access(own, os.X_OK) else "")

    def state(self, owner: str) -> dict:
        login = self._store.github_login(owner)
        waiting = self._open.get(owner)
        return {"login": login["login"] if login and not waiting else "", "available": bool(self.program()),
                "code": waiting["code"] if waiting else "", "page": PAGE,
                "error": waiting["error"] if waiting else ""}

    async def check(self, owner: str) -> dict:
        """The state, after asking GitHub if the login still works."""
        state = self.state(owner)
        if not state["login"]:
            return state
        from src.secret_storage import decrypt
        key = decrypt(self._store.github_login(owner)["secret"])
        try:
            if key:
                await asyncio.wait_for(asyncio.to_thread(self._connect(key, "").login), _CHECK_S)
                return state
        except asyncio.TimeoutError:
            return state
        except GithubError as exc:
            if exc.status != 401:
                return state
        return {**state, "login": "", "error": _REFUSED}

    async def start(self, owner: str) -> dict:
        program = self.program()
        if not program:
            raise GithubError("The program gh is not installed for Odysseus")
        await self.cancel(owner)
        folder = tempfile.mkdtemp(prefix="gh-", dir=self._store.folder)
        with open(os.path.join(folder, "config.yml"), "w", encoding="utf-8") as config:
            config.write(_CONFIG)
        environment = {"PATH": os.environ.get("PATH", os.defpath), "HOME": folder, "GH_CONFIG_DIR": folder,
                       "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1",
                       **{name: os.environ[name] for name in ("HTTPS_PROXY", "NO_PROXY", "SSL_CERT_FILE") if name in os.environ}}
        waiting = {"code": "", "error": "", "process": None, "task": None, "folder": folder}
        self._open[owner] = waiting
        try:
            process = await asyncio.create_subprocess_exec(
                program, "auth", "login", "--hostname", "github.com", "--git-protocol", "https", "--web",
                "--skip-ssh-key", "--insecure-storage", env=environment, cwd=folder,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            waiting["process"] = process
            waiting["code"] = await asyncio.wait_for(self._read_code(process), _START_S)
        except (OSError, asyncio.TimeoutError, GithubError) as exc:
            self._open.pop(owner, None)
            await self._end(waiting["process"], folder)
            raise GithubError(str(exc) or "GitHub gave no code. Try again in a moment.") from exc
        waiting["task"] = asyncio.create_task(self._wait(owner, waiting, process, program, environment, folder))
        return self.state(owner)

    @staticmethod
    async def _read_code(process: asyncio.subprocess.Process) -> str:
        said = ""
        while line := (await process.stdout.readline()).decode("utf-8", "replace"):
            said += line
            if match := _CODE.search(line):
                return match.group()
        raise GithubError(f"gh stopped: {redact(said.strip())[-300:] or 'without a reason'}")

    async def _wait(self, owner: str, waiting: dict, process: asyncio.subprocess.Process, program: str,
                    environment: dict, folder: str) -> None:
        try:
            rest, _ = await asyncio.wait_for(process.communicate(), _LIFETIME_S)
            if process.returncode:
                raise GithubError(f"Signing in did not work: {redact(rest.decode('utf-8', 'replace').strip())[-300:]}")
            asking = await asyncio.create_subprocess_exec(
                program, "auth", "token", "--hostname", "github.com", env=environment, cwd=folder,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            key = (await asyncio.wait_for(asking.communicate(), _START_S))[0].decode().strip()
            if not key:
                raise GithubError("Signing in did not work: gh gave no login")
            name = await asyncio.to_thread(self._connect(key, "").login)
            from src.secret_storage import encrypt
            self._store.save_github_login(owner, name, encrypt(key))
            self._open.pop(owner, None)
        except asyncio.TimeoutError:
            waiting.update(code="", error="The code is too old. Ask for a new one.")
        except (GithubError, OSError) as exc:
            waiting.update(code="", error=str(exc))
        finally:
            await self._end(process, folder)

    @staticmethod
    async def _end(process: Optional[asyncio.subprocess.Process], folder: str) -> None:
        if process and process.returncode is None:
            process.kill()
            await process.wait()
        # gh wrote the login in here. From now on only the encrypted one in the database exists.
        shutil.rmtree(folder, ignore_errors=True)

    async def cancel(self, owner: str) -> None:
        waiting = self._open.pop(owner, None)
        task = waiting and waiting["task"]
        if task and not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=10)
        if waiting:
            await self._end(waiting["process"], waiting["folder"])

    async def shutdown(self) -> None:
        for owner in list(self._open):
            await self.cancel(owner)

    def clean_up(self) -> None:
        """Remove what a sudden stop left behind."""
        for name in os.listdir(self._store.folder):
            folder = os.path.join(self._store.folder, name)
            if name.startswith("gh-") and os.path.isdir(folder) and time.time() - os.path.getmtime(folder) > _LIFETIME_S:
                shutil.rmtree(folder, ignore_errors=True)
