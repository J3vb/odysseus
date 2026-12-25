"""The program on the laptop that hears and speaks (scripts/companion_voice.py)."""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Callable

import httpx

HOST = "host.docker.internal"


class VoiceError(RuntimeError):
    pass


class Laptop:
    def __init__(self, folder: Path, read_state: Callable[[], dict], host: str = HOST,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._folder = folder
        self._read_state = read_state
        self._host = host
        self._transport = transport

    def state(self) -> dict:
        state = self._read_state()
        working = bool(state["available"] and not state["stale"])
        return {"companion": working, "status": state["status"] if working else "stopped",
                "progress": state.get("progress"), "error": state.get("error", ""),
                "voices": state.get("voices", []), "choices": state.get("choices", []),
                "sizes": state.get("sizes", {}),
                "port": state.get("port", 0), "waiting": any(self._folder.glob("requests/*.json"))}

    def ask(self, action: str, **content: str) -> None:
        """Leave a request for Odysseus Companion, which checks it itself."""
        from core.atomic_io import atomic_write_json

        if not self.state()["companion"]:
            raise VoiceError("Odysseus Companion is not running on the laptop.")
        name = f"{time.time_ns()}-{uuid.uuid4().hex[:8]}.json"
        atomic_write_json(str(self._folder / "requests" / name), {"action": action, **content})

    async def _send(self, path: str, content: bytes, timeout: float) -> httpx.Response:
        try:
            key = (self._folder / "key").read_text(encoding="utf-8").strip()
            async with httpx.AsyncClient(timeout=timeout, transport=self._transport, trust_env=False) as client:
                answer = await client.post(f"http://{self._host}:{self.state()['port']}{path}", content=content,
                                           headers={"Authorization": f"Bearer {key}"})
        except (httpx.HTTPError, OSError) as error:
            raise VoiceError("Voice on the laptop does not answer.") from error
        if answer.status_code != 200:
            try:
                reason = answer.json()["error"]
            except (ValueError, KeyError, TypeError):
                reason = f"error {answer.status_code}"
            raise VoiceError(f"Voice on the laptop says: {reason}")
        return answer

    async def begin(self) -> None:
        await self._send("/start", b"", 10)

    async def listen(self, sound: bytes) -> dict:
        return (await self._send("/listen", sound, 30)).json()

    async def speak(self, text: str, voice: str) -> bytes:
        return (await self._send("/speak", json.dumps({"text": text, "voice": voice}).encode(), 60)).content
