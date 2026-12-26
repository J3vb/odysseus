"""How many answers a local model makes at the same time: the gate, and the choice per model."""

import asyncio
import subprocess
import sys

import pytest

from src import llm_core, local_answers
from src.local_answers import Answers, Gate

LAPTOP = "http://host.docker.internal:18460"


async def settle():
    for _ in range(6):
        await asyncio.sleep(0)


class Room:
    """Answers that come to the gate. Who is inside stays there until the test lets it go."""

    def __init__(self):
        self.gate = Gate()
        self.inside = []
        self.tasks = {}
        self._go = {}

    async def come(self, name, limit=1):
        self._go[name] = asyncio.Event()

        async def answer():
            await self.gate.acquire(limit)
            self.inside.append(name)
            try:
                await self._go[name].wait()
            finally:
                self.inside.remove(name)
                self.gate.release(limit)

        self.tasks[name] = asyncio.create_task(answer())
        await settle()

    async def leave(self, name):
        self._go[name].set()
        await settle()


async def test_with_one_answer_the_gate_is_a_lock():
    room = Room()
    for name in "abc":
        await room.come(name)
    assert room.inside == ["a"] and room.gate.locked()
    await room.leave("a")
    assert room.inside == ["b"]
    await room.leave("b")
    await room.leave("c")
    assert room.inside == [] and not room.gate.locked()


async def test_with_two_answers_the_third_waits_for_a_free_place():
    room = Room()
    for name in "abc":
        await room.come(name, 2)
    assert room.inside == ["a", "b"]
    await room.leave("a")
    assert room.inside == ["b", "c"]


async def test_an_answer_that_wants_the_server_alone_waits_and_then_keeps_the_others_out():
    room = Room()
    await room.come("chat", 2)
    await room.come("test", 1)
    await room.come("late", 2)
    # The late one has room next to the chat, but who waits longest goes first.
    assert room.inside == ["chat"]
    await room.leave("chat")
    assert room.inside == ["test"]
    await room.leave("test")
    assert room.inside == ["late"]


async def test_a_model_that_answers_one_at_a_time_keeps_its_server_for_itself():
    room = Room()
    await room.come("one", 1)
    await room.come("two", 2)
    assert room.inside == ["one"]


async def test_who_stops_waiting_gives_the_turn_to_the_next():
    room = Room()
    for name in "abc":
        await room.come(name)
    room.tasks["b"].cancel()
    await settle()
    await room.leave("a")
    assert room.inside == ["c"]
    await room.come("d", 4)
    await room.leave("c")
    assert room.inside == ["d"]


async def test_who_is_stopped_at_the_moment_it_gets_its_place_gives_it_back():
    gate = Gate()
    await gate.acquire()
    waiting = asyncio.create_task(gate.acquire())
    await settle()
    gate.release()
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert not gate.locked()
    assert await asyncio.wait_for(gate.acquire(), 1)


@pytest.mark.parametrize("url", [
    "http://host.docker.internal:18460/v1/chat/completions",
    "HTTP://Host.Docker.Internal:18460/v1",
    "https://example.test/v1",
    "http://127.0.0.1/v1",
    "",
])
def test_a_server_has_the_same_name_here_as_at_the_gate_of_the_chats(url):
    assert local_answers.server_of(url) == llm_core._local_model_gate_key(url)


def test_the_choice_is_kept_per_server_and_model(tmp_path):
    path = tmp_path / "laptop-models" / "answers.json"
    answers = Answers(path)
    assert answers.limit(LAPTOP, "Q8") == 1
    answers.choose(LAPTOP, "Q8", 2)
    answers.choose(LAPTOP, "IQ4", 4)
    assert (answers.limit(LAPTOP, "Q8"), answers.limit(LAPTOP, "IQ4")) == (2, 4)
    assert answers.limit(LAPTOP, "other") == 1
    assert answers.limit("http://127.0.0.1:8080", "Q8") == 1
    # Another part of Odysseus reads the same file.
    assert Answers(path).of(LAPTOP) == {"Q8": 2, "IQ4": 4}
    answers.choose(LAPTOP, "Q8", 1)
    answers.choose(LAPTOP, "IQ4", 1)
    assert Answers(path).of(LAPTOP) == {} and path.read_text() == "{}"
    with pytest.raises(ValueError):
        answers.choose(LAPTOP, "Q8", 3)


@pytest.mark.parametrize("content", ["", "nonsense", "[]", '{"%s": []}' % LAPTOP, '{"%s": {"Q8": 3, "IQ4": "2", "B": true}}' % LAPTOP])
def test_a_file_that_is_wrong_means_one_answer_at_a_time(tmp_path, content):
    path = tmp_path / "answers.json"
    path.write_text(content)
    answers = Answers(path)
    assert [answers.limit(LAPTOP, model) for model in ("Q8", "IQ4", "B")] == [1, 1, 1]


def test_reading_the_choice_never_stops_an_answer(monkeypatch):
    class Broken:
        def limit(self, server, model):
            raise RuntimeError("the disk is gone")

    monkeypatch.setattr(local_answers, "answers", Broken())
    assert local_answers.limit(LAPTOP, "Q8") == 1


@pytest.fixture
def chats(monkeypatch, tmp_path):
    """Chats that ask the laptop for an answer through the gate of llm_core."""
    monkeypatch.setattr(llm_core, "_LOCAL_MODEL_LOCKS", {})
    monkeypatch.setattr(llm_core, "_LOCAL_MODEL_CURRENT", {})
    monkeypatch.setattr(llm_core, "_LOCAL_MODEL_WAITING_FOREGROUND", {})
    monkeypatch.setattr(llm_core, "_local_model_gate_enabled", lambda: True)
    monkeypatch.setattr(llm_core, "is_local_endpoint", lambda url: True)
    answers = Answers(tmp_path / "answers.json")
    monkeypatch.setattr(local_answers, "answers", answers)
    inside, go, tasks = [], asyncio.Event(), []

    async def chat(name, model, url=f"{LAPTOP}/v1/chat/completions"):
        async with llm_core._local_model_slot(url, model):
            inside.append(name)
            await go.wait()

    async def come(name, model, **more):
        tasks.append(asyncio.create_task(chat(name, model, **more)))
        await settle()

    yield answers, inside, come
    go.set()
    for task in tasks:
        task.cancel()


async def test_chats_of_a_model_with_two_answers_run_two_at_a_time(chats):
    answers, inside, come = chats
    answers.choose(LAPTOP, "Q8", 2)
    for name in "abc":
        await come(name, "Q8")
    assert inside == ["a", "b"]
    assert llm_core._LOCAL_MODEL_WAITING_FOREGROUND[LAPTOP] == 1


async def test_without_a_choice_chats_still_run_one_at_a_time(chats):
    answers, inside, come = chats
    answers.choose(LAPTOP, "Q8", 2)
    await come("a", "IQ4")
    await come("b", "IQ4")
    await come("c", "Q8", url="http://127.0.0.1:8080/v1/chat/completions")
    await come("d", "Q8", url="http://127.0.0.1:8080/v1/chat/completions")
    # The other server has a model with the same name, but the choice is for the laptop.
    assert inside == ["a", "c"]


@pytest.mark.parametrize("first", ["src.llm_core", "src.local_answers", "src.laptop_speed", "routes.laptop_speed_routes"])
def test_every_part_loads_as_the_first_one_of_a_program(first):
    # core loads src.llm_core, and that one loads local_answers. A load of core at the top of local_answers
    # only broke a program that began with src.llm_core, such as a script or a test in its own process.
    done = subprocess.run([sys.executable, "-W", "ignore", "-c", f"import {first}"], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
