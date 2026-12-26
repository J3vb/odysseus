"""Speed test of a model on this laptop: how fast it reads and writes, alone and two at once.

Odysseus sends the same text in three lengths to the model server and takes the speeds
that llama.cpp measures itself. Chats and threads get no answer while the test runs, so the
numbers are of the test alone. Odysseus Companion says if the screen is on and if the
laptop is on mains power, because the GPU is slow without them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Optional

import httpx

from core.atomic_io import atomic_write_json
from src import llm_core
from src.local_answers import Gate

logger = logging.getLogger(__name__)

LENGTHS = (("short", 2_000), ("medium", 30_000), ("long", 100_000))
WRITE_TOKENS = 256
# What a chat needs on top of its text: the answer, and what the model wraps around the text.
ROOM_TOKENS = WRITE_TOKENS + 512
# Writing an answer takes about as long as reading this many tokens. Only for the progress bar.
WRITE_WEIGHT = 10_000
KEEP_TESTS = 20
READY = ("loaded", "sleeping")
LOOK_SECONDS = 1.0
# A model that sleeps is loaded again first, and that can take minutes.
TIMEOUT = httpx.Timeout(600, connect=10)
SAMPLES = (2_000, 10_000)
QUESTION = "Now write a story of about 400 words about a lighthouse keeper in a storm."
WORDS = (
    "the", "of", "and", "to", "in", "is", "that", "for", "it", "as", "was", "with", "be", "by", "on", "not",
    "he", "this", "are", "or", "his", "from", "at", "which", "but", "have", "an", "had", "they", "you", "were",
    "their", "one", "all", "we", "can", "her", "has", "there", "been", "if", "more", "when", "will", "would",
    "who", "so", "no", "out", "up", "said", "what", "about", "than", "into", "them", "only", "other", "time",
    "new", "some", "could", "these", "two", "may", "first", "then", "do", "any", "like", "my", "now", "over",
    "such", "our", "man", "me", "even", "most", "made", "after", "also", "did", "many", "before", "must",
    "through", "years", "where", "much", "your", "way", "well", "down", "should", "because", "long", "each",
    "just", "state", "people", "those", "too", "how", "little", "good", "world", "make", "very", "year",
    "still", "see", "own", "work", "day", "get", "here", "between", "both", "life", "being", "under", "three",
    "never", "know", "same", "last", "another", "while", "us", "off", "might", "great", "go", "come", "since",
    "against", "right", "came", "take", "used", "water", "house", "small", "night", "light", "garden", "river",
)


class SpeedError(Exception):
    """Why a test cannot start or go on, in words for the user."""


class _Changed(Exception):
    """The screen or the power changed, so the numbers before and after do not compare."""


def text_of(characters: int) -> str:
    """Lines of common words, the same ones every time, so every test reads the same text."""
    pick = random.Random(20261226)
    lines, size = [], 0
    while size < characters:
        line = " ".join(pick.choice(WORDS) for _ in range(14)).capitalize() + ".\n"
        lines.append(line)
        size += len(line)
    return "".join(lines)[:characters]


def room_for_two(context: Optional[int], whole: Optional[int]) -> Optional[int]:
    """How long each of two answers at once can be, or None when the server does not say.

    `context` is how long one answer can be, `whole` what the model was loaded with for all its answers. llama.cpp
    gives the answers that whole together, or each an equal part of it. A part is never more than half of the
    whole, so the smallest of the two is right for both. Without the whole, count on one context together.
    """
    return min(context, max(whole or 0, context) // 2) if context else None


def shares(context: Optional[int], whole: Optional[int]) -> bool:
    """If the answers of a model have one context together, and not each a part of its own."""
    return not (context and whole and whole >= 2 * context)


def plan_of(context: Optional[int], slots: Optional[int],
            whole: Optional[int] = None) -> tuple[list[tuple[str, int, int]], dict[str, dict]]:
    """The steps of a test, and why a number will be missing: first one answer, then two at once."""
    steps, rows = [], {}
    two = room_for_two(context, whole)
    for name, tokens in LENGTHS:
        fits = not context or tokens + ROOM_TOKENS <= context
        rows[name] = {"length": name, "target": tokens, "tokens": None, "read": None, "write": None, "two": None,
                      "one_note": "" if fits else "too_long", "two_note": ""}
        if fits:
            steps.append((name, tokens, 1))
    for name, tokens in LENGTHS:
        row = rows[name]
        if row["one_note"]:
            row["two_note"] = row["one_note"]
        elif slots is not None and slots < 2:
            row["two_note"] = "one_slot"
        elif two is not None and tokens + ROOM_TOKENS > two:
            row["two_note"] = "too_long"
        else:
            steps.append((name, tokens, 2))
    return steps, rows


def _number(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else 0.0


def _count(value) -> Optional[int]:
    """A count that Odysseus Companion gave, or None when it is not one."""
    return int(value) if _number(value) >= 1 else None


def speeds_of(timings: dict, usage: dict, started: float, first: Optional[float], ended: float) -> dict:
    """The speeds of one answer. llama.cpp measures them itself; the clock is only for a server that does not."""
    read_tokens = _number(timings.get("prompt_n")) + _number(timings.get("cache_n"))
    tokens = _number(usage.get("prompt_tokens")) or read_tokens
    written = _number(timings.get("predicted_n")) or _number(usage.get("completion_tokens"))
    read, write = _number(timings.get("prompt_per_second")), _number(timings.get("predicted_per_second"))
    if first is not None:
        if not read and tokens and first > started:
            read = tokens / (first - started)
        if not write and written > 1 and ended > first:
            write = (written - 1) / (ended - first)
    if not read or not write:
        raise SpeedError("The model server gave no speeds for its answer.")
    return {"tokens": round(tokens), "read": round(read, 1), "write": round(write, 1)}


def _progress(frame: dict) -> Optional[tuple[int, int]]:
    """How far llama.cpp is with reading: tokens read, and tokens in total."""
    progress = frame.get("prompt_progress")
    counts = (progress.get("processed"), progress.get("total")) if isinstance(progress, dict) else (None, None)
    if any(isinstance(count, bool) or not isinstance(count, int) for count in counts):
        return None
    return counts


async def _together(asks: list) -> list:
    """Ask them at the same time. When one fails the others stop, and its own error comes out."""
    tasks = [asyncio.ensure_future(ask) for ask in asks]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _watched(asks: list, conditions: "Conditions") -> list:
    """The answers of one step. The screen and the power are looked at all the while, also when the server is
    silent, and once more when the last answer is in: a change in the last second counts too."""
    work = asyncio.ensure_future(_together(asks))
    try:
        while True:
            done, _ = await asyncio.wait({work}, timeout=LOOK_SECONDS)
            if done:
                break
            conditions.look()
        found = work.result()
    finally:
        if not work.done():
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
    conditions.look()
    return found


def _reason(body: str, status: int) -> str:
    try:
        error = json.loads(body).get("error")
        text = error.get("message") if isinstance(error, dict) else error
    except (ValueError, AttributeError):
        text = ""
    return f"llama.cpp says: {str(text)[:300]}" if text else f"The model server gave error {status}."


class Conditions:
    """What the screen and the power of the laptop did during a test."""

    def __init__(self, laptop: Callable[[], dict]):
        self._laptop = laptop
        self._screens: set[str] = set()
        self._powers: set[str] = set()

    def look(self) -> None:
        now = self._laptop()
        if now.get("screen") in ("on", "off"):
            self._screens.add(now["screen"])
        if now.get("power") in ("mains", "battery"):
            self._powers.add(now["power"])
        if len(self._screens) > 1 or len(self._powers) > 1:
            raise _Changed()

    def result(self) -> dict:
        screen = "off" if "off" in self._screens else "on" if self._screens else None
        power = "battery" if "battery" in self._powers else "mains" if self._powers else None
        return {"screen": screen, "power": power, "counts": screen != "off" and power != "battery"}


@asynccontextmanager
async def alone(address: str):
    """Nothing else gets an answer of this server meanwhile. See _local_model_slot in src/llm_core.py."""
    gate = llm_core._LOCAL_MODEL_LOCKS.setdefault(llm_core._local_model_gate_key(address), Gate())
    await gate.acquire(1)
    try:
        yield
    finally:
        gate.release(1)


class SpeedTest:
    """Runs one test at a time and keeps the last ones. `laptop` is LaptopModels of routes/laptop_models_routes.py."""

    def __init__(self, folder: Path, laptop, transport: Optional[httpx.AsyncBaseTransport] = None, clock=time.time):
        self._path = Path(folder) / "laptop-models" / "speed-tests.json"
        self._laptop = laptop
        self._transport = transport
        self._clock = clock
        self._task: Optional[asyncio.Task] = None
        self._run: Optional[dict] = None
        self._error = ""
        self._text = ""

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def tests(self) -> list[dict]:
        try:
            found = json.loads(self._path.read_text(encoding="utf-8")).get("tests")
        except (OSError, ValueError, AttributeError):
            return []
        return [test for test in found if isinstance(test, dict)] if isinstance(found, list) else []

    def state(self) -> dict:
        return {"run": dict(self._run) if self.is_running and self._run else None, "error": self._error,
                "tests": self.tests()}

    async def start(self, wanted: str = "") -> None:
        if self.is_running:
            raise SpeedError("A speed test is already running.")
        now = await asyncio.to_thread(self._laptop.read)
        if self.is_running:
            # Two starts at the same moment both got past the first look.
            raise SpeedError("A speed test is already running.")
        server = self._laptop.server()
        if not now.get("companion") or now.get("server") != "running" or not server:
            raise SpeedError("Start the models on this laptop first.")
        ready = [model for model in now.get("models", []) if model.get("status") in READY]
        model = next((item for item in ready if not wanted or item["id"] == wanted), None)
        if not model:
            raise SpeedError("Load a model first.")
        self._error = ""
        self._run = {"model": model["id"], "quant": model.get("quant") or "", "status": "waiting", "step": 0,
                     "steps": 0, "length": "", "answers": 1, "phase": "", "read": 0, "total": 0, "part": 0.0}
        self._task = asyncio.get_running_loop().create_task(self._test(model, now.get("build") or "", *server))

    def stop(self) -> None:
        if self.is_running:
            self._task.cancel()

    async def _test(self, model: dict, build: str, address: str, key: str) -> None:
        slots = model.get("slots") if isinstance(model.get("slots"), dict) else {}
        whole = _count(model.get("context"))
        context = _count(slots.get("context")) or whole
        steps, rows = plan_of(context, _count(slots.get("count")), whole)
        test = {"id": uuid.uuid4().hex[:12], "time": round(self._clock()), "model": model["id"],
                "quant": model.get("quant") or "", "build": build, "context": context,
                "shared": shares(context, whole), "broke": False, "rows": list(rows.values())}
        conditions = Conditions(self._laptop.conditions)
        try:
            if not steps:
                raise SpeedError("The context of this model is too short for the test.")
            async with alone(address):
                self._run["status"] = "running"
                headers = {"Authorization": f"Bearer {key}"}
                async with httpx.AsyncClient(transport=self._transport, timeout=TIMEOUT, headers=headers) as client:
                    await self._measure(client, f"{address}/chat/completions", model["id"], steps, rows, conditions)
        except _Changed:
            test["broke"] = True
        except SpeedError as error:
            self._error = str(error)
            return
        except httpx.HTTPError:
            logger.warning("The speed test lost the model server", exc_info=True)
            self._error = "The model server on the laptop stopped answering during the test."
            return
        except Exception:
            logger.warning("The speed test stopped", exc_info=True)
            self._error = "The speed test stopped on an error in Odysseus. The log of Odysseus says more."
            return
        finally:
            self._run = None
        test.update(conditions.result())
        tests = [test, *self.tests()][:KEEP_TESTS]
        self._path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(str(self._path), {"tests": tests})

    async def _measure(self, client, url, model, steps, rows, conditions) -> None:
        conditions.look()
        self._run.update(steps=len(steps), phase="starting")
        per_token, wrapping = await self._calibrate(client, url, model)
        longest = max(tokens for _, tokens, _ in steps)
        if len(self._text) < longest * per_token:
            self._text = await asyncio.to_thread(text_of, int(longest * per_token) + 1)
        weights = [tokens * answers + WRITE_WEIGHT for _, tokens, answers in steps]
        done = 0
        for number, (name, tokens, answers) in enumerate(steps, 1):
            conditions.look()
            weight = weights[number - 1]
            reads, totals = [0] * answers, [tokens] * answers
            self._run.update(step=number, length=name, answers=answers, phase="reading", read=0, total=tokens * answers)

            def tell(which, processed=None, total=None, done=done, weight=weight, reads=reads, totals=totals):
                if processed is None:
                    reads[which] = totals[which]
                    self._run["phase"] = "writing"
                else:
                    reads[which], totals[which] = processed, total or totals[which]
                self._run.update(read=sum(reads), total=sum(totals))
                share = min(1.0, sum(reads) / max(1, sum(totals))) * (weight - WRITE_WEIGHT)
                self._run["part"] = round((done + share) / sum(weights), 3)

            body = self._text[: max(0, round((tokens - wrapping) * per_token))]
            found = await _watched([self._ask(client, url, model, body, lambda *now, which=which: tell(which, *now))
                                    for which in range(answers)], conditions)
            row = rows[name]
            if answers == 1:
                row.update(tokens=found[0]["tokens"], read=found[0]["read"], write=found[0]["write"])
            else:
                row["two"] = {"read": [one["read"] for one in found], "write": [one["write"] for one in found]}
            done += weight
            self._run["part"] = round(done / sum(weights), 3)

    async def _calibrate(self, client, url, model) -> tuple[float, float]:
        """How many characters of the text make one token for this model, and what a chat adds around it."""
        counts = []
        for characters in SAMPLES:
            answer = await client.post(url, json=_request(model, text_of(characters), stream=False))
            if answer.status_code != 200:
                raise SpeedError(_reason(answer.text, answer.status_code))
            try:
                counts.append(int(answer.json()["usage"]["prompt_tokens"]))
            except (ValueError, KeyError, TypeError) as error:
                raise SpeedError("The model server did not say how many tokens it read.") from error
        if counts[1] <= counts[0]:
            raise SpeedError("The model server counts tokens in a way the test cannot use.")
        per_token = (SAMPLES[1] - SAMPLES[0]) / (counts[1] - counts[0])
        return per_token, counts[0] - SAMPLES[0] / per_token

    async def _ask(self, client, url, model, body, tell) -> dict:
        """One answer of the model, and how fast it read and wrote."""
        timings, usage, first = {}, {}, None
        started = time.monotonic()
        async with client.stream("POST", url, json=_request(model, body, stream=True)) as answer:
            if answer.status_code != 200:
                raise SpeedError(_reason((await answer.aread()).decode("utf-8", "replace"), answer.status_code))
            async for line in answer.aiter_lines():
                if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                    continue
                try:
                    frame = json.loads(line[5:])
                except ValueError:
                    continue
                if not isinstance(frame, dict):
                    continue
                if frame.get("error"):
                    raise SpeedError(_reason(json.dumps(frame), 500))
                progress = _progress(frame)
                if progress:
                    tell(*progress)
                if isinstance(frame.get("timings"), dict):
                    timings = frame["timings"]
                if isinstance(frame.get("usage"), dict):
                    usage = frame["usage"]
                delta = ((frame.get("choices") or [{}])[0] or {}).get("delta") or {}
                if first is None and (delta.get("content") or delta.get("reasoning_content") or delta.get("reasoning")):
                    first = time.monotonic()
                    tell()
        return speeds_of(timings, usage, started, first, time.monotonic())


def _request(model: str, body: str, stream: bool) -> dict:
    # The line in front is new every time, so the server never has a part of it from before.
    text = f"Speed test {uuid.uuid4().hex}. The lines below mean nothing.\n\n{body}\n{QUESTION}"
    request = {"model": model, "messages": [{"role": "user", "content": text}], "temperature": 0, "seed": 1,
               "cache_prompt": False, "stream": stream, "max_tokens": WRITE_TOKENS if stream else 1}
    if stream:
        request |= {"stream_options": {"include_usage": True}, "return_progress": True, "timings_per_token": True}
    return request
