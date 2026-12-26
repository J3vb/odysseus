"""How many answers a local model server makes at the same time.

Most local servers have one pipe to the GPU, so Odysseus lets one answer through at a
time. llama.cpp can make a few at once. The Laptop tab of the Cookbook has a button for
that per model ("Answers"). The choice is kept here, and the gate that counts is here too.
"""

import asyncio
import json
import logging
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

from src.constants import DATA_DIR

logger = logging.getLogger(__name__)

CHOICES = (1, 2, 4)


def server_of(url: str) -> str:
    """One model server by its address. The same name as _local_model_gate_key in src/llm_core.py gives."""
    parsed = urlparse(str(url or ""))
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return f"{parsed.scheme.lower()}://{(parsed.hostname or '').lower()}:{port}"


class Gate:
    """Lets a set number of answers of one server run at once. With 1 it works as a lock.

    Every answer comes with the number its own model may make at once. It gets in while
    fewer than that run, and fewer than each running answer allows. So an answer that
    wants the server alone waits until it is empty, and keeps the others out after that.
    Who waits longest goes first.
    """

    def __init__(self):
        self._running: list[int] = []
        self._waiting: deque[tuple[asyncio.Future, int]] = deque()

    def locked(self) -> bool:
        return bool(self._running)

    def _fits(self, limit: int) -> bool:
        return len(self._running) < min([limit, *self._running])

    async def acquire(self, limit: int = 1) -> bool:
        limit = max(1, limit)
        if not self._waiting and self._fits(limit):
            self._running.append(limit)
            return True
        turn = asyncio.get_running_loop().create_future()
        self._waiting.append((turn, limit))
        try:
            await turn
        except asyncio.CancelledError:
            if turn.done() and not turn.cancelled():
                # It got its place at the moment it was stopped.
                self.release(limit)
            else:
                try:
                    self._waiting.remove((turn, limit))
                except ValueError:
                    pass
                self._let_in()
            raise
        return True

    def release(self, limit: int = 1) -> None:
        limit = max(1, limit)
        if limit in self._running:
            self._running.remove(limit)
        elif self._running:
            self._running.pop()
        self._let_in()

    def _let_in(self) -> None:
        while self._waiting:
            turn, limit = self._waiting[0]
            if turn.done():
                self._waiting.popleft()
                continue
            if not self._fits(limit):
                return
            self._waiting.popleft()
            self._running.append(limit)
            turn.set_result(True)


class Answers:
    """The choice per server and model, in a small file that is read again when it changes."""

    def __init__(self, path: Path):
        self._path = Path(path)
        self._seen = None
        self._known: dict = {}

    def _read(self) -> dict:
        try:
            status = self._path.stat()
        except OSError:
            self._seen, self._known = None, {}
            return self._known
        seen = (status.st_mtime_ns, status.st_size)
        if seen != self._seen:
            try:
                found = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                found = {}
            self._known = found if isinstance(found, dict) else {}
            self._seen = seen
        return self._known

    def of(self, server: str) -> dict[str, int]:
        chosen = self._read().get(server)
        if not isinstance(chosen, dict):
            return {}
        return {model: number for model, number in chosen.items() if number in CHOICES and number > 1}

    def limit(self, server: str, model: str) -> int:
        return self.of(server).get(model, 1)

    def choose(self, server: str, model: str, number: int) -> None:
        if number not in CHOICES:
            raise ValueError("Choose 1, 2 or 4 answers.")
        known = {key: dict(value) for key, value in self._read().items() if isinstance(value, dict)}
        models = known.setdefault(server, {})
        models.pop(model, None)
        if number > 1:
            models[model] = number
        if not models:
            del known[server]
        # Not at the top: core loads src.llm_core, and that one loads this file.
        from core.atomic_io import atomic_write_json

        self._path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(str(self._path), known)
        self._seen = None


answers = Answers(Path(DATA_DIR) / "laptop-models" / "answers.json")


def limit(server: str, model: str) -> int:
    """How many answers this model makes at once on this server. Never stops an answer itself."""
    try:
        return answers.limit(server, model)
    except Exception:
        logger.warning("Could not read how many answers a local model makes at once", exc_info=True)
        return 1
